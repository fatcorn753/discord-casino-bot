"""会社の決算・IR・速報・生活費回収・B/S 集計・差し押さえ・清算ファクトリ。"""

from typing import Any

from domain import company as company_mod
from domain import fund as fund_mod
from domain import teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.bridges import (
    AddAssetPart,
    AssetCollector,
    AssetSeizureStep,
    INoticeSink,
    LiquidationStep,
    SeizureValueStep,
)
from domain.ports.contracts import (
    CompanyBankrupt,
    CompanyFlash,
    CompanyIrDraft,
    CompanyValuation,
)
from infra.db.account import AccountCore

from .bonds import CompanyRepo as Base


class CompanyRepo(Base):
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
