"""会社（設立・出資・会社債・生産・出荷・増築・倒産）の永続化リポジトリ（SRP・Constructor DI）。

数字と決まりは `domain/company.py`、表は `infra/db/schema/ddl/company.py` の `companies`・`company_stakes`・`company_bond_offers`・`company_bonds`。
設立費・建設費・維持費・変動費はすべて帝愛物産の買取プール（`teiai_house`）へ入る。出荷の代金は、まずこのプールから出て、足りない分は1日の買取枠（DAILY_GRANT）まで帝愛が新しく出す。
会社債（#273）は帝愛銀行・帝愛物産から完全隔離し、個人プレイヤー ↔ 会社資金で完結する。
"""

from collections.abc import Callable
from typing import Any, cast

from domain import company as company_mod
from domain import fund as fund_mod
from domain import teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.bridges import (
    AddAssetPart,
    AssetCollector,
    AssetSeizureStep,
    IHouseAccount,
    INoticeSink,
    IStatusReader,
    LiquidationStep,
    SeizureValueStep,
)
from domain.ports.contracts import (
    CompanyBankrupt,
    CompanyBondBuyResult,
    CompanyBondOfferView,
    CompanyBondView,
    CompanyFlash,
    CompanyIrDraft,
    CompanyListRow,
    CompanyShipResult,
    CompanyValuation,
    CompanyView,
    StakeHolding,
    StakeInvestResult,
)
from domain.ports.repos import ICompanyRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo


def _close_day(c: dict[str, Any]) -> None:
    """upkeep_day の日を締める: その日の売上・純益を「直近の決算」へ移し、日々の集計を 0 に戻す。"""
    sales = int(c.get("day_sales", 0))
    c["close_day"] = c["upkeep_day"]
    c["close_sales"] = sales
    c["close_profit"] = sales - int(c.get("day_costs", 0))
    c["day_sales"] = 0
    c["day_costs"] = 0


