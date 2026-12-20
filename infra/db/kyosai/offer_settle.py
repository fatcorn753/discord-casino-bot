"""オファー枠競りの締切精算（#194・#255・#239 Phase A/B）: 通常盤・逆競り盤（buy 枠）・両建て band 盤の精算と、入札エスクローの回収。

入札・押し出しの降格など、精算より前の処理は offer_auctions.py。
"""

from collections.abc import Sequence
from typing import cast

from domain import kyosai, kyosai_auction, p2p
from domain.ports.contracts import (
    KyosaiOfferAuctionResult,
    KyosaiOfferAuctionWinner,
    KyosaiOfferBidRow,
)

from .offer_auctions import KyosaiRepo as Base
from .offer_auctions import _board_closure_ids
from .offers import _chain_ids_of, _to_bid_inputs


class KyosaiRepo(Base):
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
        # #462: 予約額は支払方向ごとに数える（ここでは入札者 uid が seller へ払う買い入札のエスクローだけ）
        standby_bidders = {b["bidder"] for b in standby}
        standby_room = {
            uid: max(
                0,
                self._pair_limit_for(gid, uid, now)
                - self._pair_total_for(gid, seller, uid, now)
                - self._seller_pair_active_reserved_outside_board(gid, seller, uid, board_id, side="buy"),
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
        # #462: 予約額は支払方向ごとに数える（ここでは枠作成者 owner が売り手 uid へ払う売り入札の代金見込みだけ）
        pair_room = {
            uid: max(
                0,
                owner_limit
                - self._pair_total_for(gid, uid, owner, now)
                - self._seller_pair_active_reserved_outside_board(gid, owner, uid, board_id, side="sell"),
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
        # #462: band_abs ノードの残枠は net_delta ではなく実行中の保有口数 H から導出させるため、区間を別途渡す
        # （ペア相殺は H を変えないのに caps をシフトすると残枠が水増しされ、H が [H_min, H_max] を逸脱しうる）
        abs_bands = {
            int(r["id"]): (r["min_delta"], r["max_delta"])
            for r in self._all(
                "SELECT id, min_delta, max_delta FROM kyosai_offer_frames "
                "WHERE guild_id=? AND seller=? AND side='band_abs'",
                (gid, owner),
            )
        }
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
        # #462: 予約額は支払方向ごとに数える。買い入札側は入札者 uid が owner へ払う分（side='buy'）、
        # 売り入札側は owner が売り手 uid へ払う分（side='sell'）だけをそれぞれのペア上限から差し引く
        buyer_pair_room = {
            uid: max(
                0,
                self._pair_limit_for(gid, uid, now)
                - self._pair_total_for(gid, owner, uid, now)
                - self._seller_pair_active_reserved_outside_board(gid, owner, uid, board_id, side="buy"),
            )
            for uid in bidders
        }
        seller_pair_room = {
            uid: max(
                0,
                owner_limit
                - self._pair_total_for(gid, uid, owner, now)
                - self._seller_pair_active_reserved_outside_board(gid, owner, uid, board_id, side="sell"),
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
            abs_bands=abs_bands,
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
