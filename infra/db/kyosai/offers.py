"""オファー枠（Composite パターン）の作成・編集・削除・失効・分割購入とペア上限（#193）。"""

from domain import kyosai, p2p, teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.contracts import (
    KyosaiBuyableOffer,
    KyosaiDepthQuote,
    KyosaiOfferFill,
    KyosaiOfferFrameRow,
    KyosaiOfferPurchaseResult,
    KyosaiSellableOffer,
    OfferFrame,
    OfferSide,
    OfferTarget,
)
from infra.db.sql_loader import sql

from .auction import KyosaiRepo as Base
from .base import DAY


def _to_buyable(frame: OfferFrame, eff: int) -> KyosaiBuyableOffer:
    return {
        "id": frame.id,
        "seller": frame.seller,
        "units": frame.units,
        "effective_units": eff,
        "unit_price": frame.unit_price,
        "target_kind": frame.target.kind,
        "target_user_id": frame.target.user_id,
        "expiration": frame.expiration,
        "auction": frame.auction,
        "board_id": None,
        "board_units": frame.units,
        "board_effective_units": eff,
        "board_expiration": frame.expiration,
        "buyout_of_id": None,
        "min_bid_unit_price": frame.unit_price,
        "bid_count": 0,
        "top_bids": [],
    }


def _to_sellable(frame: OfferFrame, eff: int) -> KyosaiSellableOffer:
    return {
        "id": frame.id,
        "buyer": frame.seller,
        "units": frame.units,
        "effective_units": eff,
        "unit_price": frame.unit_price,
        "target_kind": frame.target.kind,
        "target_user_id": frame.target.user_id,
        "expiration": frame.expiration,
    }


def _to_depth_quote(frame: OfferFrame, eff: int) -> KyosaiDepthQuote:
    return {
        "frame_id": frame.id,
        "owner": frame.seller,
        "side": frame.side,
        "unit_price": frame.unit_price,
        "units": eff,
    }


_PUBLIC_VIEWER = -1  # 公開の枠だけを拾うための、だれでもない見る人


def _public_fixed_entries(forest: list[OfferFrame], owner_units: int, now: float) -> list[tuple[OfferFrame, int]]:
    """半板に出る公開の定価末端枠と、祖先枠と owner_units で縮めた実効口数（競り盤・即決バイアウトを除く。0 口は除く）。

    交差の自動約定と気配板（#252）が、同じ「公開の定価」の範囲を見るように、ここで1か所に決める。
    """
    out: list[tuple[OfferFrame, int]] = []
    for root in forest:
        for entry in root.collect_available_offers(_PUBLIC_VIEWER, owner_units, now):
            frame = entry.frame
            if entry.board is None and entry.buyout_of is None and frame.target.kind == kyosai.TARGET_PUBLIC:
                out.append((frame, entry.effective_units))
    return out


def _public_fixed_leaves(forest: list[OfferFrame], now: float) -> list[OfferFrame]:
    """半板に出る公開の定価末端枠（競り盤・即決バイアウトを除く）。交差の自動約定の対象。"""
    return [frame for frame, _ in _public_fixed_entries(forest, kyosai.TOTAL_UNITS, now)]


def _chain_units_cap(chain: list[OfferFrame], seller_units: int) -> int:
    """子枠に配れる口数の上限。売りは保有口数でも縮め、買いは枠の残口数だけで決める（残高は約定時に見る）。"""
    if chain[-1].side == kyosai.SIDE_BUY:
        return kyosai.units_cap_of_chain(chain)
    return kyosai.effective_units_of_chain(chain, seller_units)


def _buy_entries(forest: list[OfferFrame], viewer: int, budget: int, now: float) -> list[KyosaiSellableOffer]:
    """買いオファーの森から、viewer に見える末端枠を実効口数つきで拾う（実効口数 0 は除く）。"""
    out: list[KyosaiSellableOffer] = []
    for root in forest:
        for entry in root.collect_available_offers(viewer, kyosai.TOTAL_UNITS, now):
            eff = kyosai.buy_effective_units(entry.effective_units, budget, entry.frame.unit_price)
            if entry.board is None and eff > 0:
                out.append(_to_sellable(entry.frame, eff))
    return out