class CompanyRepo(ScopedRepo, ICompanyRepo):
    """会社の設立・資金の出し入れ・業績連動型の会社債・在庫の生産と出荷・維持費と倒産。"""

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        status_reader: IStatusReader,
        house: IHouseAccount,
        notices: INoticeSink,
        tz_hours: float,
        *,
        deposit_taker: Callable[[int, int, int, float], int] | None = None,
        fund_init: Callable[[int, int, int, float], None] | None = None,
        fund_has_external: Callable[[int, int], bool] | None = None,
        fund_close: Callable[[int, int], int] | None = None,
        fund_dissolve: Callable[[int, int], int] | None = None,
        guild_id: int = 0,
        strict: bool = False,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._tz_hours = (
            tz_hours  # 日付の切り替わり（維持費の精算日・その日の買取価格）を決める時差。IClock.offset_hours()
        )
        self._account = account
        self._deposit_taker = deposit_taker
        self._fund_init = fund_init
        self._fund_has_external = fund_has_external
        self._fund_close = fund_close
        self._fund_dissolve = fund_dissolve
        self._status_reader = status_reader
        self._house = house
        self._notice_sink = notices

    # ------------------------------------------------------------------ #
    # 読み書きの土台
    # ------------------------------------------------------------------ #
    def _load(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM companies WHERE guild_id=? AND user_id=?", (guild_id, user_id))

    def _save(self, c: dict[str, Any]) -> None:
        self._conn.execute(
            "UPDATE companies SET kind=?, level=?, funds=?, stock=?, stock_ts=?, upkeep_day=?, unpaid_days=?, "
            "sold_total=?, paused=?, capital_grant_notified=?, day_sales=?, day_costs=?, close_day=?, close_sales=?, "
            "close_profit=?, ir_day=? WHERE guild_id=? AND user_id=?",
            (
                c["kind"],
                c["level"],
                c["funds"],
                c["stock"],
                c["stock_ts"],
                c["upkeep_day"],
                c["unpaid_days"],
                c["sold_total"],
                int(c.get("paused", 0)),
                int(c.get("capital_grant_notified", 1)),
                c.get("day_sales", 0),
                c.get("day_costs", 0),
                c.get("close_day", ""),
                c.get("close_sales", 0),
                c.get("close_profit", 0),
                c.get("ir_day", ""),
                c["guild_id"],
                c["user_id"],
            ),
        )

    def _active_bonds(self, guild_id: int, owner_id: int) -> list[dict[str, Any]]:
        """未償還（active / overdue）の会社債を古い順で返す。"""
        return self._all(
            "SELECT * FROM company_bonds WHERE guild_id=? AND owner_id=? AND status IN ('active', 'overdue') ORDER BY id",
            (guild_id, owner_id),
        )

    def _bond_obligations(self, guild_id: int, owner_id: int) -> tuple[int, int, int, int]:
        """(未償還元本合計, 未返済残高合計, 保有者数, 延滞件数)。"""
        bonds = self._active_bonds(guild_id, owner_id)
        principal = sum(b["principal"] for b in bonds)
        remaining = sum(
            company_mod.bond_remaining(b["principal"], b["base_interest"], b["accrued_bonus"], b["repaid"])
            for b in bonds
        )
        holders = len({b["lender_id"] for b in bonds})
        overdue = sum(1 for b in bonds if b["status"] == "overdue")
        return principal, remaining, holders, overdue

    def _expire_offers_for(self, guild_id: int, now: float, owner_id: int | None = None) -> None:
        if owner_id is None:
            self._conn.execute(
                "UPDATE company_bond_offers SET status='closed' WHERE guild_id=? AND status='open' AND expires_at<=?",
                (guild_id, now),
            )
            return
        self._conn.execute(
            "UPDATE company_bond_offers SET status='closed' "
            "WHERE guild_id=? AND owner_id=? AND status='open' AND expires_at<=?",
            (guild_id, owner_id, now),
        )

    def _open_offer_view(self, guild_id: int, c: dict[str, Any], now: float) -> CompanyBondOfferView | None:
        self._expire_offers_for(guild_id, now, c["user_id"])
        row = self._one(
            "SELECT * FROM company_bond_offers WHERE guild_id=? AND owner_id=? AND status='open' ORDER BY id DESC LIMIT 1",
            (guild_id, c["user_id"]),
        )
        if row is None:
            return None
        return cast(
            "CompanyBondOfferView",
            {
                **row,
                "company_name": c["name"],
                "company_kind": c["kind"],
                "company_level": c["level"],
                "remaining": max(0, row["target"] - row["raised"]),
            },
        )

    def _pay_bond_lender(
        self, gid: int, bond: dict[str, Any], pay: int, company_name: str, *, default_mode: bool = False
    ) -> None:
        """社債返済額 pay を元本（投資 CF）と利息・ボーナス（営業 CF・P/L 収益）に分けて貸し手へ入金する。"""
        if pay <= 0:
            return
        lender_id = bond["lender_id"]
        self._account.ensure(gid, lender_id)
        if default_mode:
            self._account.apply(
                gid, lender_id, pay, f"会社債・倒産配当:{company_name}", kind="company_bond_default_dividend"
            )
            return
        p_part, i_part = company_mod.split_bond_payment(bond["principal"], bond["repaid"], pay)
        if p_part > 0:
            self._account.apply(gid, lender_id, p_part, f"会社債・元本償還:{company_name}", kind="company_bond_repay")
        if i_part > 0:
            self._account.apply(
                gid, lender_id, i_part, f"会社債・利息ボーナス:{company_name}", kind="company_bond_interest"
            )

    def _settle_due_bonds(self, c: dict[str, Any], now: float) -> bool:
        """満期到来・延滞中の会社債を会社資金から按分償還する。延滞が残れば True。"""
        gid, owner_id = c["guild_id"], c["user_id"]
        due_bonds = [b for b in self._active_bonds(gid, owner_id) if b["status"] == "overdue" or b["due_at"] <= now]
        if not due_bonds:
            return False
        owed = {
            b["id"]: company_mod.bond_remaining(b["principal"], b["base_interest"], b["accrued_bonus"], b["repaid"])
            for b in due_bonds
        }
        pays = company_mod.prorate_amounts(c["funds"], owed)
        has_overdue = False
        for b in due_bonds:
            pay = pays.get(b["id"], 0)
            if pay > 0:
                c["funds"] -= pay
                self._pay_bond_lender(gid, b, pay, c["name"])
            new_repaid = b["repaid"] + pay
            total_due = company_mod.bond_total_due(b["principal"], b["base_interest"], b["accrued_bonus"])
            if new_repaid >= total_due:
                self._conn.execute(
                    "UPDATE company_bonds SET repaid=?, status='repaid' WHERE id=?", (new_repaid, b["id"])
                )
                self._notice_sink.note_for(gid, b["lender_id"], "company_bond_repaid", name=c["name"], amount=total_due)
                continue
            has_overdue = True
            self._conn.execute("UPDATE company_bonds SET repaid=?, status='overdue' WHERE id=?", (new_repaid, b["id"]))
            if b["status"] == "active":
                left = total_due - new_repaid
                self._notice_sink.note_for(gid, b["lender_id"], "company_bond_overdue", name=c["name"], left=left)
                self._notice_sink.note_for(gid, owner_id, "company_bond_overdue_owner", name=c["name"], left=left)
        return has_overdue

    def _default_company_bonds(self, gid: int, owner_id: int, company_name: str, available_funds: int) -> int:
        """倒産・解散時に残余会社資金を未償還社債権者へ優先按分配当し、なお余った額を返す。"""
        self._conn.execute(
            "UPDATE company_bond_offers SET status='cancelled' WHERE guild_id=? AND owner_id=? AND status='open'",
            (gid, owner_id),
        )
        bonds = self._active_bonds(gid, owner_id)
        if not bonds:
            return available_funds
        owed = {
            b["id"]: company_mod.bond_remaining(b["principal"], b["base_interest"], b["accrued_bonus"], b["repaid"])
            for b in bonds
        }
        pays = company_mod.prorate_amounts(available_funds, owed)
        distributed = 0
        for b in bonds:
            pay = pays.get(b["id"], 0)
            distributed += pay
            self._pay_bond_lender(gid, b, pay, company_name, default_mode=True)
            self._conn.execute(
                "UPDATE company_bonds SET repaid=repaid+?, status='defaulted' WHERE id=?", (pay, b["id"])
            )
            self._notice_sink.note_for(
                gid, b["lender_id"], "company_bond_defaulted", name=company_name, payout=pay, lost=owed[b["id"]] - pay
            )
        return max(0, available_funds - distributed)

    def _guild_industry_stats(self, guild_id: int) -> tuple[dict[str, int], int]:
        """サーバー内の稼働中（非停止）会社の ({業種: 社数}, ユニーク業種数) を返す（#282）。"""
        rows = self._all(
            "SELECT kind, COUNT(*) AS cnt FROM companies WHERE guild_id=? AND paused=0 AND kind!=? GROUP BY kind",
            (guild_id, fund_mod.FUND_KIND),
        )
        counts = {str(r["kind"]): int(r["cnt"]) for r in rows}
        return counts, len(counts)

    def _settle(self, c: dict[str, Any], now: float) -> bool:
        """いまの時刻まで、生産・社債満期償還・維持費・変動費を進めて保存する。倒産したら会社を消して False。"""
        if c["kind"] == fund_mod.FUND_KIND:
            return True
        gid = c["guild_id"]
        paused = bool(c.get("paused", 0))
        if not paused:
            _, active_kinds = self._guild_industry_stats(gid)
            c["stock"] = company_mod.produce(
                c["kind"],
                c["level"],
                gid,
                c["stock"],
                c["stock_ts"],
                now,
                self._tz_hours,
                diversity=company_mod.diversity_mult(active_kinds),
            )
        c["stock_ts"] = max(c["stock_ts"], now)
        self._expire_offers_for(gid, now, c["user_id"])
        has_overdue = self._settle_due_bonds(c, now)
        today = company_mod.day_of(now, self._tz_hours)
        fee = company_mod.daily_upkeep(c["level"])
        while c["upkeep_day"] < today:
            _close_day(c)
            c["upkeep_day"] = company_mod.next_day(c["upkeep_day"])
            var_cost = 0 if paused else company_mod.daily_variable_cost(c["kind"], c["level"], gid, c["upkeep_day"])
            day_cost = fee + var_cost
            if c["funds"] >= day_cost:
                c["funds"] -= day_cost
                c["day_costs"] = c.get("day_costs", 0) + day_cost
                self._house.house_receive_for(gid, day_cost)
                c["unpaid_days"] = c["unpaid_days"] + 1 if has_overdue else 0
            else:
                c["unpaid_days"] += 1
            if c["unpaid_days"] >= company_mod.BANKRUPT_DAYS:
                left_funds = self._default_company_bonds(gid, c["user_id"], c["name"], c["funds"])
                if left_funds > 0:
                    self._house.house_receive_for(gid, left_funds)  # 社債弁済後に残った会社資金は、帝愛が引き取る
                self._conn.execute("DELETE FROM companies WHERE guild_id=? AND user_id=?", (gid, c["user_id"]))
                self._drop_stakes(gid, c["user_id"])  # 倒産すると、出資は戻らない
                self._notice_sink.note_for(gid, c["user_id"], "company_bankrupt", name=c["name"])
                return False
        self._save(c)
        return True

    def company_settle_for(self, guild_id: int, user_id: int, now: float) -> bool:
        """会社を now まで精算する（回収の前に使う）。倒産したら False。呼び出し側のトランザクション内で使う。"""
        return self._current(guild_id, user_id, now) is not None

    def _current(self, guild_id: int, user_id: int, now: float) -> dict[str, Any] | None:
        """精算済みの会社（無い・倒産したなら None）。トランザクションの中で呼ぶ。"""
        c = self._load(guild_id, user_id)
        if c is None or not self._settle(c, now):
            return None
        return c

    def _stakes(self, guild_id: int, owner_id: int) -> dict[int, int]:
        """{出資者: 出資額}。"""
        return {
            r["investor_id"]: r["amount"]
            for r in self._all(
                "SELECT investor_id, amount FROM company_stakes WHERE guild_id=? AND owner_id=?", (guild_id, owner_id)
            )
        }

    def _drop_stakes(self, guild_id: int, owner_id: int) -> None:
        self._conn.execute("DELETE FROM company_stakes WHERE guild_id=? AND owner_id=?", (guild_id, owner_id))

    def _games_played(self, guild_id: int, user_id: int) -> int:
        v = self._scalar("SELECT games_played FROM user_play_stats WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        return int(v) if v is not None else 0

    def _budget_for(self, guild_id: int, day: str) -> int:
        """帝愛物産の買取予算（買取プールの残高と、今日の買取枠の残り）。"""
        grant = self._house.house_grant_left_for(guild_id, day, company_mod.DAILY_GRANT)
        return self._house.house_balance_for(guild_id) + grant

    def _view(self, c: dict[str, Any], now: float) -> CompanyView:
        """画面に出す形（会社の行に、その日の状態と、計算で出る数字を足す）。"""
        gid = c["guild_id"]
        day = company_mod.day_of(now, self._tz_hours)
        if c["kind"] == fund_mod.FUND_KIND:
            return cast(
                "CompanyView",
                {
                    **c,
                    "paused": 0,
                    "invested": 0,
                    "daily_output": 0.0,
                    "storage_cap": 0.0,
                    "upkeep": 0,
                    "variable_cost": 0,
                    "upgrade_cost": None,
                    "condition": "fund",
                    "yield_mult": 1.0,
                    "price": 1.0,
                    "same_kind_active": 0,
                    "crowd_mult": 1.0,
                    "active_kinds": 0,
                    "diversity_mult": 1.0,
                    "stock_value": 0,
                    "budget": 0,
                    "stakes_total": 0,
                    "stake_cap": 0,
                    "investors": 0,
                    "bonds_principal": 0,
                    "bonds_owed": 0,
                    "bond_cap": 0,
                    "bond_holders": 0,
                    "bond_overdue": 0,
                    "open_bond_offer": None,
                    "withdrawable": 0,
                    "ir_done_today": c.get("ir_day", "") == day,
                },
            )
        state = company_mod.day_state(c["kind"], gid, day)
        kind_counts, active_kinds = self._guild_industry_stats(gid)
        same_kind_active = kind_counts.get(c["kind"], 0)
        c_mult = company_mod.crowd_mult(same_kind_active)
        d_mult = company_mod.diversity_mult(active_kinds)
        eff_price = round(state.price * c_mult, 4)
        stakes = self._stakes(gid, c["user_id"])
        stakes_total = sum(stakes.values())
        bonds_principal, bonds_owed, bond_holders, bond_overdue = self._bond_obligations(gid, c["user_id"])
        open_offer = self._open_offer_view(gid, c, now)
        paused = bool(c.get("paused", 0))
        view = cast(
            "CompanyView",
            {
                **c,
                "paused": int(paused),
                "invested": company_mod.invested(c["level"]),
                "daily_output": company_mod.daily_output(c["kind"], c["level"]),
                "storage_cap": company_mod.storage_cap(c["kind"], c["level"]),
                "upkeep": company_mod.daily_upkeep(c["level"]),
                "variable_cost": 0 if paused else company_mod.daily_variable_cost(c["kind"], c["level"], gid, day),
                "upgrade_cost": company_mod.upgrade_cost(c["level"]),
                "condition": state.condition.key,
                "yield_mult": state.yield_mult,
                "price": eff_price,
                "same_kind_active": same_kind_active,
                "crowd_mult": c_mult,
                "active_kinds": active_kinds,
                "diversity_mult": d_mult,
                "stock_value": int(c["stock"] * eff_price),
                "budget": self._budget_for(gid, day),
                "stakes_total": stakes_total,
                "stake_cap": company_mod.stake_cap(c["level"]),
                "investors": len(stakes),
                "bonds_principal": bonds_principal,
                "bonds_owed": bonds_owed,
                "bond_cap": company_mod.bond_cap(c["level"]),
                "bond_holders": bond_holders,
                "bond_overdue": bond_overdue,
                "open_bond_offer": open_offer,
                "withdrawable": max(0, c["funds"] - stakes_total - bonds_owed),
                "ir_done_today": c.get("ir_day", "") == day,
            },
        )
        return view

    # ------------------------------------------------------------------ #
    # 会社の操作
    # ------------------------------------------------------------------ #
    def company_get(self, user_id: int, now: float) -> CompanyView | None:
        """自分の会社（いまの時刻まで精算したもの）。無ければ None。"""
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return None
            if not c.get("capital_grant_notified", 1):
                c["capital_grant_notified"] = 1
                self._save(c)
                self._notice_sink.note_for(
                    gid, user_id, "company_capital_grant", name=c["name"], amount=company_mod.INITIAL_CAPITAL
                )
            return self._view(c, now)

    def company_found(self, user_id: int, name: str, kind: str, now: float) -> Outcome[CompanyView]:
        """会社を設立する（登記費・資本金・Lv1 建設費を払う。ファンド業種は登記費＋初期自己出資）。(成功か, Failure か会社)。"""
        ok, checked = company_mod.check_name(name)
        if not ok:
            assert isinstance(checked, Failure)
            return False, checked
        assert isinstance(checked, str)
        name = checked
        is_fund = kind == fund_mod.FUND_KIND
        if not is_fund and kind not in company_mod.KINDS:
            return False, fail("company_kind_unknown")
        if is_fund:
            cost = company_mod.FOUND_FEE + fund_mod.MIN_SEED
            pool_fee = company_mod.FOUND_FEE
            capital = 0
        else:
            cost = company_mod.found_total_cost()
            pool_fee = company_mod.FOUND_FEE + company_mod.BUILD_COSTS[0]
            capital = company_mod.INITIAL_CAPITAL
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if self._current(gid, user_id, now) is not None:
                return False, fail("company_exists")
            if self._status_reader.status_for(gid, user_id, now) != teiai.KATAGI:
                return False, fail("company_katagi_only")
            bal = self._account.raw_balance(gid, user_id)
            if bal < cost:
                return False, fail("company_found_short", cost=cost, balance=bal)
            reason = (
                f"会社設立:{name}（登記費・ファンド初期出資）"
                if is_fund
                else f"会社設立:{name}（登記費・資本金・建設費）"
            )
            self._account.apply(gid, user_id, -cost, reason, kind="company_found")
            self._house.house_receive_for(gid, pool_fee)
            self._conn.execute(
                "INSERT INTO companies (guild_id, user_id, name, kind, funds, stock_ts, upkeep_day, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (gid, user_id, name, kind, capital, now, company_mod.day_of(now, self._tz_hours), now),
            )
            if is_fund and self._fund_init is not None:
                self._fund_init(gid, user_id, fund_mod.MIN_SEED, now)
            c = self._load(gid, user_id)
            assert c is not None
            return True, self._view(c, now)

    def company_invest(self, user_id: int, amount: int, now: float) -> Outcome[int]:
        """個人の残高から、会社資金へ出資する。(成功か, Failure か会社資金)。"""
        if amount <= 0:
            return False, fail("company_amount_invalid")
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            if self._status_reader.status_for(gid, user_id, now) != teiai.KATAGI:
                return False, fail("company_katagi_only")  # 借金のある人が、会社資金へ逃がすのを防ぐ
            bal = self._account.raw_balance(gid, user_id)
            if bal < amount:
                return False, fail("insufficient_balance", balance=bal)
            self._account.apply(gid, user_id, -amount, f"会社へ出資:{c['name']}", kind="company_invest")
            c["funds"] += amount
            self._settle_due_bonds(c, now)
            self._save(c)
            return True, c["funds"]

    def company_withdraw(self, user_id: int, amount: int | None = None, now: float | None = None) -> Outcome[int]:
        """会社資金を、個人の残高へ引き出す（amount が None なら全額）。(成功か, Failure か引き出した額)。"""
        now = self._now() if now is None else now
        if amount is not None and amount <= 0:
            return False, fail("company_amount_invalid")
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            # 出資者のお金と未償還の会社債引当分は、社長が個人の残高へ引き出せない（抜き逃げ防止）
            _, bonds_owed, _, _ = self._bond_obligations(gid, user_id)
            locked = sum(self._stakes(gid, user_id).values()) + bonds_owed
            free = c["funds"] - locked
            if c["funds"] <= 0:
                return False, fail("company_no_funds")
            if free <= 0:
                return False, fail("company_funds_locked", locked=locked)
            take = free if amount is None else amount
            if take > free:
                if locked == 0:
                    return False, fail("company_funds_short", need=take, funds=c["funds"])
                return False, fail("company_withdraw_over", need=take, free=free, locked=locked)
            c["funds"] -= take
            self._save(c)
            self._account.apply(gid, user_id, take, f"会社から引き出し:{c['name']}", kind="company_withdraw")
            return True, take

    def _accrue_bond_bonuses(self, gid: int, owner_id: int, paid: int) -> None:
        """出荷売上 paid に応じて、満期前の会社債に業績連動ボーナスを積み上げる。"""
        active = [b for b in self._active_bonds(gid, owner_id) if b["status"] == "active"]
        total_p = sum(b["principal"] for b in active)
        if total_p <= 0:
            return
        for b in active:
            delta = company_mod.bond_bonus_delta(paid, b["bonus_rate"], b["principal"], total_p)
            if delta <= 0:
                continue
            capped = min(company_mod.bond_bonus_cap(b["principal"]), b["accrued_bonus"] + delta)
            if capped != b["accrued_bonus"]:
                self._conn.execute("UPDATE company_bonds SET accrued_bonus=? WHERE id=?", (capped, b["id"]))

    def company_ship(self, user_id: int, now: float) -> Outcome[CompanyShipResult]:
        """倉庫の在庫を、今日の相場で帝愛に売る。(成功か, Failure か {paid, pinhane, price, left})。"""
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            day = company_mod.day_of(now, self._tz_hours)
            base_price = company_mod.day_state(c["kind"], gid, day).price
            kind_counts, _ = self._guild_industry_stats(gid)
            price = round(base_price * company_mod.crowd_mult(kind_counts.get(c["kind"], 0)), 4)
            paid, pinhane, left = company_mod.sale(c["stock"], price, self._budget_for(gid, day))
            if paid <= 0:
                return False, fail("company_no_budget" if int(c["stock"] * price) > 0 else "company_nothing_to_ship")
            from_house = self._house.house_pay_for(gid, paid)
            self._house.house_grant_use_for(gid, day, paid - from_house)  # 口座で足りない分は、今日の買取枠から
            c["funds"] += paid
            c["stock"] = left
            c["sold_total"] += paid
            c["day_sales"] = c.get("day_sales", 0) + paid
            # 配当（既存 #71 出資）: 買取代金のうち配当率の分を、出資額の比で出資者の残高へ
            shares = company_mod.dividend_split(paid, c.get("dividend_rate") or 0.0, self._stakes(gid, user_id))
            for investor_id, money in shares.items():
                c["funds"] -= money
                self._account.ensure(gid, investor_id)
                self._account.apply(gid, investor_id, money, f"配当:{c['name']}", kind="company_dividend")
                self._conn.execute(
                    "UPDATE company_stakes SET dividends=dividends+? WHERE guild_id=? AND owner_id=? AND investor_id=?",
                    (money, gid, user_id, investor_id),
                )
            self._accrue_bond_bonuses(gid, user_id, paid)
            self._settle_due_bonds(c, now)
            self._save(c)
            return True, {
                "paid": paid,
                "pinhane": pinhane,
                "price": price,
                "left": int(left * price),
                "dividends": sum(shares.values()),
            }

    def company_upgrade(self, user_id: int, now: float) -> Outcome[int]:
        """会社資金で、事業所を1レベル増築する。(成功か, Failure か新しいレベル)。"""
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            cost = company_mod.upgrade_cost(c["level"])
            if cost is None:
                return False, fail("company_max_level", max=company_mod.MAX_LEVEL)
            if c["funds"] < cost:
                return False, fail("company_funds_short", need=cost, funds=c["funds"])
            c["funds"] -= cost
            c["level"] += 1
            self._house.house_receive_for(gid, cost)
            self._save(c)
            return True, c["level"]

    def company_change_kind(self, user_id: int, kind: str, now: float) -> Outcome[str]:
        """事業の種類を変える。既存事業所は解体清算（建設費累計の50%を会社資金へ戻す）して新業種へ転換する。"""
        to_fund = kind == fund_mod.FUND_KIND
        if not to_fund and kind not in company_mod.KINDS:
            return False, fail("company_kind_unknown")
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            if c["kind"] == kind:
                return False, fail("company_same_kind")
            from_fund = c["kind"] == fund_mod.FUND_KIND
            # 未償還社債・募集中の枠がある間の事業変更は、ファンド絡みかどうかに関わらず禁じる。
            # 通常業種どうしの転業でも level=1 に戻って建設費を引くため、社債償還の引当資金を流用できてしまう
            if self._active_bonds(gid, user_id) or self._open_offer_view(gid, c, now):
                return False, fail("company_change_has_bonds")
            if from_fund and self._fund_has_external is not None and self._fund_has_external(gid, user_id):
                return False, fail("fund_change_has_investors")
            if from_fund:
                refund = self._fund_close(gid, user_id) if self._fund_close is not None else 0
            else:
                target_refund = int(company_mod.invested(c["level"]) * fund_mod.CHANGE_REFUND_RATE)
                refund = min(target_refund, self._house.house_balance_for(gid))
            avail = c["funds"] + refund
            if to_fund:
                if avail < fund_mod.MIN_SEED:
                    return False, fail("company_funds_short", need=fund_mod.MIN_SEED, funds=avail)
                if not from_fund and refund > 0:
                    self._house.house_pay_for(gid, refund)
                c["funds"], c["kind"], c["level"], c["stock"] = 0, fund_mod.FUND_KIND, 1, 0.0
                c["paused"], c["unpaid_days"], c["stock_ts"] = 0, 0, now
                self._save(c)
                if self._fund_init is not None:
                    self._fund_init(gid, user_id, avail, now)
                return True, ""
            cost = company_mod.BUILD_COSTS[0]
            if avail < cost:
                return False, fail("company_funds_short", need=cost, funds=avail)
            if not from_fund and refund > 0:
                self._house.house_pay_for(gid, refund)
            c["funds"] = avail - cost
            c["kind"], c["level"], c["stock"], c["stock_ts"] = kind, 1, 0.0, now
            c["paused"], c["unpaid_days"] = 0, 0
            self._house.house_receive_for(gid, cost)
            self._save(c)
            return True, ""

    def company_set_paused(self, user_id: int, paused: bool, now: float) -> Outcome[bool]:
        """生産の一時停止・再開を切り替える（停止中は生産・変動費ゼロ、維持費のみ）。"""
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            c["paused"] = 1 if paused else 0
            c["stock_ts"] = max(c["stock_ts"], now)
            self._save(c)
            return True, paused

    # ------------------------------------------------------------------ #
    # ほかの人の会社への出資（#71: 新規受付は停止、既存の出資のみ維持）
    # ------------------------------------------------------------------ #
    def stake_invest(self, investor_id: int, owner_id: int, amount: int, now: float) -> Outcome[StakeInvestResult]:
        """#71 新規出資は #273（会社債）への移行に伴い終了。"""
        return False, fail("company_stake_deprecated")

    def stake_holdings(self, investor_id: int, now: float) -> list[StakeHolding]:
        """自分の出資先。[{owner_id, name, kind, amount, dividends, share, dividend_rate}]（share は持分の割合）。"""
        with self._db.tx():
            gid = self._g()
            rows = self._all(
                "SELECT owner_id, amount, dividends FROM company_stakes WHERE guild_id=? AND investor_id=?",
                (gid, investor_id),
            )
            out = []
            for r in rows:
                c = self._current(gid, r["owner_id"], now)
                if c is None:
                    continue  # 倒産していたら、精算で出資ごと消えている
                total = sum(self._stakes(gid, r["owner_id"]).values())
                out.append(
                    {
                        "owner_id": r["owner_id"],
                        "name": c["name"],
                        "kind": c["kind"],
                        "amount": r["amount"],
                        "dividends": r["dividends"],
                        "share": r["amount"] / total if total else 0.0,
                        "dividend_rate": c.get("dividend_rate") or 0.0,
                    }
                )
            return out

    def company_set_dividend(self, user_id: int, rate: float, now: float) -> Outcome[float]:
        """自分の会社の配当率を決める（0〜DIVIDEND_MAX）。(成功か, Failure か率)。"""
        if not 0.0 <= rate <= company_mod.DIVIDEND_MAX:
            return False, fail("dividend_rate_range", max=company_mod.DIVIDEND_MAX)
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            self._conn.execute(
                "UPDATE companies SET dividend_rate=? WHERE guild_id=? AND user_id=?", (rate, gid, user_id)
            )
            return True, rate

    # ------------------------------------------------------------------ #
    # 業績連動型の会社債（#273）
    # ------------------------------------------------------------------ #
    def company_bond_offer(
        self, owner_id: int, target: int, term_days: int, base_rate: float, bonus_rate: float, now: float
    ) -> Outcome[CompanyBondOfferView]:
        """社長が会社債の募集枠を開く。"""
        if target < company_mod.BOND_MIN_AMOUNT:
            return False, fail("company_bond_min", min=company_mod.BOND_MIN_AMOUNT)
        if not (company_mod.BOND_MIN_TERM_DAYS <= term_days <= company_mod.BOND_MAX_TERM_DAYS):
            return False, fail(
                "company_bond_term_range", min=company_mod.BOND_MIN_TERM_DAYS, max=company_mod.BOND_MAX_TERM_DAYS
            )
        if not (0.0 <= base_rate <= company_mod.BOND_BASE_RATE_MAX):
            return False, fail("company_bond_base_rate_range", max=company_mod.BOND_BASE_RATE_MAX)
        if not (0.0 <= bonus_rate <= company_mod.BOND_BONUS_RATE_MAX):
            return False, fail("company_bond_bonus_rate_range", max=company_mod.BOND_BONUS_RATE_MAX)
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, owner_id, now)
            if c is None:
                return False, fail("company_none")
            if c["kind"] == fund_mod.FUND_KIND:
                # ファンドは _settle()・_company_dissolve_for() が別経路のため、社債の満期償還も倒産弁済も走らない。募集自体を禁じる
                return False, fail("company_bond_fund")
            if self._status_reader.status_for(gid, owner_id, now) != teiai.KATAGI:
                return False, fail("company_katagi_only")
            self._expire_offers_for(gid, now, owner_id)
            open_cnt = int(
                self._scalar(
                    "SELECT COUNT(*) FROM company_bond_offers WHERE guild_id=? AND owner_id=? AND status='open'",
                    (gid, owner_id),
                )
                or 0
            )
            if open_cnt >= company_mod.BOND_MAX_OPEN_OFFERS:
                return False, fail("company_bond_offer_exists")
            principal, _, _, overdue = self._bond_obligations(gid, owner_id)
            if overdue > 0:
                return False, fail("company_bond_has_overdue")
            cap = company_mod.bond_cap(c["level"])
            room = cap - principal
            if target > room:
                return False, fail("company_bond_cap", room=max(0, room), cap=cap)
            expires_at = now + company_mod.BOND_OFFER_HOURS * 3600
            cur = self._conn.execute(
                "INSERT INTO company_bond_offers "
                "(guild_id, owner_id, target, term_days, base_rate, bonus_rate, created, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (gid, owner_id, target, term_days, base_rate, bonus_rate, now, expires_at),
            )
            offer_id = int(cur.lastrowid or 0)
            row = self._one("SELECT * FROM company_bond_offers WHERE id=?", (offer_id,))
            assert row is not None
            return True, cast(
                "CompanyBondOfferView",
                {
                    **row,
                    "company_name": c["name"],
                    "company_kind": c["kind"],
                    "company_level": c["level"],
                    "remaining": target,
                },
            )

    def company_bond_close_offer(self, owner_id: int, now: float) -> Outcome[int]:
        """募集中の会社債枠を締め切る。"""
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, owner_id, now)
            if c is None:
                return False, fail("company_none")
            self._expire_offers_for(gid, now, owner_id)
            # 募集枠は company_bond_offer() が tx 内で BOND_MAX_OPEN_OFFERS（=1）件までしか開けないため、
            # open な枠は高々1件。ORDER BY id DESC LIMIT 1 で最新1件を取る実装と矛盾しない
            row = self._one(
                "SELECT id FROM company_bond_offers WHERE guild_id=? AND owner_id=? AND status='open' ORDER BY id DESC LIMIT 1",
                (gid, owner_id),
            )
            if row is None:
                return False, fail("company_bond_no_open_offer")
            self._conn.execute("UPDATE company_bond_offers SET status='closed' WHERE id=?", (row["id"],))
            return True, int(row["id"])

    def company_bond_buy(self, lender_id: int, owner_id: int, amount: int, now: float) -> Outcome[CompanyBondBuyResult]:
        """個人プレイヤーが募集中の会社債を引き受ける（会社資金からは購入不可）。"""
        if lender_id == owner_id:
            return False, fail("company_bond_self")
        if amount < company_mod.BOND_MIN_AMOUNT:
            return False, fail("company_bond_min", min=company_mod.BOND_MIN_AMOUNT)
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, lender_id)
            if self._status_reader.status_for(gid, lender_id, now) != teiai.KATAGI:
                return False, fail("company_katagi_only")
            if self._games_played(gid, lender_id) < company_mod.BOND_LENDER_MIN_GAMES:
                return False, fail("company_bond_min_games", min_games=company_mod.BOND_LENDER_MIN_GAMES)
            c = self._current(gid, owner_id, now)
            if c is None:
                return False, fail("stake_no_company")
            self._expire_offers_for(gid, now, owner_id)
            # open な募集枠は高々1件（BOND_MAX_OPEN_OFFERS=1・company_bond_offer() が tx 内で強制）なので、
            # 最新1件を引き当て先にしてよい
            offer = self._one(
                "SELECT * FROM company_bond_offers WHERE guild_id=? AND owner_id=? AND status='open' ORDER BY id DESC LIMIT 1",
                (gid, owner_id),
            )
            if offer is None:
                return False, fail("company_bond_no_open_offer")
            room = min(
                offer["target"] - offer["raised"],
                company_mod.bond_cap(c["level"]) - self._bond_obligations(gid, owner_id)[0],
            )
            if amount > room:
                return False, fail("company_bond_offer_room", room=max(0, room))
            bal = self._account.raw_balance(gid, lender_id)
            if bal < amount:
                return False, fail("insufficient_balance", balance=bal)
            base_interest = company_mod.bond_base_interest(amount, offer["base_rate"])
            due_at = now + offer["term_days"] * company_mod.DAY_SECONDS
            self._account.apply(gid, lender_id, -amount, f"会社債引受:{c['name']}", kind="company_bond_buy")
            c["funds"] += amount
            self._save(c)
            new_raised = offer["raised"] + amount
            new_status = "filled" if new_raised >= offer["target"] else "open"
            self._conn.execute(
                "UPDATE company_bond_offers SET raised=?, status=? WHERE id=?", (new_raised, new_status, offer["id"])
            )
            cur = self._conn.execute(
                "INSERT INTO company_bonds "
                "(guild_id, owner_id, lender_id, offer_id, principal, base_interest, bonus_rate, term_days, issued_at, due_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    gid,
                    owner_id,
                    lender_id,
                    offer["id"],
                    amount,
                    base_interest,
                    offer["bonus_rate"],
                    offer["term_days"],
                    now,
                    due_at,
                ),
            )
            self._notice_sink.note_for(gid, owner_id, "company_bond_bought", name=c["name"], amount=amount)
            return True, {
                "bond_id": int(cur.lastrowid or 0),
                "company_name": c["name"],
                "principal": amount,
                "base_interest": base_interest,
                "bonus_rate": offer["bonus_rate"],
                "term_days": offer["term_days"],
                "due_at": due_at,
            }

    def company_bond_offers_open(self, now: float) -> list[CompanyBondOfferView]:
        """サーバー内で募集中の会社債枠一覧。"""
        with self._db.tx():
            gid = self._g()
            self._expire_offers_for(gid, now)
            rows = self._all(
                "SELECT o.*, c.name AS company_name, c.kind AS company_kind, c.level AS company_level "
                "FROM company_bond_offers o "
                "JOIN companies c ON c.guild_id=o.guild_id AND c.user_id=o.owner_id "
                "WHERE o.guild_id=? AND o.status='open' ORDER BY o.id DESC",
                (gid,),
            )
            out: list[CompanyBondOfferView] = []
            for r in rows:
                c = self._current(gid, r["owner_id"], now)
                if c is None:
                    continue
                rem = max(0, r["target"] - r["raised"])
                if rem <= 0:
                    continue
                out.append(cast("CompanyBondOfferView", {**r, "remaining": rem}))
            return out

    def company_list(self, now: float) -> list[CompanyListRow]:
        """サーバー内の会社一覧（Lv 降順 → 出資の合計の降順 → 社長 ID 順）。表示の前に各社を精算する（倒産した会社は出ない）。会社資金・在庫は返さない。"""
        with self._db.tx():
            gid = self._g()
            self._expire_offers_for(gid, now)
            stakes = {
                r["owner_id"]: int(r["total"])
                for r in self._all(
                    "SELECT owner_id, SUM(amount) AS total FROM company_stakes WHERE guild_id=? GROUP BY owner_id",
                    (gid,),
                )
            }
            offers = {
                r["owner_id"]: max(0, int(r["target"]) - int(r["raised"]))
                for r in self._all(
                    "SELECT owner_id, target, raised FROM company_bond_offers WHERE guild_id=? AND status='open'",
                    (gid,),
                )
            }
            out: list[CompanyListRow] = []
            for row in self._all("SELECT * FROM companies WHERE guild_id=?", (gid,)):
                c = dict(row)
                if not self._settle(c, now):
                    continue  # 倒産していたら、精算で消えている
                out.append(
                    {
                        "owner_id": c["user_id"],
                        "name": c["name"],
                        "kind": c["kind"],
                        "level": c["level"],
                        "dividend_rate": c.get("dividend_rate") or 0.0,
                        "stakes_total": stakes.get(c["user_id"], 0),
                        "bond_remaining": offers.get(c["user_id"], 0),
                    }
                )
            out.sort(key=lambda r: (-r["level"], -r["stakes_total"], r["owner_id"]))
            return out

    def _to_bond_views(self, gid: int, rows: list[dict[str, Any]], now: float) -> list[CompanyBondView]:
        if not rows:
            return []
        settled_owners: set[int] = set()
        for r in rows:
            owner_id = r["owner_id"]
            if owner_id not in settled_owners:
                self._current(gid, owner_id, now)
                settled_owners.add(owner_id)
        ids = [r["id"] for r in rows]
        placeholders = ",".join("?" for _ in ids)
        fresh_rows = self._all(
            "SELECT b.*, c.name AS company_name, c.kind AS company_kind "
            "FROM company_bonds b JOIN companies c ON c.guild_id=b.guild_id AND c.user_id=b.owner_id "
            f"WHERE b.id IN ({placeholders}) AND b.status IN ('active', 'overdue')",
            tuple(ids),
        )
        by_id = {r["id"]: r for r in fresh_rows}
        out: list[CompanyBondView] = []
        for bid in ids:
            fresh = by_id.get(bid)
            if fresh is None:
                continue
            rem = company_mod.bond_remaining(
                fresh["principal"], fresh["base_interest"], fresh["accrued_bonus"], fresh["repaid"]
            )
            out.append(cast("CompanyBondView", {**fresh, "remaining": rem}))
        return out

    def company_bond_holdings(self, lender_id: int, now: float) -> list[CompanyBondView]:
        """自分が保有している未償還の会社債一覧。"""
        with self._db.tx():
            gid = self._g()
            rows = self._all(
                "SELECT id, owner_id FROM company_bonds WHERE guild_id=? AND lender_id=? AND status IN ('active', 'overdue') ORDER BY due_at",
                (gid, lender_id),
            )
            return self._to_bond_views(gid, rows, now)

    def company_bonds_issued(self, owner_id: int, now: float) -> list[CompanyBondView]:
        """自分の会社が発行している未償還の会社債一覧。"""
        with self._db.tx():
            gid = self._g()
            rows = self._all(
                "SELECT id, owner_id FROM company_bonds WHERE guild_id=? AND owner_id=? AND status IN ('active', 'overdue') ORDER BY due_at",
                (gid, owner_id),
            )
            return self._to_bond_views(gid, rows, now)

    def company_settle_all(self, now: float) -> list[CompanyBankrupt]:
        """このサーバーの会社を、すべて精算する。倒産した会社 [{user_id, name}] を返す（告知用）。"""
        bankrupt = []
        with self._db.tx():
            gid = self._g()
            rows = self._all("SELECT * FROM companies WHERE guild_id=?", (gid,))
            for row in rows:
                c = dict(row)
                if not self._settle(c, now):
                    bankrupt.append({"user_id": c["user_id"], "name": c["name"]})
        return bankrupt

    # ------------------------------------------------------------------ #
    # 会社側からの発信（お知らせ IR・決算速報）
    # ------------------------------------------------------------------ #
    def _ir_check(self, c: dict[str, Any], now: float) -> Failure | None:
        if c.get("ir_day", "") == company_mod.day_of(now, self._tz_hours):
            return fail("company_ir_once_a_day")
        if c["funds"] < company_mod.IR_FEE:
            return fail("company_funds_short", need=company_mod.IR_FEE, funds=c["funds"])
        return None

    def company_ir_prepare(self, user_id: int, body: str, now: float) -> Outcome[CompanyIrDraft]:
        """お知らせ（IR）を出せるか確かめ、下書きを返す（会社資金は動かさない）。"""
        ok, checked = company_mod.check_ir_body(body)
        if not ok:
            assert isinstance(checked, Failure)
            return False, checked
        assert isinstance(checked, str)
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            failure = self._ir_check(c, now)
            if failure is not None:
                return False, failure
            return True, {
                "user_id": user_id,
                "name": c["name"],
                "kind": c["kind"],
                "level": c["level"],
                "body": checked,
            }

    def company_ir_commit(self, user_id: int, now: float) -> Outcome[int]:
        """広報費を会社資金から帝愛物産の買取プールへ払い（維持費と同じ扱い）、今日出した印を付ける。"""
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            failure = self._ir_check(c, now)
            if failure is not None:
                return False, failure
            fee = company_mod.IR_FEE
            c["funds"] -= fee
            c["day_costs"] = c.get("day_costs", 0) + fee
            c["ir_day"] = company_mod.day_of(now, self._tz_hours)
            if fee > 0:
                self._house.house_receive_for(gid, fee)
            self._save(c)
            return True, c["funds"]

    def company_set_flash(self, user_id: int, on: bool, now: float) -> Outcome[bool]:
        """決算速報のオン・オフ。オンにした時点で締め済みの決算は投稿済み扱いにし、次の締めから出す。"""
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, user_id, now)
            if c is None:
                return False, fail("company_none")
            self._conn.execute(
                "UPDATE companies SET flash_on=?, flash_posted_day=CASE WHEN ? THEN close_day ELSE flash_posted_day END "
                "WHERE guild_id=? AND user_id=?",
                (int(on), int(on), gid, user_id),
            )
            return True, on

    def company_flash_take(self, now: float) -> list[CompanyFlash]:
        """速報オンの会社の、まだ投稿していない決算を返し、同じトランザクションで投稿済みの印を付ける。

        印を先に付けるので、投稿に失敗した決算は出し直さない（二重投稿を防ぐほうを優先する）。
        """
        out: list[CompanyFlash] = []
        with self._db.tx():
            gid = self._g()
            rows = self._all(
                "SELECT user_id, name, kind, level, close_day, close_sales, close_profit, dividend_rate "
                "FROM companies WHERE guild_id=? AND flash_on=1 AND close_day != '' AND close_day > flash_posted_day "
                "ORDER BY user_id",
                (gid,),
            )
            for r in rows:
                self._conn.execute(
                    "UPDATE companies SET flash_posted_day=? WHERE guild_id=? AND user_id=?",
                    (r["close_day"], gid, r["user_id"]),
                )
                out.append(
                    {
                        "user_id": r["user_id"],
                        "name": r["name"],
                        "kind": r["kind"],
                        "level": r["level"],
                        "day": r["close_day"],
                        "sales": r["close_sales"],
                        "profit": r["close_profit"],
                        "dividend_rate": r["dividend_rate"] or 0.0,
                    }
                )
        return out

    def company_collect_living_costs(
        self,
        day: str,
        amounts: dict[int, int],
        *,
        cash_floor: int = 0,
        now: float | None = None,
    ) -> dict[int, int]:
        """生活費を現金（安全床 cash_floor を残す）→ 帝愛信託の順で回収し、実際に引けた額だけ帝愛物産のプールへ入れる（#369）。"""
        collected: dict[int, int] = {}
        ts = self._now() if now is None else now
        floor = max(0, cash_floor)
        with self._db.tx():
            gid = self._g()
            last_day = self._scalar("SELECT day FROM living_cost_runs WHERE guild_id=?", (gid,))
            if last_day is not None and last_day >= day:
                return collected
            for user_id, amount in amounts.items():
                if amount <= 0:
                    continue
                balance = self._account.raw_balance(gid, user_id)
                paid_cash = min(amount, max(0, balance - floor))
                if paid_cash > 0:
                    self._account.apply(gid, user_id, -paid_cash, "資産比例の生活費", kind="living_cost")
                rem = amount - paid_cash
                paid_dep = 0
                if rem > 0 and self._deposit_taker is not None:
                    paid_dep = self._deposit_taker(gid, user_id, rem, ts)
                    if paid_dep > 0:
                        self._account.ledger(
                            gid,
                            user_id,
                            0,
                            self._account.raw_balance(gid, user_id),
                            f"資産比例の生活費（信託から {paid_dep:,}ペリカ）",
                            kind="living_cost",
                        )
                paid = paid_cash + paid_dep
                if paid <= 0:
                    continue
                self._house.house_receive_for(gid, paid)
                self._notice_sink.note_for(gid, user_id, "living_cost", amount=paid)
                collected[user_id] = paid
            self._conn.execute(
                "INSERT INTO living_cost_runs (guild_id, day) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET day=excluded.day",
                (gid, day),
            )
        return collected

    # ------------------------------------------------------------------ #
    # 純資産・差し押さえ（ValuationSource / AssetCollector / 強制執行・破産）
    # ------------------------------------------------------------------ #
    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        """純資産に数える額: 会社資金と事業所（建設費の累計）から未償還会社債の残高を控除し、社長と出資者で分ける。"""
        for r in self._all("SELECT user_id, kind, funds, level FROM companies WHERE guild_id=?", (guild_id,)):
            if r["kind"] == fund_mod.FUND_KIND:
                continue
            _, bond_owed, _, _ = self._bond_obligations(guild_id, r["user_id"])
            net_company = max(0, r["funds"] + company_mod.invested(r["level"]) - bond_owed)
            owner_value, investors = company_mod.stake_values(net_company, self._stakes(guild_id, r["user_id"]))
            totals[r["user_id"]] = totals.get(r["user_id"], 0) + owner_value
            for uid, v in investors.items():
                totals[uid] = totals.get(uid, 0) + v

    def collect_bond_assets(self, guild_id: int, add: AddAssetPart) -> None:
        """保有中の会社債を B/S の短期（3日以下）・長期（3日超または延滞）へ振り分ける。"""
        for r in self._all(
            "SELECT lender_id, principal, base_interest, accrued_bonus, repaid, term_days, status "
            "FROM company_bonds WHERE guild_id=? AND status IN ('active', 'overdue')",
            (guild_id,),
        ):
            rem = company_mod.bond_remaining(r["principal"], r["base_interest"], r["accrued_bonus"], r["repaid"])
            if rem <= 0:
                continue
            key = (
                "company_bonds_short"
                if company_mod.is_short_term_company_bond(r["term_days"], r["status"])
                else "company_bonds_long"
            )
            add(r["lender_id"], key, rem)

    def company_valuation(self, user_id: int) -> CompanyValuation:
        """純資産に数える会社まわりの額の内訳（読むだけ。collect_values と同じ計算）。"""
        gid = self._g()
        out: CompanyValuation = {
            "funds": 0,
            "invested": 0,
            "stakes_total": 0,
            "owner_value": 0,
            "held": 0,
            "held_value": 0,
        }
        c = self._one("SELECT kind, funds, level FROM companies WHERE guild_id=? AND user_id=?", (gid, user_id))
        if c is not None and c["kind"] != fund_mod.FUND_KIND:
            stakes = self._stakes(gid, user_id)
            invested = company_mod.invested(c["level"])
            _, bond_owed, _, _ = self._bond_obligations(gid, user_id)
            net_company = max(0, c["funds"] + invested - bond_owed)
            owner_value, _ = company_mod.stake_values(net_company, stakes)
            out.update(funds=c["funds"], invested=invested, stakes_total=sum(stakes.values()), owner_value=owner_value)
        for r in self._all(
            "SELECT s.owner_id, s.amount, c.funds, c.level FROM company_stakes s "
            "JOIN companies c ON c.guild_id=s.guild_id AND c.user_id=s.owner_id "
            "WHERE s.guild_id=? AND s.investor_id=?",
            (gid, user_id),
        ):
            _, bond_owed, _, _ = self._bond_obligations(gid, r["owner_id"])
            net_company = max(0, r["funds"] + company_mod.invested(r["level"]) - bond_owed)
            _, investors = company_mod.stake_values(net_company, self._stakes(gid, r["owner_id"]))
            out["held"] += r["amount"]
            out["held_value"] += investors.get(user_id, 0)
        return out

    def _company_take_for(self, guild_id: int, user_id: int, need: int) -> int:
        """強制執行: 社債権者の弁済引き当て分を隔離した残りの会社資金から need まで取り上げる。"""
        c = self._load(guild_id, user_id)
        if c is None:
            return 0
        _, bond_owed, _, _ = self._bond_obligations(guild_id, user_id)
        seizable = max(0, c["funds"] - bond_owed)
        taken = max(0, min(need, seizable))
        if taken:
            self._conn.execute(
                "UPDATE companies SET funds=funds-? WHERE guild_id=? AND user_id=?", (taken, guild_id, user_id)
            )
        return taken

    def _company_dissolve_for(self, guild_id: int, user_id: int) -> int:
        """自己破産: 会社をたたみ、まず未償還社債権者へ優先弁済した残りの会社資金を返す。"""
        c = self._load(guild_id, user_id)
        if c is None:
            return 0
        if c["kind"] == fund_mod.FUND_KIND:
            owner_share = self._fund_dissolve(guild_id, user_id) if self._fund_dissolve is not None else 0
            self._conn.execute("DELETE FROM companies WHERE guild_id=? AND user_id=?", (guild_id, user_id))
            return owner_share
        left_funds = self._default_company_bonds(guild_id, user_id, c["name"], c["funds"])
        self._conn.execute("DELETE FROM companies WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        self._drop_stakes(guild_id, user_id)  # 社長の自己破産で会社がなくなると、出資も戻らない
        return left_funds

    def _seize_held_bonds_for(self, guild_id: int, lender_id: int) -> int:
        """貸し手個人の自己破産: 保有中の会社債を SEIZE_RATE で換金回収し、債権を終了させる。"""
        rows = self._all(
            "SELECT id, principal, base_interest, accrued_bonus, repaid "
            "FROM company_bonds WHERE guild_id=? AND lender_id=? AND status IN ('active', 'overdue')",
            (guild_id, lender_id),
        )
        total = 0
        for r in rows:
            rem = company_mod.bond_remaining(r["principal"], r["base_interest"], r["accrued_bonus"], r["repaid"])
            total += int(rem * teiai.SEIZE_RATE)
            self._conn.execute("UPDATE company_bonds SET status='seized' WHERE id=?", (r["id"],))
        return total


def company_bond_asset_collector(company: CompanyRepo) -> AssetCollector:
    """保有中の会社債（短期・長期）を B/S へ計上する AssetCollector。"""

    def collect(guild_id: int, add: AddAssetPart, now: float) -> None:
        company.collect_bond_assets(guild_id, add)

    return collect


def company_bond_seizure_value_step(company: CompanyRepo) -> SeizureValueStep:
    """貸し手個人の自己破産: 保有する会社債を SEIZE_RATE で換金回収して破産財団へ組み入れる。"""

    def seize_value(guild_id: int, user_id: int, now: float) -> int:
        return company._seize_held_bonds_for(guild_id, user_id)

    return seize_value


def company_seizure_step(account: AccountCore, company: CompanyRepo, notices: INoticeSink) -> AssetSeizureStep:
    """強制執行: 会社資金を差し押さえる（社債引当分と事業所には手を付けない）。"""

    def seize(guild_id: int, user_id: int, need: int, reason: str, now: float) -> int:
        taken = company._company_take_for(guild_id, user_id, need)
        if taken:
            account.ledger(
                guild_id,
                user_id,
                0,
                account.raw_balance(guild_id, user_id),
                f"強制執行:会社資金の差し押さえ（{taken:,}ペリカ）",
                kind="seizure_memo",
            )
            notices.note_for(guild_id, user_id, "seize_company", taken=taken)
        return taken

    return seize


def company_liquidation_step(account: AccountCore, company: CompanyRepo) -> LiquidationStep:
    """自己破産: 会社をたたみ、社債優先弁済後に残った会社資金を現金に戻す（そのあと、個人債権者への配当に回る）。"""

    def liquidate(guild_id: int, user_id: int, now: float) -> None:
        saved = company._company_dissolve_for(guild_id, user_id)
        if saved:
            account.apply(guild_id, user_id, saved, "破産:会社資金の差し押さえ", kind="bankrupt_company_return")

    return liquidate
