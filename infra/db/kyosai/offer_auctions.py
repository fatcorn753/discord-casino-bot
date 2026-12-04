"""オファー枠の競り（auction=True）入札・押し出しの standby（返金済み補欠）降格・締切の active 優先＋standby 遅延評価精算（#194・#255）。"""

from collections.abc import Sequence
from typing import cast

from domain import kyosai, p2p
from domain.errors import Outcome, fail
from domain.ports.contracts import (
    KyosaiBuyableOffer,
    KyosaiOfferAuctionResult,
    KyosaiOfferAuctionWinner,
    KyosaiOfferBidResult,
    KyosaiOfferBidRow,
    KyosaiOfferBidSummary,
    KyosaiOfferBoardStatus,
    KyosaiOfferFrameRow,
    KyosaiStandbyBidRow,
    OfferFrame,
)

from .auction import KyosaiRepo as Base
from .offers import _subtree_ids


def _chain_ids_of(frame_id: int, parent_map: dict[int, int | None]) -> tuple[int, ...]:
    rev: list[int] = []
    cur: int | None = frame_id
    while cur is not None:
        rev.append(cur)
        cur = parent_map.get(cur)
    rev.reverse()
    return tuple(rev)


def _to_bid_inputs(
    rows: Sequence[KyosaiOfferBidRow], parent_map: dict[int, int | None]
) -> list[kyosai.AuctionBidInput]:
    return [
        kyosai.AuctionBidInput(
            bid_id=r["id"],
            bidder=r["bidder"],
            unit_price=r["unit_price"],
            units=r["units"],
            chain_ids=_chain_ids_of(r["entry_frame_id"], parent_map),
        )
        for r in rows
    ]


def _board_closure_ids(frame: OfferFrame) -> list[int]:
    """競り盤の閉鎖対象となる枠 ID 一覧を収集する（配下の独立サブ競り盤は除く）。"""
    ids = [frame.id]
    for child in frame.children:
        if child.auction and not frame.auction:
            continue
        ids.extend(_board_closure_ids(child))
    return ids