def _subtree_ids(frame: OfferFrame) -> set[int]:
    ids = {frame.id}
    for child in frame.children:
        ids.update(_subtree_ids(child))
    return ids


class KyosaiRepo(Base):
    def _expire_offer_frames_for(self, guild_id: int, now: float) -> int:
        """期限切れの枠（および配下の子枠）をまとめて expired に更新する（精算待ちの競り盤とその祖先は除く）。"""
        rows = self._all(
            "WITH RECURSIVE "
            "protected(id, parent_id) AS ("
            "SELECT f.id, f.parent_id FROM kyosai_offer_frames f "
            "LEFT JOIN kyosai_offer_frames p ON p.id = f.parent_id "
            "WHERE f.guild_id=? AND f.status='active' AND f.auction=1 "
            "AND (f.parent_id IS NULL OR COALESCE(p.auction, 0)=0 OR p.status!='active') "
            "UNION ALL "
            "SELECT anc.id, anc.parent_id FROM kyosai_offer_frames anc "
            "JOIN protected pr ON pr.parent_id = anc.id WHERE anc.status='active'"
            "), "
            "dead(id) AS ("
            "SELECT id FROM kyosai_offer_frames WHERE guild_id=? AND status='active' AND expiration<=? "
            "UNION ALL "
            "SELECT c.id FROM kyosai_offer_frames c JOIN dead d ON c.parent_id = d.id WHERE c.status='active'"
            ") "
            "SELECT DISTINCT id FROM dead WHERE id NOT IN (SELECT id FROM protected)",
            (guild_id, guild_id, now),
        )
        ids = [r["id"] for r in rows]
        if not ids:
            return 0
        placeholders = ",".join("?" * len(ids))
        self._conn.execute(
            f"UPDATE kyosai_offer_frames SET status='expired' WHERE id IN ({placeholders})",
            ids,
        )
        return len(ids)

    def kyosai_expire_offer_frames(self, now: float) -> int:
        with self._db.tx():
            return self._expire_offer_frames_for(self._g(), now)

    def _is_katagi_for(self, guild_id: int, user_id: int, now: float) -> bool:
        return (
            self._status_reader.status_for(guild_id, user_id, now) == teiai.KATAGI
            and self._account.debt(guild_id, user_id) == 0
        )

    def _pair_total_for(self, guild_id: int, seller: int, buyer: int, now: float) -> int:
        """支払う側 buyer から受取側 seller への、24時間の取引額の合計（方向別）。P2P の取引と共済オファー購入を合算する。"""
        kyosai_sum = self._scalar(
            sql("kyosai/offers", "sum_pair_kyosai_volume"),
            (guild_id, now - DAY, seller, buyer),
        )
        market_sum = self._scalar(
            sql("kyosai/offers", "sum_pair_market_volume"),
            (guild_id, now - DAY, seller, buyer),
        )
        return kyosai_sum + market_sum

    def _pair_limit_for(self, guild_id: int, buyer: int, now: float) -> int:
        """支払う側（買い手）の運転資本から求める、この相手への24時間の支払い上限。"""
        return p2p.pair_daily_limit_for(self._working_capital_reader(guild_id, buyer, now))

    def _seller_forest_for(self, guild_id: int, seller: int, now: float) -> list[OfferFrame]:
        rows: list[KyosaiOfferFrameRow] = self._all(
            "SELECT * FROM kyosai_offer_frames "
            "WHERE guild_id=? AND seller=? AND status='active' AND expiration>? ORDER BY id",
            (guild_id, seller, now),
        )
        return kyosai.build_offer_forest(rows, now)

    def _seller_forest_all_for(self, guild_id: int, seller: int) -> list[OfferFrame]:
        rows: list[KyosaiOfferFrameRow] = self._all(
            "SELECT * FROM kyosai_offer_frames WHERE guild_id=? AND seller=? AND status='active' ORDER BY id",
            (guild_id, seller),
        )
        return kyosai.build_offer_forest_all(rows)

    def _active_bid_boards_for(self, guild_id: int, seller: int) -> set[int]:
        rows = self._all(
            "SELECT DISTINCT b.board_frame_id "
            "FROM kyosai_offer_bids b "
            "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            "WHERE b.guild_id=? AND b.status='active' AND f.guild_id=? AND f.seller=? AND f.status='active'",
            (guild_id, guild_id, seller),
        )
        return {int(r["board_frame_id"]) for r in rows}

    def _frame_locked_by_bids_for(self, guild_id: int, seller: int, frame_id: int) -> bool:
        boards = self._active_bid_boards_for(guild_id, seller)
        if not boards:
            return False
        chain = kyosai.find_frame_chain_any(self._seller_forest_all_for(guild_id, seller), frame_id)
        if chain is None:
            return False
        if chain[-1].auction:
            bc = kyosai.find_auction_board_chain(chain)
            if bc is not None and bc[-1].id in boards:
                return True
        return bool(_subtree_ids(chain[-1]) & boards)

    def _seller_active_count_for(self, guild_id: int, seller: int, now: float) -> int:
        return self._scalar(
            "SELECT COUNT(*) FROM kyosai_offer_frames "
            "WHERE guild_id=? AND seller=? AND status='active' AND expiration>?",
            (guild_id, seller, now),
        )

    def kyosai_offer_frame_create(
        self,
        seller: int,
        now: float,
        *,
        parent_id: int | None = None,
        units: int | None = None,
        unit_price: int | None = None,
        target: OfferTarget | None = None,
        expiration: float | None = None,
        auction: bool | None = None,
        side: OfferSide | None = None,
    ) -> Outcome[OfferFrame]:
        """新しいオファー枠（ルートまたは子枠）を作成する。保有口数も残高もロックしない。

        side は売り（既定）か買い。子枠は親の向きを継ぐ。買いのルート枠の口数は「総口数 − 自分の保有口数」まで。
        """
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return False, fail("kyosai_gate_locked")
            self._account.ensure(gid, seller)
            if not self._is_katagi_for(gid, seller, now):
                return False, fail("kyosai_katagi_only")
            if self._seller_active_count_for(gid, seller, now) >= kyosai.OFFER_MAX_FRAMES_PER_USER:
                return False, fail("kyosai_frame_max_active", max=kyosai.OFFER_MAX_FRAMES_PER_USER)
            seller_units = self.units_of_for(gid, seller)
            parent, parent_eff = self._resolve_parent_for(gid, seller, parent_id, seller_units, now)
            if parent_id is not None and parent is None:
                return False, fail("kyosai_frame_not_found")
            root_side = side if parent is None else parent.side
            root_limit = kyosai.buy_root_unit_limit(seller_units) if root_side == kyosai.SIDE_BUY else seller_units
            ok, spec = kyosai.resolve_offer_frame_spec(
                seller=seller,
                seller_units=root_limit,
                now=now,
                parent=parent,
                parent_effective_units=parent_eff,
                units=units,
                unit_price=unit_price,
                target=target,
                expiration=expiration,
                auction=auction,
                max_unit_price=None,  # 単価の固定上限は設けない（約定・入札時に支払う側の動的上限で見る）
                side=side,
            )
            if not ok or isinstance(spec, Failure):
                assert isinstance(spec, Failure)
                return False, spec
            cur = self._conn.execute(
                "INSERT INTO kyosai_offer_frames "
                "(guild_id, seller, parent_id, units, unit_price, target_kind, target_user_id, expiration, created_at, "
                "auction, side) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    gid,
                    seller,
                    parent_id,
                    spec.units,
                    spec.unit_price,
                    spec.target.kind,
                    spec.target.user_id,
                    spec.expiration,
                    now,
                    1 if spec.auction else 0,
                    spec.side,
                ),
            )
            frame_id = cur.lastrowid
            assert frame_id is not None
            return True, OfferFrame(
                id=frame_id,
                seller=seller,
                units=spec.units,
                unit_price=spec.unit_price,
                target=spec.target,
                expiration=spec.expiration,
                parent_id=parent_id,
                children=(),
                auction=spec.auction,
                side=spec.side,
            )

    def _resolve_parent_for(
        self, guild_id: int, seller: int, parent_id: int | None, seller_units: int, now: float
    ) -> tuple[OfferFrame | None, int | None]:
        if parent_id is None:
            return None, None
        forest = self._seller_forest_for(guild_id, seller, now)
        chain = kyosai.find_frame_chain(forest, parent_id, now)
        if chain is None:
            return None, None
        return chain[-1], _chain_units_cap(chain, seller_units)

    def _adding_auction_to_bidded_board(
        self, guild_id: int, seller: int, chain: list[OfferFrame], new_auction: bool
    ) -> bool:
        frame = chain[-1]
        if not new_auction or frame.auction or len(chain) <= 1:
            return False
        parent_board = kyosai.find_auction_board_chain(chain[:-1])
        if parent_board is None:
            return False
        return parent_board[-1].id in self._active_bid_boards_for(guild_id, seller)

    def kyosai_offer_frame_edit(
        self,
        seller: int,
        frame_id: int,
        now: float,
        *,
        units: int | None = None,
        unit_price: int | None = None,
        target: OfferTarget | None = None,
        expiration: float | None = None,
        auction: bool | None = None,
    ) -> Outcome[OfferFrame]:
        """既存オファー枠を編集する。親の期限を縮めた場合は子孫の期限も再帰的に丸める。"""
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return False, fail("kyosai_gate_locked")
            self._account.ensure(gid, seller)
            if not self._is_katagi_for(gid, seller, now):
                return False, fail("kyosai_katagi_only")
            seller_units = self.units_of_for(gid, seller)
            chain = kyosai.find_frame_chain(self._seller_forest_for(gid, seller, now), frame_id, now)
            if chain is None:
                return False, fail("kyosai_frame_not_found")
            if self._frame_locked_by_bids_for(gid, seller, frame_id):
                return False, fail("kyosai_frame_has_bids")
            frame = chain[-1]
            if len(chain) > 1:
                max_units = _chain_units_cap(chain[:-1], seller_units)
            elif frame.side == kyosai.SIDE_BUY:
                max_units = kyosai.buy_root_unit_limit(seller_units)
            else:
                max_units = seller_units
            parent_exp = chain[-2].expiration if len(chain) > 1 else None
            ok, spec = kyosai.resolve_offer_frame_edit(
                frame=frame,
                seller=seller,
                max_units=max_units,
                now=now,
                parent_exp=parent_exp,
                units=units,
                unit_price=unit_price,
                target=target,
                expiration=expiration,
                auction=auction,
                max_unit_price=None,  # 単価の固定上限は設けない（約定・入札時に支払う側の動的上限で見る）
            )
            if not ok or isinstance(spec, Failure):
                assert isinstance(spec, Failure)
                return False, spec
            if self._adding_auction_to_bidded_board(gid, seller, chain, spec.auction):
                return False, fail("kyosai_frame_has_bids")
            self._conn.execute(
                "UPDATE kyosai_offer_frames "
                "SET units=?, unit_price=?, target_kind=?, target_user_id=?, expiration=?, auction=? WHERE id=?",
                (
                    spec.units,
                    spec.unit_price,
                    spec.target.kind,
                    spec.target.user_id,
                    spec.expiration,
                    1 if spec.auction else 0,
                    frame_id,
                ),
            )
            if spec.expiration < frame.expiration:
                self._clamp_descendant_expirations(frame_id, spec.expiration)
            updated = kyosai.find_frame_chain(self._seller_forest_for(gid, seller, now), frame_id, now)
            assert updated is not None
            return True, updated[-1]

    def _clamp_descendant_expirations(self, root_id: int, max_exp: float) -> None:
        self._conn.execute(
            "WITH RECURSIVE sub(id) AS ("
            "SELECT id FROM kyosai_offer_frames WHERE parent_id=? AND status='active' "
            "UNION ALL "
            "SELECT c.id FROM kyosai_offer_frames c JOIN sub s ON c.parent_id = s.id WHERE c.status='active'"
            ") "
            "UPDATE kyosai_offer_frames SET expiration = MIN(expiration, ?) WHERE id IN (SELECT id FROM sub)",
            (root_id, max_exp),
        )

    def kyosai_offer_frame_delete(self, seller: int, frame_id: int, now: float) -> Outcome[int]:
        """オファー枠（配下の子孫すべてを含む）を手動削除する。削除した枠数を返す。"""
        with self._db.tx():
            gid = self._g()
            self._expire_offer_frames_for(gid, now)
            exists = self._one(
                "SELECT 1 FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND seller=? AND status='active'",
                (frame_id, gid, seller),
            )
            if exists is None:
                return False, fail("kyosai_frame_not_found")
            if self._frame_locked_by_bids_for(gid, seller, frame_id):
                return False, fail("kyosai_frame_has_bids")
            rows = self._all(
                "WITH RECURSIVE sub(id) AS ("
                "SELECT id FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND seller=? AND status='active' "
                "UNION ALL "
                "SELECT c.id FROM kyosai_offer_frames c JOIN sub s ON c.parent_id = s.id WHERE c.status='active'"
                ") SELECT DISTINCT id FROM sub",
                (frame_id, gid, seller),
            )
            ids = [r["id"] for r in rows]
            placeholders = ",".join("?" * len(ids))
            self._conn.execute(
                f"UPDATE kyosai_offer_frames SET status='deleted' WHERE id IN ({placeholders})",
                ids,
            )
            return True, len(ids)

    def kyosai_offer_frames_of(self, seller: int, now: float) -> list[OfferFrame]:
        with self._lock:
            return self._seller_forest_for(self._g(), seller, now)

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
        out: list[KyosaiBuyableOffer] = []
        for root in kyosai.build_offer_forest(rows, now):
            for leaf, eff in root.collect_buyable_leaves(buyer, seller_units, now):
                out.append(_to_buyable(leaf, eff))
        return out

    def kyosai_buyable_offers(self, buyer: int, now: float) -> list[KyosaiBuyableOffer]:
        """買い手 buyer が購入・入札可能なオファーの一覧を返す（非公開・中間ノード・残0は除く）。"""
        with self._lock:
            gid = self._g()
            rows: list[KyosaiOfferFrameRow] = self._all(
                "SELECT * FROM kyosai_offer_frames "
                "WHERE guild_id=? AND seller!=? AND status='active' AND expiration>? AND side='sell' ORDER BY id",
                (gid, buyer, now),
            )
            by_seller: dict[int, list[KyosaiOfferFrameRow]] = {}
            for r in rows:
                by_seller.setdefault(r["seller"], []).append(r)
            offers: list[KyosaiBuyableOffer] = []
            for seller, seller_rows in by_seller.items():
                offers.extend(self._collect_seller_buyable(gid, seller, seller_rows, buyer, now))
            offers.sort(key=lambda o: (0 if o["target_kind"] == kyosai.TARGET_USER else 1, o["unit_price"], o["id"]))
            return offers

    def kyosai_offer_buy(self, buyer: int, frame_id: int, units: int, now: float) -> Outcome[KyosaiOfferPurchaseResult]:
        """末端定価オファー枠から指定口数を分割購入する。"""
        if units <= 0:
            return False, fail("kyosai_bad_units")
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
                "SELECT seller FROM kyosai_offer_frames "
                "WHERE id=? AND guild_id=? AND status='active' AND expiration>? AND side='sell'",
                (frame_id, gid, now),
            )
            if row is None:
                return False, fail("kyosai_frame_not_found")
            seller = int(row["seller"])
            if seller == buyer:
                return False, fail("kyosai_bad_buyer")
            chain = kyosai.find_frame_chain(self._seller_forest_for(gid, seller, now), frame_id, now)
            if chain is None:
                return False, fail("kyosai_frame_not_found")
            frame = chain[-1]
            if frame.auction:
                return False, fail("kyosai_frame_is_auction")
            if not frame.is_leaf(now) or bool(_subtree_ids(frame) & self._active_bid_boards_for(gid, seller)):
                return False, fail("kyosai_frame_not_leaf")
            if not frame.visible_to(buyer):
                return False, fail("kyosai_frame_not_found")
            eff = kyosai.effective_units_of_chain(chain, self.units_of_for(gid, seller))
            if eff <= 0:
                return False, fail("kyosai_frame_sold_out")
            if units > eff:
                return False, fail("kyosai_frame_buy_limit", max_units=eff)
            return self._execute_offer_purchase(gid, buyer, chain, eff, units, now)

    def _execute_offer_purchase(
        self,
        gid: int,
        buyer: int,
        chain: list[OfferFrame],
        eff: int,
        units: int,
        now: float,
    ) -> Outcome[KyosaiOfferPurchaseResult]:
        frame = chain[-1]
        total = units * frame.unit_price
        bal = self._account.raw_balance(gid, buyer)
        if bal < total:
            return False, fail("insufficient_balance_need", need=total, balance=bal)
        used = self._pair_total_for(gid, frame.seller, buyer, now)
        limit = self._pair_limit_for(gid, buyer, now)
        if used + total > limit:
            return False, fail("p2p_pair_limit", limit=limit, used=used, amount=total)
        total, fee = self._settle_fill_for(
            gid,
            seller=frame.seller,
            buyer=buyer,
            units=units,
            unit_price=frame.unit_price,
            chains=(chain,),
            trade_frame_id=frame.id,
            now=now,
        )
        return True, {
            "frame_id": frame.id,
            "seller": frame.seller,
            "buyer": buyer,
            "units": units,
            "unit_price": frame.unit_price,
            "total": total,
            "fee": fee,
            "remaining_effective_units": eff - units,
        }

    def _settle_fill_for(
        self,
        gid: int,
        *,
        seller: int,
        buyer: int,
        units: int,
        unit_price: int,
        chains: tuple[list[OfferFrame], ...],
        trade_frame_id: int,
        now: float,
    ) -> tuple[int, int]:
        """1件の約定を精算する（代金・手数料・口の移動・枠の残口数・取引記録）。検証は呼ぶ側で済ませる。(総額, 手数料)。"""
        total = units * unit_price
        fee = p2p.fee_of(total)
        if total > 0:
            self._account.apply(gid, buyer, -total, "共済:口の購入", kind="kyosai_unit_buy")
            self._account.ensure(gid, seller)
            net = total - fee
            self._account.apply(gid, seller, net, "共済:口の売却", income=net, kind="kyosai_unit_sell")
            if fee > 0:
                self._bank.bank_income_for(gid, fee, now)
        self._move_units_for(gid, seller, buyer, units, now)
        for chain in chains:
            for node in chain:
                self._conn.execute("UPDATE kyosai_offer_frames SET units=units-? WHERE id=?", (units, node.id))
        self._conn.execute(
            "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (gid, trade_frame_id, seller, buyer, units, unit_price, total, fee, now),
        )
        return total, fee

    # 買いオファー（#234）: 口を持つ人が、自分に見える買い枠へ売る

    def _buy_frame_effective_for(self, gid: int, chain: list[OfferFrame], unit_price: int) -> int:
        return kyosai.buy_effective_units(
            kyosai.units_cap_of_chain(chain), self._account.raw_balance(gid, chain[-1].seller), unit_price
        )

    def kyosai_sellable_offers(self, seller: int, now: float) -> list[KyosaiSellableOffer]:
        """口を持つ seller に見える買いオファーの一覧（売り手向けの半板）。口が 0 なら空。

        あなた宛ての枠を先頭に、その下を単価の高い順に並べる。買い手がカタギでない枠と、実効口数が 0 の枠は出さない。
        """
        with self._lock:
            gid = self._g()
            if self.units_of_for(gid, seller) <= 0:
                return []
            rows: list[KyosaiOfferFrameRow] = self._all(
                "SELECT * FROM kyosai_offer_frames "
                "WHERE guild_id=? AND seller!=? AND status='active' AND expiration>? AND side='buy' ORDER BY id",
                (gid, seller, now),
            )
            by_buyer: dict[int, list[KyosaiOfferFrameRow]] = {}
            for r in rows:
                by_buyer.setdefault(r["seller"], []).append(r)
            offers: list[KyosaiSellableOffer] = []
            for buyer, buyer_rows in by_buyer.items():
                if not self._is_katagi_for(gid, buyer, now):
                    continue
                budget = self._account.raw_balance(gid, buyer)
                offers.extend(_buy_entries(kyosai.build_offer_forest(buyer_rows, now), seller, budget, now))
            offers.sort(key=lambda o: (0 if o["target_kind"] == kyosai.TARGET_USER else 1, -o["unit_price"], o["id"]))
            return offers

    def kyosai_depth_quotes(self, now: float) -> list[KyosaiDepthQuote]:
        """気配板（#252）に載せる、全員公開・定価・末端の枠と実効口数（特定ユーザー宛て・非公開・競り・子を持つ親は除く）。

        実効口数は半板と同じ: 売りは min(枠と祖先枠の残口数, 出品者の保有口数)、
        買いは min(枠と祖先枠の残口数, 買い手の残高 // 単価)。買い手がカタギでない買い枠と、実効口数 0 の枠は入れない。
        """
        with self._lock:
            gid = self._g()
            rows: list[KyosaiOfferFrameRow] = self._all(
                "SELECT * FROM kyosai_offer_frames WHERE guild_id=? AND status='active' AND expiration>? ORDER BY id",
                (gid, now),
            )
            by_owner: dict[int, list[KyosaiOfferFrameRow]] = {}
            for r in rows:
                by_owner.setdefault(r["seller"], []).append(r)
            quotes: list[KyosaiDepthQuote] = []
            for owner, owner_rows in by_owner.items():
                forest = kyosai.build_offer_forest(owner_rows, now)
                sells = [f for f in forest if f.side == kyosai.SIDE_SELL]
                for frame, eff in _public_fixed_entries(sells, self.units_of_for(gid, owner), now):
                    quotes.append(_to_depth_quote(frame, eff))
                buys = [f for f in forest if f.side == kyosai.SIDE_BUY]
                if not buys or not self._is_katagi_for(gid, owner, now):
                    continue
                budget = self._account.raw_balance(gid, owner)
                for frame, cap in _public_fixed_entries(buys, kyosai.TOTAL_UNITS, now):
                    eff = kyosai.buy_effective_units(cap, budget, frame.unit_price)
                    if eff > 0:
                        quotes.append(_to_depth_quote(frame, eff))
            return quotes

    def kyosai_offer_sell(
        self, seller: int, frame_id: int, units: int, now: float
    ) -> Outcome[KyosaiOfferPurchaseResult]:
        """末端の買いオファー枠へ、指定口数を分割して売る（1〜min(実効口数, 自分の保有口数)）。"""
        if units <= 0:
            return False, fail("kyosai_bad_units")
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
                "SELECT seller FROM kyosai_offer_frames "
                "WHERE id=? AND guild_id=? AND status='active' AND expiration>? AND side='buy'",
                (frame_id, gid, now),
            )
            if row is None:
                return False, fail("kyosai_frame_not_found")
            buyer = int(row["seller"])
            if buyer == seller:
                return False, fail("kyosai_bad_buyer")
            chain = kyosai.find_frame_chain(self._seller_forest_for(gid, buyer, now), frame_id, now)
            if chain is None or not chain[-1].visible_to(seller):
                return False, fail("kyosai_frame_not_found")
            frame = chain[-1]
            if not frame.is_leaf(now):
                return False, fail("kyosai_frame_not_leaf")
            have = self.units_of_for(gid, seller)
            if have <= 0:
                return False, fail("kyosai_no_units")
            eff = self._buy_frame_effective_for(gid, chain, frame.unit_price)
            if eff <= 0 or not self._is_katagi_for(gid, buyer, now):
                return False, fail("kyosai_buy_frame_exhausted")
            limit = min(eff, have)
            if units > limit:
                return False, fail("kyosai_frame_sell_limit", max_units=limit)
            total = units * frame.unit_price
            used = self._pair_total_for(gid, seller, buyer, now)
            limit = self._pair_limit_for(gid, buyer, now)
            if used + total > limit:
                # 売り手には相手（買い手）の上限額・運転資本を漏らさない専用エラーを返す
                return False, fail("p2p_pair_limit_counterparty")
            total, fee = self._settle_fill_for(
                gid,
                seller=seller,
                buyer=buyer,
                units=units,
                unit_price=frame.unit_price,
                chains=(chain,),
                trade_frame_id=frame.id,
                now=now,
            )
            self._note.note_for(
                gid,
                buyer,
                "kyosai_offer_bought",
                frame_id=frame.id,
                units=units,
                unit_price=frame.unit_price,
                total=total,
            )
            return True, {
                "frame_id": frame.id,
                "seller": seller,
                "buyer": buyer,
                "units": units,
                "unit_price": frame.unit_price,
                "total": total,
                "fee": fee,
                "remaining_effective_units": eff - units,
            }

    # 交差の自動約定（#234）: 公開の定価どうしで、買い単価 >= 売り単価になったら、先に出ていた枠の単価で約定させる

    def kyosai_offer_cross(self, owner: int, frame_id: int, now: float) -> list[KyosaiOfferFill]:
        """作成・編集した枠 frame_id が反対側の公開の定価枠と交差していれば、自動で約定させる。約定した分を返す。"""
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now) or not self._is_katagi_for(gid, owner, now):
                return []
            taker = next(
                (f for f in _public_fixed_leaves(self._seller_forest_for(gid, owner, now), now) if f.id == frame_id),
                None,
            )
            if taker is None:
                return []
            fills: list[KyosaiOfferFill] = []
            for maker in self._crossing_makers_for(gid, taker, now):
                fill = self._fill_crossing_for(gid, taker, maker, now)
                if fill is not None:
                    fills.append(fill)
            return fills

    def _crossing_makers_for(self, gid: int, taker: OfferFrame, now: float) -> list[OfferFrame]:
        """taker と交差する、ほかの人の公開の定価末端枠。約定させる順（買う側から見て有利な単価順、同じ単価は古い枠から）。"""
        opposite = kyosai.SIDE_SELL if taker.side == kyosai.SIDE_BUY else kyosai.SIDE_BUY
        owners = self._all(
            "SELECT DISTINCT seller FROM kyosai_offer_frames "
            "WHERE guild_id=? AND seller!=? AND status='active' AND expiration>? AND side=?",
            (gid, taker.seller, now, opposite),
        )
        makers: list[OfferFrame] = []
        for r in owners:
            for frame in _public_fixed_leaves(self._seller_forest_for(gid, int(r["seller"]), now), now):
                buy_price, sell_price = (
                    (taker.unit_price, frame.unit_price)
                    if taker.side == kyosai.SIDE_BUY
                    else (frame.unit_price, taker.unit_price)
                )
                if frame.side == opposite and kyosai.offers_cross(buy_price, sell_price):
                    makers.append(frame)
        if taker.side == kyosai.SIDE_BUY:
            makers.sort(key=lambda f: (f.unit_price, f.id))
        else:
            makers.sort(key=lambda f: (-f.unit_price, f.id))
        return makers

    def _fill_crossing_for(self, gid: int, taker: OfferFrame, maker: OfferFrame, now: float) -> KyosaiOfferFill | None:
        """taker と maker を、いまの残り・保有口数・残高・ペア上限の範囲で約定させる（できなければ None）。"""
        t_chain = kyosai.find_frame_chain(self._seller_forest_for(gid, taker.seller, now), taker.id, now)
        m_chain = kyosai.find_frame_chain(self._seller_forest_for(gid, maker.seller, now), maker.id, now)
        if t_chain is None or m_chain is None or not self._is_katagi_for(gid, maker.seller, now):
            return None
        seller, buyer = (maker.seller, taker.seller) if taker.side == kyosai.SIDE_BUY else (taker.seller, maker.seller)
        price = maker.unit_price
        units = kyosai.fill_units(
            taker_units=kyosai.units_cap_of_chain(t_chain),
            maker_units=kyosai.units_cap_of_chain(m_chain),
            seller_units=self.units_of_for(gid, seller),
            buyer_budget=self._account.raw_balance(gid, buyer),
            pair_room=self._pair_limit_for(gid, buyer, now) - self._pair_total_for(gid, seller, buyer, now),
            unit_price=price,
        )
        if units <= 0:
            return None
        total, fee = self._settle_fill_for(
            gid,
            seller=seller,
            buyer=buyer,
            units=units,
            unit_price=price,
            chains=(t_chain, m_chain),
            trade_frame_id=maker.id,
            now=now,
        )
        code = "kyosai_offer_bought" if maker.side == kyosai.SIDE_BUY else "kyosai_offer_sold"
        self._note.note_for(gid, maker.seller, code, frame_id=maker.id, units=units, unit_price=price, total=total)
        return {
            "maker_frame_id": maker.id,
            "taker_frame_id": taker.id,
            "seller": seller,
            "buyer": buyer,
            "units": units,
            "unit_price": price,
            "total": total,
            "fee": fee,
        }
