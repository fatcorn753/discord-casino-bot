"""オファー枠の競り（auction=True）入札・押し出しの standby（返金済み補欠）降格・締切の active 優先＋standby 遅延評価精算（#194・#255）。

#239 Phase A では買い枠の逆競り（buy auction）も扱う: 売り入札（side='sell'）は現金エスクローではなく譲渡ロック
（locked_units。所有権は本人のまま）で担保し、安い希望売却単価順（同単価先着）に優先し、締切で買い手の残高と
買い枠上限の範囲で約定する。押し出し時はロック解除＋standby 降格。
"""

from collections.abc import Sequence
from typing import cast

from domain import kyosai, kyosai_auction
from domain.errors import Outcome, fail
from domain.ports.contracts import (
    KyosaiBuyableOffer,
    KyosaiOfferBidResult,
    KyosaiOfferBidRow,
    KyosaiOfferBoardStatus,
    KyosaiOfferFrameRow,
    KyosaiStandbyBidRow,
    OfferFrame,
)

from .auction import KyosaiRepo as Base
from .offers import _bid_summaries, _chain_ids_of, _subtree_ids, _to_bid_inputs


def _board_closure_ids(frame: OfferFrame) -> list[int]:
    """競り盤の閉鎖対象となる枠 ID 一覧を収集する（配下の独立サブ競り盤は除く）。"""
    ids = [frame.id]
    for child in frame.children:
        if child.auction and not frame.auction:
            continue
        ids.extend(_board_closure_ids(child))
    return ids


def _fixed_to_buyable(frame: OfferFrame, eff: int, buyout_of: OfferFrame | None) -> KyosaiBuyableOffer:
    return {
        "id": frame.id,
        "seller": frame.seller,
        "min_delta": frame.min_delta,
        "max_delta": frame.max_delta,
        "net_delta": frame.net_delta,
        "effective_units": eff,
        "unit_price": frame.unit_price or 0,
        "target_kind": frame.target.kind,
        "target_user_id": frame.target.user_id,
        "expiration": frame.expiration,
        "auction": False,
        "board_id": None,
        "board_min_delta": frame.min_delta,
        "board_max_delta": frame.max_delta,
        "board_net_delta": frame.net_delta,
        "board_effective_units": eff,
        "board_expiration": frame.expiration,
        "buyout_of_id": buyout_of.id if buyout_of is not None else None,
        "min_bid_unit_price": frame.unit_price or 0,
        "bid_count": 0,
        "top_bids": [],
    }


def _collect_chain_entries(frame: OfferFrame, chain: list[OfferFrame], out: list[list[OfferFrame]]) -> None:
    cur_chain = [*chain, frame]
    out.append(cur_chain)
    for child in frame.children:
        _collect_chain_entries(child, cur_chain, out)


