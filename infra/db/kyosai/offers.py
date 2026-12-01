"""オファー枠（Composite パターン）の作成・編集・削除・失効・分割購入とペア上限（#193）。"""

from domain import kyosai, p2p, teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.contracts import (
    KyosaiBuyableOffer,
    KyosaiOfferFrameRow,
    KyosaiOfferPurchaseResult,
    OfferFrame,
    OfferTarget,
)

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
    }


class KyosaiRepo(Base):
    def _expire_offer_frames_for(self, guild_id: int, now: float) -> int:
        """期限切れの枠（および配下の子枠）をまとめて expired に更新する。"""
        rows = self._all(
            "WITH RECURSIVE dead(id) AS ("
            "SELECT id FROM kyosai_offer_frames WHERE guild_id=? AND status='active' AND expiration<=? "
            "UNION ALL "
            "SELECT c.id FROM kyosai_offer_frames c JOIN dead d ON c.parent_id = d.id WHERE c.status='active'"
            ") SELECT DISTINCT id FROM dead",
            (guild_id, now),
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

    def _pair_total_for(self, guild_id: int, a: int, b: int, now: float) -> int:
        """この2人（どちらが売り手でも）の、24時間の取引額の合計。P2P の取引と共済オファー購入を合算する。"""
        kyosai_sum = self._scalar(
            "SELECT COALESCE(SUM(total), 0) FROM kyosai_offer_trades WHERE guild_id=? AND traded_at>? "
            "AND ((seller=? AND buyer=?) OR (seller=? AND buyer=?))",
            (guild_id, now - DAY, a, b, b, a),
        )
        market_sum = self._scalar(
            "SELECT COALESCE(SUM(c.sold_price), 0) "
            "FROM market_listings l JOIN market_closures c ON c.listing_id = l.id "
            "WHERE l.guild_id=? AND l.status='sold' AND c.closed_at>? "
            "AND ((l.seller_id=? AND c.buyer_id=?) OR (l.seller_id=? AND c.buyer_id=?))",
            (guild_id, now - DAY, a, b, b, a),
        )
        return kyosai_sum + market_sum

    def _seller_forest_for(self, guild_id: int, seller: int, now: float) -> list[OfferFrame]:
        rows: list[KyosaiOfferFrameRow] = self._all(
            "SELECT * FROM kyosai_offer_frames "
            "WHERE guild_id=? AND seller=? AND status='active' AND expiration>? ORDER BY id",
            (guild_id, seller, now),
        )
        return kyosai.build_offer_forest(rows, now)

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
    ) -> Outcome[OfferFrame]:
        """新しいオファー枠（ルートまたは子枠）を作成する。保有口数のロックは行わない。"""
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
            ok, spec = kyosai.resolve_offer_frame_spec(
                seller=seller,
                seller_units=seller_units,
                now=now,
                parent=parent,
                parent_effective_units=parent_eff,
                units=units,
                unit_price=unit_price,
                target=target,
                expiration=expiration,
                max_unit_price=p2p.PAIR_DAILY_LIMIT,
            )
            if not ok or isinstance(spec, Failure):
                assert isinstance(spec, Failure)
                return False, spec
            cur = self._conn.execute(
                "INSERT INTO kyosai_offer_frames "
                "(guild_id, seller, parent_id, units, unit_price, target_kind, target_user_id, expiration, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
        return chain[-1], kyosai.effective_units_of_chain(chain, seller_units)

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
            frame = chain[-1]
            max_units = kyosai.effective_units_of_chain(chain[:-1], seller_units) if len(chain) > 1 else seller_units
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
                max_unit_price=p2p.PAIR_DAILY_LIMIT,
            )
            if not ok or isinstance(spec, Failure):
                assert isinstance(spec, Failure)
                return False, spec
            self._conn.execute(
                "UPDATE kyosai_offer_frames "
                "SET units=?, unit_price=?, target_kind=?, target_user_id=?, expiration=? WHERE id=?",
                (spec.units, spec.unit_price, spec.target.kind, spec.target.user_id, spec.expiration, frame_id),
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
        """買い手 buyer が購入可能な末端オファーの一覧を返す（非公開・中間ノード・残0は除く）。"""
        with self._lock:
            gid = self._g()
            rows: list[KyosaiOfferFrameRow] = self._all(
                "SELECT * FROM kyosai_offer_frames "
                "WHERE guild_id=? AND seller!=? AND status='active' AND expiration>? ORDER BY id",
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
        """末端オファー枠から指定口数を分割購入する。"""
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
                "SELECT seller FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND status='active' AND expiration>?",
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
            if not frame.is_leaf(now):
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
        fee = p2p.fee_of(total)
        bal = self._account.raw_balance(gid, buyer)
        if bal < total:
            return False, fail("insufficient_balance_need", need=total, balance=bal)
        used = self._pair_total_for(gid, frame.seller, buyer, now)
        if used + total > p2p.PAIR_DAILY_LIMIT:
            return False, fail("p2p_pair_limit", limit=p2p.PAIR_DAILY_LIMIT, used=used, amount=total)
        if total > 0:
            self._account.apply(gid, buyer, -total, "共済:口の購入")
            self._account.ensure(gid, frame.seller)
            net = total - fee
            self._account.apply(gid, frame.seller, net, "共済:口の売却", income=net)
            if fee > 0:
                self._bank.bank_income_for(gid, fee, now)
        self._move_units_for(gid, frame.seller, buyer, units, now)
        for node in chain:
            self._conn.execute("UPDATE kyosai_offer_frames SET units=units-? WHERE id=?", (units, node.id))
        self._conn.execute(
            "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (gid, frame.id, frame.seller, buyer, units, frame.unit_price, total, fee, now),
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
