"""会社（設立・出資・会社債・生産・出荷・増築・倒産）の永続化リポジトリ（SRP・Constructor DI）。

数字と決まりは `domain/company.py`、表は `infra/db/schema/ddl/company.py` の `companies`・`company_stakes`・`company_bond_offers`・`company_bonds`。
設立費・建設費・維持費・変動費はすべて帝愛物産の買取プール（`teiai_house`）へ入る。出荷の代金は、まずこのプールから出て、足りない分は1日の買取枠（DAILY_GRANT）まで帝愛が新しく出す。
会社債（#273）は帝愛銀行・帝愛物産から完全隔離し、個人プレイヤー ↔ 会社資金で完結する。
"""

from collections.abc import Callable
from typing import Any, cast

from domain import company as company_mod
from domain import fund as fund_mod
from domain.ports.bridges import (
    IHouseAccount,
    INoticeSink,
    IStatusReader,
)
from domain.ports.contracts import (
    CompanyBondOfferView,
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
            "close_profit=?, ir_day=?, grant_day=?, grant_used=? WHERE guild_id=? AND user_id=?",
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
                c.get("grant_day", ""),
                int(c.get("grant_used", 0)),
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
        prev_stock = float(c["stock"])
        cap = company_mod.storage_cap(c["kind"], c["level"])
        diversity = 1.0
        if not paused:
            _, active_kinds = self._guild_industry_stats(gid)
            diversity = company_mod.diversity_mult(active_kinds)
            c["stock"] = company_mod.produce(
                c["kind"],
                c["level"],
                gid,
                prev_stock,
                c["stock_ts"],
                now,
                self._tz_hours,
                diversity=diversity,
            )
        c["stock_ts"] = max(c["stock_ts"], now)
        self._expire_offers_for(gid, now, c["user_id"])
        has_overdue = self._settle_due_bonds(c, now)
        today = company_mod.day_of(now, self._tz_hours)
        fee = company_mod.daily_upkeep(c["level"])
        sim_stock = prev_stock
        while c["upkeep_day"] < today:
            _close_day(c)
            c["upkeep_day"] = company_mod.next_day(c["upkeep_day"])
            if paused or sim_stock >= cap - 1e-6:
                var_cost = 0
            else:
                day_prod = (
                    company_mod.daily_output(c["kind"], c["level"])
                    * company_mod.day_state(c["kind"], gid, c["upkeep_day"]).yield_mult
                )
                room = max(0.0, cap - sim_stock)
                produced_day = min(room, day_prod)
                var_cost = company_mod.variable_cost_for_produced(produced_day)
                sim_stock = min(cap, sim_stock + day_prod * diversity)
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
        """帝愛物産のサーバー共通買取予算（買取プールの残高と、今日の全体買取枠の残り）。"""
        grant = self._house.house_grant_left_for(guild_id, day, company_mod.DAILY_GRANT)
        return self._house.house_balance_for(guild_id) + grant

    def _own_grant_left(self, c: dict[str, Any], day: str) -> int:
        """この会社の、きょうの自社基礎保証買取枠の残り（#348: 他社の早押しで枯れない）。"""
        if c["kind"] == fund_mod.FUND_KIND:
            return 0
        used = int(c.get("grant_used", 0)) if c.get("grant_day", "") == day else 0
        return max(0, company_mod.company_daily_guarantee(c["kind"], c["level"]) - used)

    def _company_budget_for(self, c: dict[str, Any], day: str) -> int:
        """この会社が今日出荷に使える買取予算（サーバー共通予算 + 自社基礎保証枠の残り）。"""
        return self._budget_for(c["guild_id"], day) + self._own_grant_left(c, day)

    def _order_progress_for(self, guild_id: int, day: str) -> tuple[company_mod.TeiaiOrder, float, int]:
        """その日の「帝愛の注文」と、現在の (納品済み在庫量, 協力社数) を返す（#347/#348）。"""
        order = company_mod.daily_order(guild_id, day)
        row = self._one(
            "SELECT delivered_stock, contributors FROM teiai_orders WHERE guild_id=? AND day=? AND kind=?",
            (guild_id, day, order.kind),
        )
        if row is None:
            return order, 0.0, 0
        return order, float(row["delivered_stock"]), int(row["contributors"])

    def _record_order_delivery(self, guild_id: int, day: str, kind: str, filled_stock: float) -> None:
        if filled_stock <= 0.0:
            return
        self._conn.execute(
            "INSERT INTO teiai_orders (guild_id, day, kind, delivered_stock, contributors) "
            "VALUES (?, ?, ?, ?, 1) "
            "ON CONFLICT(guild_id, day, kind) DO UPDATE SET "
            "delivered_stock = delivered_stock + excluded.delivered_stock, "
            "contributors = contributors + 1",
            (guild_id, day, kind, filled_stock),
        )
