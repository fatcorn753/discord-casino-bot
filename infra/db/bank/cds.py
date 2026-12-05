"""サーバー全体 CDX トランチ（#287: Merton 構造型 × ガウス・コピュラ × HJB）。

個人別破産 CDS（他人向け・自分向け）は廃止し、サーバー全体の累積実現不良債権 L のトランチ [A, D] を
HJB 無差別価格で売買・途中売却できる市場へ刷新した。
クエリ定義は infra/db/sql/bank/cds.sql にある。
"""

from typing import cast

from domain import cdx as cdx_mod
from domain import teiai
from domain.errors import Outcome, fail
from domain.ports.contracts import (
    CdsHoldings,
    CdsQuote,
    CdxBuyResult,
    CdxEpochRow,
    CdxPositionRow,
    CdxStatus,
)
from infra.db.sql_loader import sql

from .grace import BankRepo as Base

_DAY = 86400.0


class BankRepo(Base):
    # ------------------------------------------------------------------ #
    # 旧・個人別 CDS（廃止済み互換スタブ）
    # ------------------------------------------------------------------ #
    def cds_quote(self, target_id: int, now: float) -> CdsQuote:
        """旧・個人別 CDS のオッズ取得（互換残置・新規購入不可）。"""
        gid = self._g()
        status = self._status_reader.status_for(gid, target_id, now)
        debt = self._account.debt_readonly(gid, target_id)
        ratio = self._margin_ratio_reader(gid, target_id)
        return {
            "odds": teiai.cds_odds(status, debt, ratio),
            "status": status,
            "debt": debt,
            "grace": self.grace_until_for(gid, target_id) is not None,
        }

    def cds_buy(self, buyer_id: int, target_id: int, stake: int, now: float) -> Outcome[float]:
        """旧・個人別 CDS は #287 により廃止（サーバー全体 CDX トランチへ移行）。"""
        return False, fail("cds_deprecated")

    def cds_list(self, user_id: int) -> CdsHoldings:
        return {"bought": [], "on_me": 0}

    def cds_total_claims(self) -> int:
        """サーバー全体 CDX トランチの未精算想定元本合計（パネル表示用）。"""
        with self._lock:
            gid = self._g()
            ep = self._one(sql("bank/cds", "get_active_cdx_epoch"), (gid,))
            if ep is None:
                return 0
            return int(self._scalar(sql("bank/cds", "sum_active_cdx_notional"), (gid, ep["id"])) or 0)

    def cds_cover_self_for(self, guild_id: int, user_id: int, shortfall: int, now: float) -> int:
        """旧・自分向け CDS は廃止。常に 0。"""
        return 0

    def cds_void_for(self, guild_id: int, target_id: int) -> None:
        """旧・個人別 CDS 無効化（念のため残存 active 行があれば void にする）。"""
        self._conn.execute(sql("bank/cds", "void_cds"), (guild_id, target_id))

    # ------------------------------------------------------------------ #
    # サーバー全体 CDX トランチ（#287）
    # ------------------------------------------------------------------ #
    def _row_to_cdx_epoch(self, row: dict[str, object]) -> CdxEpochRow:
        return cast(
            "CdxEpochRow",
            {
                "id": row["id"],
                "guild_id": row["guild_id"],
                "started_at": row["started_at"],
                "ends_at": row["ends_at"],
                "attach": row["attach_point"],
                "detach": row["detach_point"],
                "realized_loss": row["realized_loss"],
                "settled_rate": row["settled_rate"],
                "status": row["status"],
            },
        )

    def _ensure_cdx_epoch_for(self, guild_id: int, now: float) -> CdxEpochRow:
        row = self._one(sql("bank/cds", "get_active_cdx_epoch"), (guild_id,))
        if row is not None:
            return self._row_to_cdx_epoch(row)
        thermo = self._thermo_state_for(guild_id, now)
        attach, detach = cdx_mod.tranche_bounds(thermo.capacity)
        ends_at = now + cdx_mod.EPOCH_DAYS * _DAY
        cur = self._conn.execute(
            sql("bank/cds", "insert_cdx_epoch"),
            (guild_id, now, ends_at, attach, detach),
        )
        epoch_id = int(cur.lastrowid or 0)
        return {
            "id": epoch_id,
            "guild_id": guild_id,
            "started_at": now,
            "ends_at": ends_at,
            "attach": attach,
            "detach": detach,
            "realized_loss": 0,
            "settled_rate": 0.0,
            "status": "active",
        }

    def _cdx_expected_payoff_for(self, guild_id: int, epoch: CdxEpochRow, now: float) -> float:
        tau_days = max(0.0, (epoch["ends_at"] - now) / _DAY)
        raw = self._debtor_risk_reader(guild_id, now)
        debtors = [
            cdx_mod.DebtorRisk(
                user_id=d["user_id"],
                liquid_net=d["liquid_net"],
                debt=d["debt"],
                loss_given_default=d["loss_given_default"],
                sigma_per_day=d["sigma_per_day"],
            )
            for d in raw
        ]
        return cdx_mod.expected_tranche_payoff(
            debtors,
            float(epoch["realized_loss"]),
            float(epoch["attach"]),
            float(epoch["detach"]),
            tau_days,
        )

    def _settle_cdx_epoch_for(self, guild_id: int, epoch: CdxEpochRow, now: float) -> int:
        """エポックを精算し、トランチペイオフ T(L) を全アクティブポジションへ支払う。

        CDX 支払いはサーモスタット熱浴をバイパス（thermo=False）し、現金 → 信託 → 共済へ直結させる（#287）。
        """
        rate = cdx_mod.tranche_payoff_rate(
            float(epoch["realized_loss"]), float(epoch["attach"]), float(epoch["detach"])
        )
        positions = self._all(sql("bank/cds", "list_active_cdx_positions"), (epoch["id"],))
        total_paid = 0
        use_thermo = not cdx_mod.BYPASS_THERMOSTAT
        for pos in positions:
            claim = int(pos["notional"] * rate)
            pay = self.bank_pay_for(guild_id, claim, now, thermo=use_thermo) if claim > 0 else 0
            if pay > 0:
                self._account.ensure(guild_id, pos["buyer_id"])
                self._account.apply(
                    guild_id,
                    pos["buyer_id"],
                    pay,
                    f"CDX トランチ配当（エポック #{epoch['id']}・ペイオフ {rate:.0%}）",
                    income=pay,
                    kind="cdx_payout",
                )
                self._notices.note_for(
                    guild_id, pos["buyer_id"], "cdx_payout", epoch_id=epoch["id"], rate=rate, pay=pay
                )
            self._conn.execute(sql("bank/cds", "mark_cdx_position_settled"), (pay, pos["id"]))
            total_paid += pay
        self._conn.execute(sql("bank/cds", "mark_cdx_epoch_settled"), (rate, epoch["id"]))
        return total_paid

    def cds_settle_default_for(self, guild_id: int, target_id: int, debt_before: int, now: float) -> int:
        """強制破産・猶予内破産の帝愛債務免責額 compressed を CDX エポックへ累積し、上限到達なら即時精算する（#287）。"""
        if debt_before <= 0:
            return 0
        epoch = self._ensure_cdx_epoch_for(guild_id, now)
        self._conn.execute(sql("bank/cds", "add_cdx_realized_loss"), (debt_before, epoch["id"]))
        new_loss = epoch["realized_loss"] + debt_before
        updated: CdxEpochRow = {**epoch, "realized_loss": new_loss}
        if new_loss >= updated["detach"]:
            return self._settle_cdx_epoch_for(guild_id, updated, now)
        return 0

    def cdx_settle_due(self, now: float) -> int:
        """期限切れまたは上限到達したアクティブ CDX エポックを精算する（毎分ティック用）。"""
        with self._db.tx():
            gid = self._g()
            row = self._one(sql("bank/cds", "get_active_cdx_epoch"), (gid,))
            if row is None:
                return 0
            epoch = self._row_to_cdx_epoch(row)
            if now >= epoch["ends_at"] or epoch["realized_loss"] >= epoch["detach"]:
                return self._settle_cdx_epoch_for(gid, epoch, now)
            return 0

    def cdx_status(self, user_id: int, now: float) -> CdxStatus:
        """現在エポックの損失メーター・期待ペイオフ率・保有ポジション・途中売却時価を返す。"""
        with self._db.tx():
            gid = self._g()
            epoch = self._ensure_cdx_epoch_for(gid, now)
            if now >= epoch["ends_at"] or epoch["realized_loss"] >= epoch["detach"]:
                self._settle_cdx_epoch_for(gid, epoch, now)
                epoch = self._ensure_cdx_epoch_for(gid, now)
            exp_payoff = self._cdx_expected_payoff_for(gid, epoch, now)
            realized_rate = cdx_mod.tranche_payoff_rate(
                float(epoch["realized_loss"]), float(epoch["attach"]), float(epoch["detach"])
            )
            total_notional = int(self._scalar(sql("bank/cds", "sum_active_cdx_notional"), (gid, epoch["id"])) or 0)
            my_pos: list[CdxPositionRow] = self._all(
                sql("bank/cds", "list_user_cdx_positions"), (gid, epoch["id"], user_id)
            )
            my_notional = sum(p["notional"] for p in my_pos)
            rf = self.risk_free_per_day_for(gid, now)
            surplus = self.excess_reserve_for(gid, now)
            tau_days = max(0.0, (epoch["ends_at"] - now) / _DAY)
            sell_total = (
                cdx_mod.cdx_buyback_payout(float(my_notional), rf, surplus, tau_days, exp_payoff)
                if my_notional > 0
                else 0
            )
            return {
                "epoch": epoch,
                "expected_payoff": exp_payoff,
                "realized_rate": realized_rate,
                "total_notional": total_notional,
                "my_positions": my_pos,
                "my_sell_total": sell_total,
            }

    def cdx_buy(self, buyer_id: int, amount: int, now: float) -> Outcome[CdxBuyResult]:
        """サーバー全体 CDX トランチのプロテクションを HJB 無差別価格で購入する（#287）。"""
        if amount < cdx_mod.MIN_AMOUNT:
            return False, fail("cdx_min_amount", min_amount=cdx_mod.MIN_AMOUNT)
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, buyer_id)
            bal = self._account.raw_balance(gid, buyer_id)
            if bal < amount:
                return False, fail("insufficient_balance", balance=bal)
            epoch = self._ensure_cdx_epoch_for(gid, now)
            if now >= epoch["ends_at"] or epoch["realized_loss"] >= epoch["detach"]:
                self._settle_cdx_epoch_for(gid, epoch, now)
                epoch = self._ensure_cdx_epoch_for(gid, now)
            rf = self.risk_free_per_day_for(gid, now)
            surplus = self.excess_reserve_for(gid, now)
            tau_days = max(0.0, (epoch["ends_at"] - now) / _DAY)
            exp_payoff = self._cdx_expected_payoff_for(gid, epoch, now)
            notional = cdx_mod.solve_cdx_notional(rf, surplus, amount, tau_days, exp_payoff)
            self._account.apply(
                gid,
                buyer_id,
                -amount,
                f"CDX トランチ購入（エポック #{epoch['id']}・想定元本 {notional:,}）",
                kind="cdx_buy",
            )
            self.bank_income_for(gid, amount, now, thermo=False)
            cur = self._conn.execute(
                sql("bank/cds", "insert_cdx_position"),
                (gid, epoch["id"], buyer_id, amount, notional, now),
            )
            return True, {
                "position_id": int(cur.lastrowid or 0),
                "epoch_id": epoch["id"],
                "cost": amount,
                "notional": notional,
                "expected_payoff": exp_payoff,
                "ends_at": epoch["ends_at"],
            }

    def cdx_sell(self, buyer_id: int, now: float) -> Outcome[int]:
        """保有中の CDX トランチポジションを HJB 無差別買戻価格（時価）で全額途中売却する（#287）。"""
        with self._db.tx():
            gid = self._g()
            row = self._one(sql("bank/cds", "get_active_cdx_epoch"), (gid,))
            if row is None:
                return False, fail("cdx_no_position")
            epoch = self._row_to_cdx_epoch(row)
            positions = self._all(sql("bank/cds", "list_user_cdx_positions"), (gid, epoch["id"], buyer_id))
            if not positions:
                return False, fail("cdx_no_position")
            total_notional = sum(int(p["notional"]) for p in positions)
            rf = self.risk_free_per_day_for(gid, now)
            surplus = self.excess_reserve_for(gid, now)
            tau_days = max(0.0, (epoch["ends_at"] - now) / _DAY)
            exp_payoff = self._cdx_expected_payoff_for(gid, epoch, now)
            payout = cdx_mod.cdx_buyback_payout(float(total_notional), rf, surplus, tau_days, exp_payoff)
            paid = self.bank_pay_for(gid, payout, now, thermo=True) if payout > 0 else 0
            if paid > 0:
                self._account.ensure(gid, buyer_id)
                self._account.apply(
                    gid,
                    buyer_id,
                    paid,
                    f"CDX トランチ途中売却（エポック #{epoch['id']}）",
                    income=paid,
                    kind="cdx_sell",
                )
            for idx, pos in enumerate(positions):
                pos_paid = paid if idx == 0 else 0
                self._conn.execute(sql("bank/cds", "mark_cdx_position_sold"), (pos_paid, pos["id"]))
            return True, paid