class KyosaiRepo(Base):
    def _active_bids_for_board(self, guild_id: int, board_id: int, side: str = "buy") -> list[KyosaiOfferBidRow]:
        """盤上の active 入札。売り競り盤は side='buy'（買い入札）、逆競り盤は side='sell'（売り入札。#239）。"""
        return self._all(
            "SELECT * FROM kyosai_offer_bids WHERE guild_id=? AND board_frame_id=? AND side=? AND status='active' "
            "ORDER BY unit_price DESC, id ASC",
            (guild_id, board_id, side),
        )

    def _standby_bids_for_board(self, guild_id: int, board_id: int, side: str = "buy") -> list[KyosaiOfferBidRow]:
        """盤上の待機中（返金済み補欠）入札。active とは別に遅延評価する（#255）。"""
        return self._all(
            "SELECT * FROM kyosai_offer_bids WHERE guild_id=? AND board_frame_id=? AND side=? AND status='standby' "
            "ORDER BY unit_price DESC, id ASC",
            (guild_id, board_id, side),
        )

    def _open_bids_for_board(self, guild_id: int, board_id: int, side: str = "buy") -> list[KyosaiOfferBidRow]:
        """盤上の未精算の入札すべて（active + standby。取消時の返金/ロック解除対象）。"""
        return self._all(
            "SELECT * FROM kyosai_offer_bids WHERE guild_id=? AND board_frame_id=? AND side=? AND status IN ('active', 'standby') "
            "ORDER BY unit_price DESC, id ASC",
            (guild_id, board_id, side),
        )

    def _collect_seller_buyable(
        self,
        guild_id: int,
        seller: int,
        rows: list[KyosaiOfferFrameRow],
        buyer: int,
        now: float,
    ) -> list[KyosaiBuyableOffer]:
        seller_units = self.units_of_for(guild_id, seller)
        # #239 Phase B: 保有 0 でも band 競り盤の売り競り子は出る（ペア相殺で成立しうる）。定価枠は実効 0 で自然に消える
        # #239: 売り側の実効口数は譲渡可能口数（保有 − 売り入札のロック）で絞る
        seller_sellable = self.transferable_units_of_for(guild_id, seller)
        available = []
        for root in kyosai.build_offer_forest(rows, now):
            available.extend(
                root.collect_available_offers(
                    buyer, seller_units, now, total_units=kyosai.TOTAL_UNITS, sell_holdings=seller_sellable
                )
            )
        available = [e for e in available if e.frame.side == kyosai.SIDE_SELL]
        if not available:
            return []
        parent_map, node_caps = self._seller_frame_lookup(guild_id, seller)
        bid_cache: dict[int, tuple[list[KyosaiOfferBidRow], list[kyosai.AuctionBidInput]]] = {}
        out: list[KyosaiBuyableOffer] = []
        for entry in available:
            if entry.board is None:
                out.append(_fixed_to_buyable(entry.frame, entry.effective_units, entry.buyout_of))
                continue
            bid_rows, bid_inputs = self._cached_board_bids(guild_id, entry.board.id, parent_map, bid_cache)
            entry_chain = _chain_ids_of(entry.frame.id, parent_map)
            min_req = kyosai_auction.min_required_bid_price(
                entry.frame.unit_price or 0, entry_chain, node_caps, bid_inputs
            )
            board = entry.board
            out.append(
                {
                    "id": entry.frame.id,
                    "seller": entry.frame.seller,
                    "min_delta": entry.frame.min_delta,
                    "max_delta": entry.frame.max_delta,
                    "net_delta": entry.frame.net_delta,
                    "effective_units": entry.effective_units,
                    "unit_price": entry.frame.unit_price or 0,
                    "target_kind": entry.frame.target.kind,
                    "target_user_id": entry.frame.target.user_id,
                    "expiration": entry.frame.expiration,
                    "auction": True,
                    "board_id": board.id,
                    "board_min_delta": board.min_delta,
                    "board_max_delta": board.max_delta,
                    "board_net_delta": board.net_delta,
                    "board_effective_units": entry.board_effective_units,
                    "board_expiration": board.expiration,
                    "buyout_of_id": None,
                    "min_bid_unit_price": min_req,
                    "bid_count": len(bid_rows),
                    "top_bids": _bid_summaries(bid_rows),
                }
            )
        return out

    def _cached_board_bids(
        self,
        guild_id: int,
        board_id: int,
        parent_map: dict[int, int | None],
        cache: dict[int, tuple[list[KyosaiOfferBidRow], list[kyosai.AuctionBidInput]]],
    ) -> tuple[list[KyosaiOfferBidRow], list[kyosai.AuctionBidInput]]:
        if board_id not in cache:
            rows = self._active_bids_for_board(guild_id, board_id)
            cache[board_id] = (rows, _to_bid_inputs(rows, parent_map))
        return cache[board_id]

    def kyosai_offer_board_statuses(self, seller: int, now: float) -> dict[int, KyosaiOfferBoardStatus]:
        with self._lock:
            gid = self._g()
            forest = self._seller_forest_for(gid, seller, now)
            if not forest:
                return {}
            all_forest = self._seller_forest_all_for(gid, seller)
            bid_boards = self._active_bid_boards_for(gid, seller)
            board_stats = self._board_stats_for(gid, bid_boards)
            chains: list[list[OfferFrame]] = []
            for root in forest:
                _collect_chain_entries(root, [], chains)
            out: dict[int, KyosaiOfferBoardStatus] = {}
            for chain in chains:
                frame = chain[-1]
                locked = self._chain_locked_in_forest(all_forest, bid_boards, frame.id)
                cnt, top_price = self._chain_board_stat(chain, board_stats)
                out[frame.id] = {"bid_count": cnt, "top_unit_price": top_price, "locked": locked}
            return out

    def _board_stats_for(self, gid: int, board_ids: set[int]) -> dict[int, tuple[int, int | None]]:
        """各盤の (active 入札件数, 代表単価)。売り競り盤は最高買い単価、逆競り盤（buy 枠）は最安の希望売却単価（#239）。

        両建て band / band_abs 競り盤（#239 Phase B・#302）は両サイドの active 入札を合算し、代表単価は買い入札の最高単価とする。
        """
        if not board_ids:
            return {}
        placeholders = ",".join("?" * len(board_ids))
        rows = self._all(
            f"SELECT b.board_frame_id, COUNT(*) AS cnt, "
            f"CASE WHEN f.side='buy' THEN MIN(b.unit_price) "
            f"WHEN f.side IN ('band', 'band_abs') THEN COALESCE(MAX(CASE WHEN b.side='buy' THEN b.unit_price END), MIN(b.unit_price)) "
            f"ELSE MAX(b.unit_price) END AS top_price "
            f"FROM kyosai_offer_bids b JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            f"WHERE b.guild_id=? AND b.status='active' AND b.board_frame_id IN ({placeholders}) "
            f"GROUP BY b.board_frame_id",
            (gid, *sorted(board_ids)),
        )
        return {int(r["board_frame_id"]): (int(r["cnt"]), int(r["top_price"])) for r in rows}

    def _chain_locked_in_forest(self, all_forest: list[OfferFrame], bid_boards: set[int], frame_id: int) -> bool:
        if not bid_boards:
            return False
        chain = kyosai.find_frame_chain_any(all_forest, frame_id)
        if chain is None:
            return False
        if chain[-1].auction:
            bc = kyosai.find_auction_board_chain(chain)
            if bc is not None and bc[-1].id in bid_boards:
                return True
        return bool(_subtree_ids(chain[-1]) & bid_boards)

    def _chain_board_stat(
        self, chain: list[OfferFrame], board_stats: dict[int, tuple[int, int | None]]
    ) -> tuple[int, int | None]:
        if not chain[-1].auction:
            return 0, None
        bc = kyosai.find_auction_board_chain(chain)
        if bc is None:
            return 0, None
        return board_stats.get(bc[-1].id, (0, None))

    def _demote_outbid_rows_to_standby(
        self,
        gid: int,
        board_id: int,
        new_bidder: int,
        new_unit_price: int,
        pruned_rows: Sequence[KyosaiOfferBidRow],
        now: float,
    ) -> None:
        """押し出された下位入札を standby（返金済み補欠）へ降格する（#255・#239）。

        エスクローは全額即時返金して escrow=0 にし（資金を拘束しない）、売り入札（side='sell'。#239）は
        locked_units=0 で譲渡ロックも解除する。レコードは盤に残す。
        standby は min_required_bid_price / max_required_ask_price・top_bids・ペア上限・B/S 預かり金の計算対象外（active のみ）。
        """
        for r in pruned_rows:
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET status='standby', escrow=0, locked_units=0 WHERE id=?", (r["id"],)
            )
            if r["escrow"] > 0:
                self._account.ensure(gid, r["bidder"])
                self._account.apply(
                    gid,
                    r["bidder"],
                    r["escrow"],
                    "共済:オファー競りの入札の返金（上回られ・待機へ）",
                    kind="kyosai_auction_refund",
                )
            if r["bidder"] != new_bidder:
                if r["side"] == "sell":
                    self._note.note_for(
                        gid,
                        r["bidder"],
                        "kyosai_offer_ask_standby",
                        frame_id=board_id,
                        unit_price=new_unit_price,
                        locked=r["locked_units"],
                    )
                else:
                    self._note.note_for(
                        gid,
                        r["bidder"],
                        "kyosai_offer_bid_standby",
                        frame_id=board_id,
                        unit_price=new_unit_price,
                        refund=r["escrow"],
                    )

    def _seller_pair_active_reserved(self, gid: int, seller: int, bidder: int, *, side: str) -> int:
        """その枠作成者（seller）の盤に乗っている、bidder の active 入札の「予約額」合計（ペア上限の計算用）。

        支払方向ごとに集計する（#462: 逆方向の予約額までペア日次上限から差し引かない）:
        - side='buy'（買い入札）: bidder が seller へ支払う予約＝現金エスクロー（escrow = 単価×口数）。
          bidder（支払う側）の対 seller 支払上限の計算に使う
        - side='sell'（売り入札。逆競り）: seller が bidder へ支払う予約＝成立時の代金見込み（units × unit_price）。
          seller／枠作成者（支払う側）の対 bidder 支払上限の計算に使う
        どちらも active の間だけ拘束対象。
        """
        return self._scalar(
            "SELECT COALESCE(SUM(CASE WHEN b.side='buy' THEN b.escrow ELSE b.units * b.unit_price END), 0) "
            "FROM kyosai_offer_bids b "
            "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            "WHERE b.guild_id=? AND b.bidder=? AND b.status='active' AND b.side=? AND f.seller=?",
            (gid, bidder, side, seller),
        )

    def _seller_pair_active_reserved_outside_board(
        self, gid: int, seller: int, bidder: int, board_id: int, *, side: str
    ) -> int:
        """その売り手のほかの競り盤に残っている、その人の active 予約額の合計（#255・#239: standby 繰り上げ時のペア上限計算用）。

        side の向きは _seller_pair_active_reserved と同じ（#462: 支払方向ごとに集計する）。"""
        return self._scalar(
            "SELECT COALESCE(SUM(CASE WHEN b.side='buy' THEN b.escrow ELSE b.units * b.unit_price END), 0) "
            "FROM kyosai_offer_bids b "
            "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            "WHERE b.guild_id=? AND b.bidder=? AND b.status='active' AND b.side=? AND f.seller=? AND b.board_frame_id<>?",
            (gid, bidder, side, seller, board_id),
        )

    def kyosai_offer_bid(
        self, buyer: int, frame_id: int, unit_price: int, units: int, now: float
    ) -> Outcome[KyosaiOfferBidResult]:
        """競りオファー枠へ（単価 × 希望口数）でマルチユニット入札する。"""
        if units <= 0:
            return False, fail("kyosai_bad_units")
        if unit_price < 0:
            return False, fail("kyosai_bad_price")
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return False, fail("kyosai_gate_locked")
            self._account.ensure(gid, buyer)
            if not self._is_katagi_for(gid, buyer, now):
                return False, fail("kyosai_katagi_only")
            row = self._one(
                "SELECT seller FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND status='active' AND expiration>?",
                (frame_id, gid, now),
            )
            if row is None:
                return False, fail("kyosai_frame_not_found")
            seller = int(row["seller"])
            if seller == buyer:
                return False, fail("kyosai_bad_buyer")
            chain = kyosai.find_frame_chain(self._seller_forest_for(gid, seller, now), frame_id, now)
            if chain is None or not chain[-1].visible_to(buyer):
                return False, fail("kyosai_frame_not_found")
            frame = chain[-1]
            if frame.side != kyosai.SIDE_SELL:
                return False, fail("kyosai_frame_not_found")
            if not frame.auction:
                return False, fail("kyosai_frame_not_auction")
            board_chain = kyosai.find_auction_board_chain(chain)
            assert board_chain is not None
            board = board_chain[-1]
            if board.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
                # #239 Phase B・#302: band / band_abs 競り盤では保有 0 でも枠上限（band_abs 祖先は H − H_min）まで入札可
                eff = min(
                    kyosai.chain_sell_cap(chain), kyosai.chain_abs_sell_cap(chain, self.units_of_for(gid, seller))
                )
            else:
                # #239: 売り競り精算時の保有判定も譲渡可能口数（保有 − ロック）で行う
                eff = kyosai.effective_sell_units(chain, self.transferable_units_of_for(gid, seller))
            if eff <= 0:
                return False, fail("kyosai_frame_sold_out")
            if units > eff:
                return False, fail("kyosai_frame_bid_limit", max_units=eff)
            if unit_price < (frame.unit_price or 0):
                return False, fail("kyosai_offer_bid_low", need=frame.unit_price or 0)
            return self._place_offer_bid(gid, buyer, seller, frame, board, unit_price, units, now)

    def _place_offer_bid(
        self,
        gid: int,
        buyer: int,
        seller: int,
        frame: OfferFrame,
        board: OfferFrame,
        unit_price: int,
        units: int,
        now: float,
    ) -> Outcome[KyosaiOfferBidResult]:
        parent_map, node_caps = self._seller_frame_lookup(gid, seller)
        active_rows = self._active_bids_for_board(gid, board.id)
        existing_inputs = _to_bid_inputs(active_rows, parent_map)
        entry_chain = _chain_ids_of(frame.id, parent_map)
        min_req = kyosai_auction.min_required_bid_price(frame.unit_price or 0, entry_chain, node_caps, existing_inputs)
        if unit_price < min_req:
            return False, fail("kyosai_offer_bid_outbid", need=min_req)

        sentinel_id = (max(b.bid_id for b in existing_inputs) + 1) if existing_inputs else 1
        candidate = kyosai.AuctionBidInput(sentinel_id, buyer, unit_price, units, entry_chain)
        pruned_ids = set(kyosai_auction.find_outbid_ids(node_caps, [*existing_inputs, candidate]))
        if sentinel_id in pruned_ids:
            return False, fail("kyosai_offer_bid_outbid", need=min_req)

        pruned_rows = [r for r in active_rows if r["id"] in pruned_ids]
        own_refund = sum(r["escrow"] for r in pruned_rows if r["bidder"] == buyer)
        escrow = unit_price * units
        bal = self._account.raw_balance(gid, buyer)
        if bal + own_refund < escrow:
            return False, fail("insufficient_balance_need", need=escrow, balance=bal)

        used = self._pair_total_for(gid, seller, buyer, now)
        # #462: 予約額は支払方向ごとに数える（買い入札＝buyer が seller へ払うエスクローだけ）
        own_kept = self._seller_pair_active_reserved(gid, seller, buyer, side="buy") - own_refund
        limit = self._pair_limit_for(gid, buyer, now)
        if used + own_kept + escrow > limit:
            return False, fail("p2p_pair_limit", limit=limit, used=used + own_kept, amount=escrow)

        self._demote_outbid_rows_to_standby(gid, board.id, buyer, unit_price, pruned_rows, now)
        if escrow > 0:
            self._account.apply(gid, buyer, -escrow, "共済:オファー競りの入札（預かり）", kind="kyosai_auction_bid")
        cur = self._conn.execute(
            "INSERT INTO kyosai_offer_bids "
            "(guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, escrow, created_at, side, locked_units) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'buy', 0)",
            (gid, board.id, frame.id, buyer, unit_price, units, escrow, now),
        )
        bid_id = cur.lastrowid
        assert bid_id is not None
        return True, {
            "bid_id": bid_id,
            "frame_id": frame.id,
            "board_id": board.id,
            "seller": seller,
            "bidder": buyer,
            "unit_price": unit_price,
            "units": units,
            "escrow": escrow,
            "board_expiration": board.expiration,
            "pruned_count": len(pruned_rows),
            "side": "buy",
            "locked_units": 0,
        }

    def kyosai_offer_ask(
        self, seller: int, frame_id: int, ask_price: int, units: int, now: float
    ) -> Outcome[KyosaiOfferBidResult]:
        """買いオファーの逆競り枠へ、希望売却単価 × 希望口数で売り入札する（#239 Phase A）。

        0 <= ask_price <= 枠の unit_price（買い手の提示上限単価）。入札口数は譲渡ロック（locked_units）され、
        所有権・配当・投票権は本人のまま。現金の預かり（escrow）はない。units は自分の譲渡可能口数まで。
        """
        if units <= 0:
            return False, fail("kyosai_bad_units")
        if ask_price < 0:
            return False, fail("kyosai_bad_price")
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return False, fail("kyosai_gate_locked")
            self._account.ensure(gid, seller)
            if not self._is_katagi_for(gid, seller, now):
                return False, fail("kyosai_katagi_only")
            row = self._one(
                "SELECT seller FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND status='active' AND expiration>?",
                (frame_id, gid, now),
            )
            if row is None:
                return False, fail("kyosai_frame_not_found")
            owner = int(row["seller"])
            if owner == seller:
                return False, fail("kyosai_bad_buyer")
            chain = kyosai.find_frame_chain(self._seller_forest_for(gid, owner, now), frame_id, now)
            if chain is None or not chain[-1].visible_to(seller):
                return False, fail("kyosai_frame_not_found")
            frame = chain[-1]
            if frame.side != kyosai.SIDE_BUY:
                return False, fail("kyosai_frame_not_found")
            if not frame.auction:
                return False, fail("kyosai_frame_not_auction")
            ceiling = frame.unit_price or 0
            if ask_price > ceiling:
                return False, fail("kyosai_offer_ask_high", need=ceiling)
            board_chain = kyosai.find_auction_board_chain(chain)
            assert board_chain is not None
            board = board_chain[-1]
            parent_map, node_caps = self._seller_frame_lookup(gid, owner, side=kyosai.SIDE_BUY)
            board_room = min((node_caps.get(nid, 0) for nid in _chain_ids_of(frame.id, parent_map)), default=0)
            if board_room <= 0:
                return False, fail("kyosai_frame_sold_out")
            if units > board_room:
                return False, fail("kyosai_frame_bid_limit", max_units=board_room)
            # #239: 保有口数が 0 なら即拒否。譲渡可能口数（保有 − 既存ロック + 今回押し出す自分分）は _place_offer_ask で判定
            if self.units_of_for(gid, seller) <= 0:
                return False, fail("kyosai_no_units")
            return self._place_offer_ask(gid, seller, owner, frame, board, ask_price, units, now)

    def _place_offer_ask(
        self,
        gid: int,
        seller: int,
        owner: int,
        frame: OfferFrame,
        board: OfferFrame,
        ask_price: int,
        units: int,
        now: float,
    ) -> Outcome[KyosaiOfferBidResult]:
        """逆競り盤への売り入札を置く。安い希望売却単価ほど優先し、枠上限を超えた高単価側は standby へ押し出す（#239）。"""
        parent_map, node_caps = self._seller_frame_lookup(gid, owner, side=kyosai.SIDE_BUY)
        active_rows = self._active_sell_bids_for_board(gid, board.id)
        existing_inputs = _to_bid_inputs(active_rows, parent_map)
        entry_chain = _chain_ids_of(frame.id, parent_map)
        ceiling = frame.unit_price or 0
        max_req = kyosai_auction.max_required_ask_price(ceiling, entry_chain, node_caps, existing_inputs)
        if max_req is None:
            return False, fail("kyosai_offer_ask_full")
        if ask_price > max_req:
            return False, fail("kyosai_offer_ask_outbid", need=max_req)

        sentinel_id = (max(b.bid_id for b in existing_inputs) + 1) if existing_inputs else 1
        candidate = kyosai.AuctionBidInput(sentinel_id, seller, ask_price, units, entry_chain)
        pruned_ids = set(kyosai_auction.find_outbid_ask_ids(node_caps, [*existing_inputs, candidate]))
        if sentinel_id in pruned_ids:
            return False, fail("kyosai_offer_ask_outbid", need=max_req)

        pruned_rows = [r for r in active_rows if r["id"] in pruned_ids]
        own_pruned_locked = sum(r["locked_units"] for r in pruned_rows if r["bidder"] == seller)
        # 売り入札は現金エスクローなし。ペア日次上限は支払う側（買い手=owner）の運転資本ベースで評価（相手情報は漏らさない）
        used = self._pair_total_for(gid, seller, owner, now)
        # #462: 予約額は支払方向ごとに数える（売り入札＝owner が seller へ払う代金見込みだけ）
        own_kept = self._seller_pair_active_reserved(gid, owner, seller, side="sell") - sum(
            r["units"] * r["unit_price"] for r in pruned_rows if r["bidder"] == seller
        )
        ask_value = ask_price * units
        limit = self._pair_limit_for(gid, owner, now)
        if used + own_kept + ask_value > limit:
            return False, fail("p2p_pair_limit_counterpart")

        # 譲渡可能口数の検証は押し出し更新の前に行う（失敗時に他人の入札を降格させず、own_pruned_locked の二重加算も防ぐ）
        transferable_now = self.transferable_units_of_for(gid, seller) + own_pruned_locked
        if transferable_now <= 0:
            return False, fail("kyosai_no_units")
        if units > transferable_now:
            return False, fail("kyosai_frame_ask_limit", max_units=transferable_now)
        self._demote_outbid_rows_to_standby(gid, board.id, seller, ask_price, pruned_rows, now)
        # 譲渡ロック: locked_units に入札口数を記録（escrow は 0 のまま。所有権は移さない）
        cur = self._conn.execute(
            "INSERT INTO kyosai_offer_bids "
            "(guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, escrow, created_at, side, locked_units) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, ?, 'sell', ?)",
            (gid, board.id, frame.id, seller, ask_price, units, now, units),
        )
        bid_id = cur.lastrowid
        assert bid_id is not None
        return True, {
            "bid_id": bid_id,
            "frame_id": frame.id,
            "board_id": board.id,
            "seller": owner,
            "bidder": seller,
            "unit_price": ask_price,
            "units": units,
            "escrow": 0,
            "board_expiration": board.expiration,
            "pruned_count": len(pruned_rows),
            "side": "sell",
            "locked_units": units,
        }

    def kyosai_standby_bids_of(self, bidder: int, now: float) -> list[KyosaiStandbyBidRow]:
        """その人の待機中（返金済み補欠 standby）のオファー競り入札の一覧（#255）。盤の情報つきで、締切の早い順。"""
        with self._lock:
            gid = self._g()
            return [
                {
                    "id": int(r["id"]),
                    "board_frame_id": int(r["board_frame_id"]),
                    "entry_frame_id": int(r["entry_frame_id"]),
                    "seller": int(r["seller"]),
                    "unit_price": int(r["unit_price"]),
                    "units": int(r["units"]),
                    "board_expiration": float(r["expiration"]),
                    "board_target_kind": cast(kyosai.OfferTargetKind, r["target_kind"]),
                    "side": str(r["side"]),
                }
                for r in self._all(
                    "SELECT b.id, b.board_frame_id, b.entry_frame_id, b.unit_price, b.units, b.side, "
                    "f.seller, f.expiration, f.target_kind "
                    "FROM kyosai_offer_bids b JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
                    "WHERE b.guild_id=? AND b.bidder=? AND b.status='standby' AND f.status='active' "
                    "ORDER BY f.expiration ASC, b.id ASC",
                    (gid, bidder),
                )
            ]

    def cancel_standby_bid(self, bidder: int, bid_id: int, now: float) -> Outcome[int]:
        """自分の standby（返金済み補欠）入札をいつでも手動キャンセルする（#255）。成功時は board_frame_id。"""
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            row = self._one(
                "SELECT b.board_frame_id, b.status FROM kyosai_offer_bids b "
                "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
                "WHERE b.id=? AND b.guild_id=? AND b.bidder=? AND f.status='active'",
                (bid_id, gid, bidder),
            )
            if row is None:
                return False, fail("kyosai_bid_not_found")
            if row["status"] != "standby":
                return False, fail("kyosai_bid_not_standby")
            # #239: standby の売り入札はロック解除済み（locked_units=0）だが、明示的に 0 へ更新しておく
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET status='cancelled', settled_at=?, locked_units=0 WHERE id=?",
                (now, bid_id),
            )
            return True, int(row["board_frame_id"])