def _bid_summaries(rows: Sequence[KyosaiOfferBidRow], limit: int = 5) -> list[KyosaiOfferBidSummary]:
    return [
        {"id": r["id"], "bidder": r["bidder"], "unit_price": r["unit_price"], "units": r["units"]} for r in rows[:limit]
    ]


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
    def _seller_frame_lookup(self, guild_id: int, seller: int) -> tuple[dict[int, int | None], dict[int, int]]:
        """(親マップ, 各枠の売り側の残り上限)。min_delta が None（親委譲）の枠は総口数を上限として扱う。"""
        rows = self._all(
            "SELECT id, parent_id, min_delta, net_delta FROM kyosai_offer_frames WHERE guild_id=? AND seller=?",
            (guild_id, seller),
        )
        parent_map = {int(r["id"]): (int(r["parent_id"]) if r["parent_id"] is not None else None) for r in rows}
        node_caps = {
            int(r["id"]): (
                int(r["net_delta"]) - int(r["min_delta"]) if r["min_delta"] is not None else kyosai.TOTAL_UNITS
            )
            for r in rows
        }
        return parent_map, node_caps

    def _active_bids_for_board(self, guild_id: int, board_id: int) -> list[KyosaiOfferBidRow]:
        return self._all(
            "SELECT * FROM kyosai_offer_bids WHERE guild_id=? AND board_frame_id=? AND status='active' "
            "ORDER BY unit_price DESC, id ASC",
            (guild_id, board_id),
        )

    def _standby_bids_for_board(self, guild_id: int, board_id: int) -> list[KyosaiOfferBidRow]:
        """盤上の待機中（返金済み補欠）入札。active とは別に遅延評価する（#255）。"""
        return self._all(
            "SELECT * FROM kyosai_offer_bids WHERE guild_id=? AND board_frame_id=? AND status='standby' "
            "ORDER BY unit_price DESC, id ASC",
            (guild_id, board_id),
        )

    def _open_bids_for_board(self, guild_id: int, board_id: int) -> list[KyosaiOfferBidRow]:
        """盤上の未精算の入札すべて（active + standby。取消時の返金対象）。"""
        return self._all(
            "SELECT * FROM kyosai_offer_bids WHERE guild_id=? AND board_frame_id=? AND status IN ('active', 'standby') "
            "ORDER BY unit_price DESC, id ASC",
            (guild_id, board_id),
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
        if seller_units <= 0:
            return []
        available = []
        for root in kyosai.build_offer_forest(rows, now):
            available.extend(root.collect_available_offers(buyer, seller_units, now, total_units=kyosai.TOTAL_UNITS))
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
            min_req = kyosai.min_required_bid_price(entry.frame.unit_price or 0, entry_chain, node_caps, bid_inputs)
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
        if not board_ids:
            return {}
        placeholders = ",".join("?" * len(board_ids))
        rows = self._all(
            f"SELECT board_frame_id, COUNT(*) AS cnt, MAX(unit_price) AS top_price "
            f"FROM kyosai_offer_bids WHERE guild_id=? AND status='active' AND board_frame_id IN ({placeholders}) "
            f"GROUP BY board_frame_id",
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
        """押し出された下位入札を standby（返金済み補欠）へ降格する（#255）。

        エスクローは全額即時返金して escrow=0 にし（資金を拘束しない）、レコードは盤に残す。
        standby は min_required_bid_price・top_bids・ペア上限・B/S 預かり金の計算対象外（active のみ）。
        """
        for r in pruned_rows:
            self._conn.execute("UPDATE kyosai_offer_bids SET status='standby', escrow=0 WHERE id=?", (r["id"],))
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
                self._note.note_for(
                    gid,
                    r["bidder"],
                    "kyosai_offer_bid_standby",
                    frame_id=board_id,
                    unit_price=new_unit_price,
                    refund=r["escrow"],
                )

    def _seller_pair_active_escrow(self, gid: int, seller: int, bidder: int) -> int:
        return self._scalar(
            "SELECT COALESCE(SUM(b.escrow), 0) "
            "FROM kyosai_offer_bids b "
            "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            "WHERE b.guild_id=? AND b.bidder=? AND b.status='active' AND f.seller=?",
            (gid, bidder, seller),
        )

    def _seller_pair_active_escrow_outside_board(self, gid: int, seller: int, bidder: int, board_id: int) -> int:
        """その売り手のほかの競り盤に残っている、その人の active 預かり金の合計（#255: standby 繰り上げ時のペア上限計算用）。"""
        return self._scalar(
            "SELECT COALESCE(SUM(b.escrow), 0) "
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
            eff = kyosai.effective_sell_units(chain, self.units_of_for(gid, seller))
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
        min_req = kyosai.min_required_bid_price(frame.unit_price or 0, entry_chain, node_caps, existing_inputs)
        if unit_price < min_req:
            return False, fail("kyosai_offer_bid_outbid", need=min_req)

        sentinel_id = (max(b.bid_id for b in existing_inputs) + 1) if existing_inputs else 1
        candidate = kyosai.AuctionBidInput(sentinel_id, buyer, unit_price, units, entry_chain)
        pruned_ids = set(kyosai.find_outbid_ids(node_caps, [*existing_inputs, candidate]))
        if sentinel_id in pruned_ids:
            return False, fail("kyosai_offer_bid_outbid", need=min_req)

        pruned_rows = [r for r in active_rows if r["id"] in pruned_ids]
        own_refund = sum(r["escrow"] for r in pruned_rows if r["bidder"] == buyer)
        escrow = unit_price * units
        bal = self._account.raw_balance(gid, buyer)
        if bal + own_refund < escrow:
            return False, fail("insufficient_balance_need", need=escrow, balance=bal)

        used = self._pair_total_for(gid, seller, buyer, now)
        own_kept = self._seller_pair_active_escrow(gid, seller, buyer) - own_refund
        limit = self._pair_limit_for(gid, buyer, now)
        if used + own_kept + escrow > limit:
            return False, fail("p2p_pair_limit", limit=limit, used=used + own_kept, amount=escrow)

        self._demote_outbid_rows_to_standby(gid, board.id, buyer, unit_price, pruned_rows, now)
        if escrow > 0:
            self._account.apply(gid, buyer, -escrow, "共済:オファー競りの入札（預かり）", kind="kyosai_auction_bid")
        cur = self._conn.execute(
            "INSERT INTO kyosai_offer_bids "
            "(guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, escrow, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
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
                }
                for r in self._all(
                    "SELECT b.id, b.board_frame_id, b.entry_frame_id, b.unit_price, b.units, "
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
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET status='cancelled', settled_at=? WHERE id=?", (now, bid_id)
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
                "SELECT f.id, f.seller, f.target_kind "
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
    ) -> KyosaiOfferAuctionResult:
        for b in bids:
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET status='cancelled', settled_at=? WHERE id=?", (now, b["id"])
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
        }

    def _settle_single_board(
        self, gid: int, board_id: int, seller: int, target_kind: kyosai.OfferTargetKind, now: float
    ) -> KyosaiOfferAuctionResult:
        """1つの競り盤を精算する（#255: active 優先配分 → 余剰があれば standby を遅延評価）。"""
        bids = self._active_bids_for_board(gid, board_id)
        standby = self._standby_bids_for_board(gid, board_id)
        parent_map, node_caps = self._seller_frame_lookup(gid, seller)
        board_chain = _chain_ids_of(board_id, parent_map)
        seller_units = self.units_of_for(gid, seller)
        available_units = max(0, min(seller_units, *(node_caps.get(nid, 0) for nid in board_chain)))
        if available_units <= 0 or not self._is_katagi_for(gid, seller, now):
            return self._cancel_due_board(
                gid, board_id, seller, target_kind, self._open_bids_for_board(gid, board_id), now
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
                - self._seller_pair_active_escrow_outside_board(gid, seller, uid, board_id),
            )
            for uid in standby_bidders
        }
        bidder_cash = {uid: self._account.raw_balance(gid, uid) for uid in standby_bidders}
        allocs, consumed = kyosai.allocate_auction_bids(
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
    ) -> KyosaiOfferAuctionResult:
        standby_ids = standby_ids or set()
        winners: list[KyosaiOfferAuctionWinner] = []
        sold_units = total_sum = fee_sum = refunded_bids = 0
        for a in allocs:
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET won_units=?, status=?, settled_at=? WHERE id=?",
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
                # 売りの競り精算: チェーン全祖先の net_delta を売った分だけ減らす（v15）
                self._conn.execute("UPDATE kyosai_offer_frames SET net_delta = net_delta - ? WHERE id=?", (used_u, nid))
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
        """進行中のオファー競り入札預かり金を B/S の預かり金（escrow）へ加算する。"""
        with self._lock:
            for r in self._all(
                "SELECT bidder, COALESCE(SUM(escrow), 0) AS total "
                "FROM kyosai_offer_bids WHERE guild_id=? AND status='active' GROUP BY bidder",
                (guild_id,),
            ):
                if r["total"] > 0:
                    totals[r["bidder"]] = totals.get(r["bidder"], 0) + int(r["total"])
