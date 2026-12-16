"""オファー枠の競り（auction=True）入札・押し出しの standby（返金済み補欠）降格・締切の active 優先＋standby 遅延評価精算（#194・#255）。

#239 Phase A では買い枠の逆競り（buy auction）も扱う: 売り入札（side='sell'）は現金エスクローではなく譲渡ロック
（locked_units。所有権は本人のまま）で担保し、安い希望売却単価順（同単価先着）に優先し、締切で買い手の残高と
買い枠上限の範囲で約定する。押し出し時はロック解除＋standby 降格。
"""

from collections.abc import Sequence
from typing import cast

from domain import kyosai, kyosai_auction, p2p
from domain.errors import Outcome, fail
from domain.ports.contracts import (
    KyosaiBuyableOffer,
    KyosaiOfferAuctionResult,
    KyosaiOfferAuctionWinner,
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

        両建て band 競り盤（#239 Phase B）は両サイドの active 入札を合算し、代表単価は買い入札の最高単価とする。
        """
        if not board_ids:
            return {}
        placeholders = ",".join("?" * len(board_ids))
        rows = self._all(
            f"SELECT b.board_frame_id, COUNT(*) AS cnt, "
            f"CASE WHEN f.side='buy' THEN MIN(b.unit_price) "
            f"WHEN f.side='band' THEN COALESCE(MAX(CASE WHEN b.side='buy' THEN b.unit_price END), MIN(b.unit_price)) "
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

    def _seller_pair_active_reserved(self, gid: int, seller: int, bidder: int) -> int:
        """その枠作成者（seller）の盤に乗っている、bidder の active 入札の「予約額」合計（#239: ペア上限の計算用）。

        買い入札（side='buy'）は現金エスクロー（escrow = 単価×口数）、売り入札（side='sell'。逆競り）は
        成立時の代金見込み（units × unit_price）を数える。どちらも active の間だけ拘束対象。
        """
        return self._scalar(
            "SELECT COALESCE(SUM(CASE WHEN b.side='buy' THEN b.escrow ELSE b.units * b.unit_price END), 0) "
            "FROM kyosai_offer_bids b "
            "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            "WHERE b.guild_id=? AND b.bidder=? AND b.status='active' AND f.seller=?",
            (gid, bidder, seller),
        )

    def _seller_pair_active_reserved_outside_board(self, gid: int, seller: int, bidder: int, board_id: int) -> int:
        """その売り手のほかの競り盤に残っている、その人の active 予約額の合計（#255・#239: standby 繰り上げ時のペア上限計算用）。"""
        return self._scalar(
            "SELECT COALESCE(SUM(CASE WHEN b.side='buy' THEN b.escrow ELSE b.units * b.unit_price END), 0) "
            "FROM kyosai_offer_bids b "
            "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            "WHERE b.guild_id=? AND b.bidder=? AND b.status='active' AND f.seller=? AND b.board_frame_id<>?",
            (gid, bidder, seller, board_id),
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
        own_kept = self._seller_pair_active_reserved(gid, seller, buyer) - own_refund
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
        own_kept = self._seller_pair_active_reserved(gid, owner, seller) - sum(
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

    def kyosai_settle_offer_auctions(self, now: float) -> list[KyosaiOfferAuctionResult]:
        """締切を過ぎた競りオファー枠を高単価順（同単価先着）で動的調節配分・精算する。

        同一 tick で複数盤が締切を迎えた場合は (expiration ASC, frame_id ASC) の決定論的順序で 1 盤ずつ精算し、
        前の盤の net_delta 更新を次の盤の枠評価へ即座に反映させる（#255）。
        """
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            if self._gate_locked_for(gid, now):
                return []
            due_boards = self._all(
                "SELECT f.id, f.seller, f.target_kind, f.side "
                "FROM kyosai_offer_frames f "
                "LEFT JOIN kyosai_offer_frames p ON p.id = f.parent_id "
                "WHERE f.guild_id=? AND f.status='active' AND f.auction=1 AND f.expiration<=? "
                "AND (f.parent_id IS NULL OR COALESCE(p.auction, 0)=0 OR p.status!='active') "
                "ORDER BY f.expiration ASC, f.id ASC",
                (gid, now),
            )
            results: list[KyosaiOfferAuctionResult] = []
            for row in due_boards:
                target_kind = cast(kyosai.OfferTargetKind, row["target_kind"])
                side = str(row["side"])
                if side == kyosai.SIDE_BUY:
                    # 逆競り盤（buy 枠の競り。#239）: 安い売り入札順に買い手の残高と枠上限の範囲で約定する
                    results.append(
                        self._settle_single_reverse_board(gid, int(row["id"]), int(row["seller"]), target_kind, now)
                    )
                elif side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
                    # 両建て band / band_abs 競り盤（#239 Phase B・#302）: 買い入札と売り入札を同時ネッティング精算する
                    results.append(
                        self._settle_single_band_board(
                            gid, int(row["id"]), int(row["seller"]), target_kind, now, board_side=side
                        )
                    )
                else:
                    results.append(self._settle_single_board(gid, int(row["id"]), int(row["seller"]), target_kind, now))
            self._post_cross_scan_for(gid, now)  # 競り精算で口が動いて復活した待機枠の事後交差を拾う（#251）
            return results

    def _close_board_frames(self, gid: int, seller: int, board_id: int, new_status: str) -> None:
        forest = self._seller_forest_all_for(gid, seller)
        chain = kyosai.find_frame_chain_any(forest, board_id)
        if chain is None:
            return
        ids = _board_closure_ids(chain[-1])
        placeholders = ",".join("?" * len(ids))
        self._conn.execute(
            f"UPDATE kyosai_offer_frames SET status=? WHERE id IN ({placeholders})",
            (new_status, *ids),
        )

    def _cancel_due_board(
        self,
        gid: int,
        board_id: int,
        seller: int,
        target_kind: kyosai.OfferTargetKind,
        bids: Sequence[KyosaiOfferBidRow],
        now: float,
        side: str = kyosai.SIDE_SELL,
    ) -> KyosaiOfferAuctionResult:
        for b in bids:
            # #239: 自動取消時も売り入札の譲渡ロックは必ず解除する（escrow=0 の売り入札には返金なし）
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET status='cancelled', settled_at=?, locked_units=0 WHERE id=?",
                (now, b["id"]),
            )
            if b["escrow"] > 0:
                self._account.ensure(gid, b["bidder"])
                self._account.apply(
                    gid,
                    b["bidder"],
                    b["escrow"],
                    "共済:オファー競りの入札の返金（枠自動取消）",
                    kind="kyosai_auction_refund",
                )
            self._note.note_for(
                gid,
                b["bidder"],
                "kyosai_offer_auction_cancelled",
                frame_id=board_id,
                refund=b["escrow"],
                standby=b["status"] == "standby",
                side=b["side"],
            )
        self._close_board_frames(gid, seller, board_id, "deleted")
        return {
            "frame_id": board_id,
            "seller": seller,
            "target_kind": target_kind,
            "status": "cancelled",
            "available_units": 0,
            "sold_units": 0,
            "total": 0,
            "fee": 0,
            "refunded_bids": len(bids),
            "winners": [],
            "side": side,
        }

    def _settle_single_board(
        self, gid: int, board_id: int, seller: int, target_kind: kyosai.OfferTargetKind, now: float
    ) -> KyosaiOfferAuctionResult:
        """1つの競り盤を精算する（#255: active 優先配分 → 余剰があれば standby を遅延評価）。"""
        bids = self._active_bids_for_board(gid, board_id, side="buy")
        standby = self._standby_bids_for_board(gid, board_id, side="buy")
        parent_map, node_caps = self._seller_frame_lookup(gid, seller)
        board_chain = _chain_ids_of(board_id, parent_map)
        # #239: 売り競り精算時の保有判定は譲渡可能口数（保有 − 売り入札ロック）で行う
        seller_units = self.transferable_units_of_for(gid, seller)
        available_units = max(0, min(seller_units, *(node_caps.get(nid, 0) for nid in board_chain)))
        if available_units <= 0 or not self._is_katagi_for(gid, seller, now):
            return self._cancel_due_board(
                gid, board_id, seller, target_kind, self._open_bids_for_board(gid, board_id, side="buy"), now
            )
        if not bids and not standby:
            self._close_board_frames(gid, seller, board_id, "expired")
            return {
                "frame_id": board_id,
                "seller": seller,
                "target_kind": target_kind,
                "status": "unsold",
                "available_units": available_units,
                "sold_units": 0,
                "total": 0,
                "fee": 0,
                "refunded_bids": 0,
                "winners": [],
                "side": kyosai.SIDE_SELL,
            }
        bidders = {b["bidder"] for b in (*bids, *standby)}
        eligible = frozenset(uid for uid in bidders if self._is_katagi_for(gid, uid, now))
        pelica_room = {
            uid: max(0, self._pair_limit_for(gid, uid, now) - self._pair_total_for(gid, seller, uid, now))
            for uid in bidders
        }
        # standby の繰り上げは預かり金ゼロなので、その時点の残高と、ほかの盤に残る active 預かり金もペア上限に数える
        standby_bidders = {b["bidder"] for b in standby}
        standby_room = {
            uid: max(
                0,
                self._pair_limit_for(gid, uid, now)
                - self._pair_total_for(gid, seller, uid, now)
                - self._seller_pair_active_reserved_outside_board(gid, seller, uid, board_id),
            )
            for uid in standby_bidders
        }
        bidder_cash = {uid: self._account.raw_balance(gid, uid) for uid in standby_bidders}
        allocs, consumed = kyosai_auction.allocate_auction_bids(
            seller_units,
            node_caps,
            _to_bid_inputs(bids, parent_map),
            bidder_pelica_room=pelica_room,
            eligible_bidders=eligible,
            standby_bids=_to_bid_inputs(standby, parent_map),
            standby_bidder_room=standby_room,
            bidder_cash=bidder_cash,
        )
        return self._apply_auction_allocations(
            gid,
            board_id,
            seller,
            target_kind,
            available_units,
            allocs,
            consumed,
            now,
            standby_ids={b["id"] for b in standby},
            side=kyosai.SIDE_SELL,
        )

    def _apply_auction_allocations(
        self,
        gid: int,
        board_id: int,
        seller: int,
        target_kind: kyosai.OfferTargetKind,
        available_units: int,
        allocs: Sequence[kyosai.BidAllocation],
        consumed: dict[int, int],
        now: float,
        standby_ids: set[int] | None = None,
        side: str = kyosai.SIDE_SELL,
    ) -> KyosaiOfferAuctionResult:
        standby_ids = standby_ids or set()
        winners: list[KyosaiOfferAuctionWinner] = []
        sold_units = total_sum = fee_sum = refunded_bids = 0
        for a in allocs:
            # #239: 精算で確定した入札は譲渡ロックも解除する（売り入札の locked_units=0）
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET won_units=?, status=?, settled_at=?, locked_units=0 WHERE id=?",
                (a.won_units, a.status, now, a.bid_id),
            )
            if a.won_units > 0:
                total = a.won_units * a.unit_price
                fee = p2p.fee_of(total)
                if a.wallet_charge > 0:
                    # standby（預かり金ゼロ）の繰り上げ約定分は、ここで wallet から引き落とす（#255）
                    self._account.ensure(gid, a.bidder)
                    self._account.apply(
                        gid,
                        a.bidder,
                        -a.wallet_charge,
                        "共済:オファー競りの落札代金（待機入札の繰り上げ）",
                        kind="kyosai_auction_bid",
                    )
                self._settle_winning_bid(gid, board_id, seller, a, total, fee, now)
                winners.append(
                    {"buyer": a.bidder, "units": a.won_units, "unit_price": a.unit_price, "total": total, "fee": fee}
                )
                sold_units += a.won_units
                total_sum += total
                fee_sum += fee
            if a.refund_amount > 0:
                refunded_bids += 1
                self._refund_settlement_diff(gid, a)
            self._notify_settlement_bid(gid, board_id, a, standby=a.bid_id in standby_ids)
        for nid, used_u in consumed.items():
            if used_u > 0:
                # 売りの競り精算: チェーン全祖先の net_delta を売った分だけ減らす（v15。band_abs は H を直接参照するため 0 のまま維持 #238）
                self._conn.execute(
                    "UPDATE kyosai_offer_frames SET net_delta = net_delta - ? WHERE id=? AND side != 'band_abs'",
                    (used_u, nid),
                )
        self._close_board_frames(gid, seller, board_id, "expired")
        if sold_units > 0:
            self._note.note_for(
                gid,
                seller,
                "kyosai_offer_auction_sold",
                frame_id=board_id,
                units=sold_units,
                total=total_sum,
                fee=fee_sum,
                net=total_sum - fee_sum,
            )
        return {
            "frame_id": board_id,
            "seller": seller,
            "target_kind": target_kind,
            "status": "settled" if sold_units > 0 else "unsold",
            "available_units": available_units,
            "sold_units": sold_units,
            "total": total_sum,
            "fee": fee_sum,
            "refunded_bids": refunded_bids,
            "winners": winners,
            "side": side,
        }

    def _settle_winning_bid(
        self,
        gid: int,
        board_id: int,
        seller: int,
        alloc: kyosai.BidAllocation,
        total: int,
        fee: int,
        now: float,
    ) -> None:
        self._move_units_for(gid, seller, alloc.bidder, alloc.won_units, now)
        if total > 0:
            net = total - fee
            if net > 0:
                self._account.ensure(gid, seller)
                self._account.apply(gid, seller, net, "共済:口の売却（競り）", income=net, kind="kyosai_unit_sell")
            if fee > 0:
                self._bank.bank_income_for(gid, fee, now)
        self._conn.execute(
            "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (gid, board_id, seller, alloc.bidder, alloc.won_units, alloc.unit_price, total, fee, now),
        )

    def _refund_settlement_diff(self, gid: int, alloc: kyosai.BidAllocation) -> None:
        reason = (
            "共済:オファー競りの入札の返金（差額）" if alloc.won_units > 0 else "共済:オファー競りの入札の返金（落選）"
        )
        self._account.ensure(gid, alloc.bidder)
        self._account.apply(gid, alloc.bidder, alloc.refund_amount, reason, kind="kyosai_auction_refund")

    def _notify_settlement_bid(self, gid: int, board_id: int, alloc: kyosai.BidAllocation, *, standby: bool) -> None:
        total = alloc.won_units * alloc.unit_price
        if alloc.status == "won":
            self._note.note_for(
                gid,
                alloc.bidder,
                "kyosai_offer_bid_won",
                frame_id=board_id,
                units=alloc.won_units,
                total=total,
                standby=standby,
            )
            return
        if alloc.status == "partial":
            self._note.note_for(
                gid,
                alloc.bidder,
                "kyosai_offer_bid_partial",
                frame_id=board_id,
                won_units=alloc.won_units,
                requested_units=alloc.requested_units,
                total=total,
                refund=alloc.refund_amount,
                standby=standby,
            )
            return
        self._note.note_for(
            gid, alloc.bidder, "kyosai_offer_bid_lost", frame_id=board_id, refund=alloc.refund_amount, standby=standby
        )

    def collect_bid_escrow(self, guild_id: int, totals: dict[int, int]) -> None:
        """進行中のオファー競り入札の現金預かり金を B/S の預かり金（escrow）へ加算する。

        #239: 売り入札（side='sell'。逆競り）は escrow=0（譲渡ロックのみ）なので対象外。
        """
        with self._lock:
            for r in self._all(
                "SELECT bidder, COALESCE(SUM(escrow), 0) AS total "
                "FROM kyosai_offer_bids WHERE guild_id=? AND status='active' AND side='buy' GROUP BY bidder",
                (guild_id,),
            ):
                if r["total"] > 0:
                    totals[r["bidder"]] = totals.get(r["bidder"], 0) + int(r["total"])

    # ----------------------------- 逆競り盤（buy 枠の競り）の締切精算（#239 Phase A） ----------------------------- #

    def _settle_single_reverse_board(
        self, gid: int, board_id: int, owner: int, target_kind: kyosai.OfferTargetKind, now: float
    ) -> KyosaiOfferAuctionResult:
        """1つの逆競り盤（buy 枠の auction=True）を精算する（#239）。

        安い売り入札（unit_price ASC, id ASC）優先で、買い枠の実買い上限（max_delta − net_delta の祖先 chain）と
        買い手（枠作成者）の残高 // 単価・総口数 − 保有口数・売り手の譲渡可能口数・カタギ資格・ペア日次上限の範囲で約定する。
        まず active を配分し、余剰が残った場合のみ standby をその時点の譲渡可能口数等で遅延評価する。
        """
        bids = self._active_sell_bids_for_board(gid, board_id)
        standby = self._standby_bids_for_board(gid, board_id, side="sell")
        parent_map, node_caps = self._seller_frame_lookup(gid, owner, side=kyosai.SIDE_BUY)
        board_chain = _chain_ids_of(board_id, parent_map)
        buyer_units_cap = max(0, kyosai.TOTAL_UNITS - self.units_of_for(gid, owner))
        buyer_cash = self._account.raw_balance(gid, owner)
        available_units = max(0, min(buyer_units_cap, *(node_caps.get(nid, 0) for nid in board_chain)))
        if available_units <= 0 or not self._is_katagi_for(gid, owner, now):
            return self._cancel_due_board(
                gid,
                board_id,
                owner,
                target_kind,
                self._open_bids_for_board(gid, board_id, side="sell"),
                now,
                side=kyosai.SIDE_BUY,
            )
        if not bids and not standby:
            self._close_board_frames(gid, owner, board_id, "expired")
            return {
                "frame_id": board_id,
                "seller": owner,
                "target_kind": target_kind,
                "status": "unsold",
                "available_units": available_units,
                "sold_units": 0,
                "total": 0,
                "fee": 0,
                "refunded_bids": 0,
                "winners": [],
                "side": kyosai.SIDE_BUY,
            }
        bidders = {b["bidder"] for b in (*bids, *standby)}
        eligible = frozenset(uid for uid in bidders if self._is_katagi_for(gid, uid, now))
        # #239: 各売り手のその時点の譲渡可能口数とペア日次上限の残枠。この盤自体のロックは精算で解除される
        # 成立に使われるので、自分のこの盤へのロック分は譲渡可能に足し戻す
        own_locked: dict[int, int] = {}
        for b in (*bids, *standby):
            own_locked[b["bidder"]] = own_locked.get(b["bidder"], 0) + int(b["locked_units"])
        transferable = {uid: self.transferable_units_of_for(gid, uid) + own_locked.get(uid, 0) for uid in bidders}
        owner_limit = self._pair_limit_for(gid, owner, now)
        pair_room = {
            uid: max(
                0,
                owner_limit
                - self._pair_total_for(gid, uid, owner, now)
                - self._seller_pair_active_reserved_outside_board(gid, owner, uid, board_id),
            )
            for uid in bidders
        }
        allocs, consumed = kyosai_auction.allocate_reverse_auction_bids(
            buyer_units_cap,
            buyer_cash,
            node_caps,
            _to_bid_inputs(bids, parent_map),
            seller_transferable=transferable,
            eligible_sellers=eligible,
            seller_pair_room=pair_room,
            standby_bids=_to_bid_inputs(standby, parent_map),
        )
        return self._apply_reverse_allocations(
            gid,
            board_id,
            owner,
            target_kind,
            available_units,
            allocs,
            consumed,
            now,
            standby_ids={b["id"] for b in standby},
        )

    def _apply_reverse_allocations(
        self,
        gid: int,
        board_id: int,
        owner: int,
        target_kind: kyosai.OfferTargetKind,
        available_units: int,
        allocs: Sequence[kyosai.BidAllocation],
        consumed: dict[int, int],
        now: float,
        standby_ids: set[int] | None = None,
    ) -> KyosaiOfferAuctionResult:
        """逆競り盤の配分結果を適用する（#239）。買い手から代金を引き落とし、売り手へ手数料 5% 控除後を支払い、
        保有口数を売り手→買い手へ移転し、売り手の locked_units を解除する。買い枠なので祖先チェーンの net_delta は +won。"""
        standby_ids = standby_ids or set()
        winners: list[KyosaiOfferAuctionWinner] = []
        sold_units = total_sum = fee_sum = 0
        for a in allocs:
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET won_units=?, status=?, settled_at=?, locked_units=0 WHERE id=?",
                (a.won_units, a.status, now, a.bid_id),
            )
            if a.won_units > 0:
                total = a.won_units * a.unit_price
                fee = p2p.fee_of(total)
                if total > 0:
                    # 買い手（枠作成者）から代金を引き落とし、売り手へ手数料控除後を支払う
                    self._account.ensure(gid, owner)
                    self._account.apply(gid, owner, -total, "共済:オファー逆競りの買い代金", kind="kyosai_unit_buy")
                    net = total - fee
                    self._account.ensure(gid, a.bidder)
                    self._account.apply(
                        gid, a.bidder, net, "共済:口の売却（逆競り）", income=net, kind="kyosai_unit_sell"
                    )
                if fee > 0:
                    self._bank.bank_income_for(gid, fee, now)
                self._move_units_for(gid, a.bidder, owner, a.won_units, now)
                self._conn.execute(
                    "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (gid, board_id, a.bidder, owner, a.won_units, a.unit_price, total, fee, now),
                )
                winners.append(
                    {"buyer": a.bidder, "units": a.won_units, "unit_price": a.unit_price, "total": total, "fee": fee}
                )
                sold_units += a.won_units
                total_sum += total
                fee_sum += fee
            self._notify_reverse_bid(gid, board_id, a, standby=a.bid_id in standby_ids)
        for nid, used_u in consumed.items():
            if used_u > 0:
                # 逆競り（買い枠）の精算: チェーン全祖先の net_delta を買った分だけ増やす（買い = +。band_abs は 0 のまま維持 #302）
                self._conn.execute(
                    "UPDATE kyosai_offer_frames SET net_delta = net_delta + ? WHERE id=? AND side != 'band_abs'",
                    (used_u, nid),
                )
        self._close_board_frames(gid, owner, board_id, "expired")
        if sold_units > 0:
            self._note.note_for(
                gid,
                owner,
                "kyosai_offer_auction_bought",
                frame_id=board_id,
                units=sold_units,
                total=total_sum,
                fee=fee_sum,
                spent=total_sum,
            )
        return {
            "frame_id": board_id,
            "seller": owner,
            "target_kind": target_kind,
            "status": "settled" if sold_units > 0 else "unsold",
            "available_units": available_units,
            "sold_units": sold_units,
            "total": total_sum,
            "fee": fee_sum,
            "refunded_bids": 0,
            "winners": winners,
            "side": kyosai.SIDE_BUY,
        }

    def _notify_reverse_bid(self, gid: int, board_id: int, alloc: kyosai.BidAllocation, *, standby: bool) -> None:
        """逆競りの各売り入札者へ結果を通知する（#239）。"""
        total = alloc.won_units * alloc.unit_price
        if alloc.status == "won":
            self._note.note_for(
                gid,
                alloc.bidder,
                "kyosai_offer_ask_won",
                frame_id=board_id,
                units=alloc.won_units,
                total=total,
                standby=standby,
            )
            return
        if alloc.status == "partial":
            self._note.note_for(
                gid,
                alloc.bidder,
                "kyosai_offer_ask_partial",
                frame_id=board_id,
                won_units=alloc.won_units,
                requested_units=alloc.requested_units,
                total=total,
                standby=standby,
            )
            return
        self._note.note_for(gid, alloc.bidder, "kyosai_offer_ask_lost", frame_id=board_id, standby=standby)

    # ----------------------------- 両建て band 競り盤の同時ネッティング精算（#239 Phase B） ----------------------------- #

    def _settle_single_band_board(
        self,
        gid: int,
        board_id: int,
        owner: int,
        target_kind: kyosai.OfferTargetKind,
        now: float,
        *,
        board_side: str = kyosai.SIDE_BAND,
    ) -> KyosaiOfferAuctionResult:
        """1つの両建て band 競り盤（band の auction=True）を同時ネッティング精算する（#239 Phase B）。

        買い入札（side='buy'。売り競り子経由・現金エスクロー）と売り入札（side='sell'。逆競り子経由・譲渡ロック）を
        kyosai_auction.allocate_band_auction_netting に渡し、ペア相殺 → 片側精算 → standby 遅延評価の順で約定する。
        保有 0 口・残高 0 で始まった盤でも、両サイドに入札があればペア相殺で成立する可能性を評価してから、
        1 口も約定しないときだけ自動取消する。
        """
        bids_buy = self._active_bids_for_board(gid, board_id, side="buy")
        standby_buy = self._standby_bids_for_board(gid, board_id, side="buy")
        bids_sell = self._active_sell_bids_for_board(gid, board_id)
        standby_sell = self._standby_bids_for_board(gid, board_id, side="sell")
        all_open = (*bids_buy, *standby_buy, *bids_sell, *standby_sell)
        parent_map, sell_caps = self._seller_frame_lookup(gid, owner, side=kyosai.SIDE_SELL)
        _, buy_caps = self._seller_frame_lookup(gid, owner, side=kyosai.SIDE_BUY)
        if not all_open:
            self._close_board_frames(gid, owner, board_id, "expired")
            return {
                "frame_id": board_id,
                "seller": owner,
                "target_kind": target_kind,
                "status": "unsold",
                "available_units": max(0, sell_caps.get(board_id, 0)) + max(0, buy_caps.get(board_id, 0)),
                "sold_units": 0,
                "total": 0,
                "fee": 0,
                "refunded_bids": 0,
                "winners": [],
                "side": board_side,
            }
        if not self._is_katagi_for(gid, owner, now):
            return self._cancel_due_board(gid, board_id, owner, target_kind, all_open, now, side=board_side)
        bidders = {b["bidder"] for b in all_open}
        eligible = frozenset(uid for uid in bidders if self._is_katagi_for(gid, uid, now))
        # この盤自体の売り入札ロックは精算で解除されて成立に使われるので、譲渡可能口数に足し戻す
        own_locked: dict[int, int] = {}
        for b in all_open:
            if b["side"] == "sell":
                own_locked[b["bidder"]] = own_locked.get(b["bidder"], 0) + int(b["locked_units"])
        transferable = {uid: self.transferable_units_of_for(gid, uid) + own_locked.get(uid, 0) for uid in bidders}
        owner_limit = self._pair_limit_for(gid, owner, now)
        buyer_pair_room = {
            uid: max(
                0,
                self._pair_limit_for(gid, uid, now)
                - self._pair_total_for(gid, owner, uid, now)
                - self._seller_pair_active_reserved_outside_board(gid, owner, uid, board_id),
            )
            for uid in bidders
        }
        seller_pair_room = {
            uid: max(
                0,
                owner_limit
                - self._pair_total_for(gid, uid, owner, now)
                - self._seller_pair_active_reserved_outside_board(gid, owner, uid, board_id),
            )
            for uid in bidders
        }
        standby_buy_cash = {b["bidder"]: self._account.raw_balance(gid, b["bidder"]) for b in standby_buy}
        result = kyosai_auction.allocate_band_auction_netting(
            node_sell_caps=sell_caps,
            node_buy_caps=buy_caps,
            owner_holdings=self.units_of_for(gid, owner),
            owner_cash=self._account.raw_balance(gid, owner),
            total_units=kyosai.TOTAL_UNITS,
            active_buy_bids=_to_bid_inputs(bids_buy, parent_map),
            active_sell_bids=_to_bid_inputs(bids_sell, parent_map),
            standby_buy_bids=_to_bid_inputs(standby_buy, parent_map),
            standby_sell_bids=_to_bid_inputs(standby_sell, parent_map),
            eligible_bidders=eligible,
            bidder_cash=standby_buy_cash,
            seller_transferable=transferable,
            buyer_pair_room=buyer_pair_room,
            seller_pair_room=seller_pair_room,
        )
        if result.won_sell_units <= 0 and result.won_buy_units <= 0:
            # 0 口も約定できないときだけ自動取消（ペア相殺の可能性はすでに評価済み）
            return self._cancel_due_board(gid, board_id, owner, target_kind, all_open, now, side=board_side)
        standby_ids = {b["id"] for b in (*standby_buy, *standby_sell)}
        return self._apply_band_netting(
            gid,
            board_id,
            owner,
            target_kind,
            result,
            now,
            standby_ids=standby_ids,
            available_units=max(0, sell_caps.get(board_id, 0)) + max(0, buy_caps.get(board_id, 0)),
            board_side=board_side,
        )

    def _apply_band_netting(
        self,
        gid: int,
        board_id: int,
        owner: int,
        target_kind: kyosai.OfferTargetKind,
        result: kyosai_auction.BandNettingResult,
        now: float,
        *,
        standby_ids: set[int],
        available_units: int,
        board_side: str = kyosai.SIDE_BAND,
    ) -> KyosaiOfferAuctionResult:
        """band 競り盤のネッティング結果を適用する（#239 Phase B）。

        買い入札（side='buy'）の約定ではオーナーが売り手（手数料はオーナー負担）、売り入札（side='sell'）の約定では
        オーナーが買い手（手数料は売り手負担）。全入札の譲渡ロックは解除し、未約定エスクローは返金する。
        net_delta は売り子チェーンを -won_sell、買い子チェーンを +won_buy で更新する（共有の band と祖先には
        正味の won_buy - won_sell が乗る）。
        """
        winners: list[KyosaiOfferAuctionWinner] = []
        traded_units = total_sum = fee_sum = refunded_bids = 0
        for a in result.allocations:
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET won_units=?, status=?, settled_at=?, locked_units=0 WHERE id=?",
                (a.won_units, a.status, now, a.bid_id),
            )
        # 口の移動は「売り脚（bidder→オーナー）を先に、買い脚（オーナー→bidder）を後に」の順で行う。
        # ペア相殺を含むのでオーナーの保有が一時的に負にならないよう、かつ配分関数が
        # H + won_buy >= won_sell を保証している（片側の売り脚は保有 H の範囲でしか約定しない）順序にする
        for a in result.allocations:
            if a.side == "sell" and a.won_units > 0:
                self._move_units_for(gid, a.bidder, owner, a.won_units, now)
        for a in result.allocations:
            if a.side != "buy" or a.won_units <= 0:
                continue
            total = a.won_units * a.unit_price
            fee = p2p.fee_of(total)
            if a.wallet_charge > 0:
                # standby（預かり金ゼロ）の繰り上げ約定分はここで wallet から引き落とす
                self._account.ensure(gid, a.bidder)
                self._account.apply(
                    gid,
                    a.bidder,
                    -a.wallet_charge,
                    "共済:バンド競りの落札代金（待機入札の繰り上げ）",
                    kind="kyosai_auction_bid",
                )
            self._move_units_for(gid, owner, a.bidder, a.won_units, now)
            if total > 0:
                net = total - fee
                if net > 0:
                    self._account.ensure(gid, owner)
                    self._account.apply(
                        gid, owner, net, "共済:口の売却（バンド競り）", income=net, kind="kyosai_unit_sell"
                    )
                if fee > 0:
                    self._bank.bank_income_for(gid, fee, now)
            self._conn.execute(
                "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (gid, board_id, owner, a.bidder, a.won_units, a.unit_price, total, fee, now),
            )
            winners.append(
                {"buyer": a.bidder, "units": a.won_units, "unit_price": a.unit_price, "total": total, "fee": fee}
            )
            traded_units += a.won_units
            total_sum += total
            fee_sum += fee
        for a in result.allocations:
            if a.side != "sell" or a.won_units <= 0:
                continue
            total = a.won_units * a.unit_price
            fee = p2p.fee_of(total)
            if total > 0:
                self._account.ensure(gid, owner)
                self._account.apply(gid, owner, -total, "共済:バンド競りの買い代金", kind="kyosai_unit_buy")
                net = total - fee
                self._account.ensure(gid, a.bidder)
                self._account.apply(
                    gid, a.bidder, net, "共済:口の売却（バンド競り）", income=net, kind="kyosai_unit_sell"
                )
                if fee > 0:
                    self._bank.bank_income_for(gid, fee, now)
            self._conn.execute(
                "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (gid, board_id, a.bidder, owner, a.won_units, a.unit_price, total, fee, now),
            )
            winners.append(
                {"buyer": owner, "units": a.won_units, "unit_price": a.unit_price, "total": total, "fee": fee}
            )
            traded_units += a.won_units
            total_sum += total
            fee_sum += fee
        for a in result.allocations:
            if a.refund_amount > 0:
                refunded_bids += 1
                self._refund_settlement_diff(gid, a)
            if a.side == "buy":
                self._notify_settlement_bid(gid, board_id, a, standby=a.bid_id in standby_ids)
            else:
                self._notify_reverse_bid(gid, board_id, a, standby=a.bid_id in standby_ids)
        for nid, used_u in result.consumed_sell.items():
            if used_u > 0:
                self._conn.execute(
                    "UPDATE kyosai_offer_frames SET net_delta = net_delta - ? WHERE id=? AND side != 'band_abs'",
                    (used_u, nid),
                )
        for nid, used_u in result.consumed_buy.items():
            if used_u > 0:
                self._conn.execute(
                    "UPDATE kyosai_offer_frames SET net_delta = net_delta + ? WHERE id=? AND side != 'band_abs'",
                    (used_u, nid),
                )
        self._close_board_frames(gid, owner, board_id, "expired")
        if traded_units > 0:
            self._note.note_for(
                gid,
                owner,
                "kyosai_offer_band_auction_settled",
                frame_id=board_id,
                sold_units=result.won_sell_units,
                bought_units=result.won_buy_units,
                units=traded_units,
                total=total_sum,
                fee=fee_sum,
            )
        return {
            "frame_id": board_id,
            "seller": owner,
            "target_kind": target_kind,
            "status": "settled" if traded_units > 0 else "unsold",
            "available_units": available_units,
            "sold_units": traded_units,
            "total": total_sum,
            "fee": fee_sum,
            "refunded_bids": refunded_bids,
            "winners": winners,
            "side": board_side,
        }
