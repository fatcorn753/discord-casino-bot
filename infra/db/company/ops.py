"""会社の日常操作（設立・出資・引出・出荷・増築・事業変更・一時停止・配当設定）。"""

from typing import Any, cast

from domain import company as company_mod
from domain import fund as fund_mod
from domain import teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.contracts import (
    CompanyShipResult,
    CompanyView,
    StakeHolding,
    StakeInvestResult,
)

from .base import CompanyRepo as Base


class CompanyRepo(Base):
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
        cap = company_mod.storage_cap(c["kind"], c["level"])
        storage_full = float(c["stock"]) >= cap - 1e-6
        order, delivered, _ = self._order_progress_for(gid, day)
        order_rem = max(0.0, order.target_stock - delivered)
        own_grant_left = self._own_grant_left(c, day)
        view = cast(
            "CompanyView",
            {
                **c,
                "paused": int(paused),
                "invested": company_mod.invested(c["level"]),
                "daily_output": company_mod.daily_output(c["kind"], c["level"]),
                "storage_cap": cap,
                "upkeep": company_mod.daily_upkeep(c["level"]),
                "variable_cost": (
                    0 if (paused or storage_full) else company_mod.daily_variable_cost(c["kind"], c["level"], gid, day)
                ),
                "upgrade_cost": company_mod.upgrade_cost(c["level"]),
                "condition": state.condition.key,
                "yield_mult": state.yield_mult,
                "price": eff_price,
                "same_kind_active": same_kind_active,
                "crowd_mult": c_mult,
                "active_kinds": active_kinds,
                "diversity_mult": d_mult,
                "stock_value": int(c["stock"] * eff_price),
                "budget": self._company_budget_for(c, day),
                "own_grant_left": own_grant_left,
                "storage_full": storage_full,
                "order_kind": order.kind,
                "order_bonus_mult": order.bonus_mult,
                "order_remaining": int(order_rem),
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
            order, delivered, _ = self._order_progress_for(gid, day)
            order_rem = max(0.0, order.target_stock - delivered) if order.kind == c["kind"] else 0.0
            order_mult = order.bonus_mult if order.kind == c["kind"] else 1.0
            paid, pinhane, left, order_filled = company_mod.sale_with_order(
                c["stock"], price, self._company_budget_for(c, day), order_rem, order_mult
            )
            if paid <= 0:
                return False, fail("company_no_budget" if int(c["stock"] * price) > 0 else "company_nothing_to_ship")
            from_house = self._house.house_pay_for(gid, paid)
            shortfall = paid - from_house
            own_left = self._own_grant_left(c, day)
            from_own = min(shortfall, own_left)
            if from_own > 0:
                prev_used = int(c.get("grant_used", 0)) if c.get("grant_day", "") == day else 0
                c["grant_day"] = day
                c["grant_used"] = prev_used + from_own
            from_shared = shortfall - from_own
            if from_shared > 0:
                self._house.house_grant_use_for(gid, day, from_shared)  # プールと自社保証枠を超えた分を全体枠から
            if order_filled > 0.0:
                self._record_order_delivery(gid, day, c["kind"], order_filled)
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
