"""債券の記録。購入・満期の決着・倒産抽選・売却。

表の定義は infra/db/schema/tables.py にある。利率などの数字は domain/bonds.py。
帝愛社債（#35）: 発行体は帝愛銀行。購入の元本は銀行の手元の現金に入り、満期・売却・換金で銀行から払う。
元本は銀行の負債なので、出し入れをサーモスタットに通さない（thermo=False）。銀行が得をした・損をした分
（ジャンク債の倒産で残った元本、売却の値引き・上乗せ、利息）だけを、サーモスタットに通す。
満期の元本と利息はまとめて、現金 → 信託 → 熱浴・共済の順で満額払う（#35。手元の現金で打ち切らない）。
クエリ定義は infra/db/sql/bonds.sql にある。
"""

import random
from collections.abc import Mapping
from typing import Any, cast

from domain import bonds as bonds_mod
from domain import market as market_mod
from domain import rates
from domain.errors import Outcome, fail
from domain.ports.bridges import (
    DebtRepayHook,
    GainsTaxCollector,
    IBankCashFlow,
    IBondHoldings,
    IMarginCollateralGuard,
    NoOpMarginCollateralGuard,
    noop_debt_repay_hook,
    noop_gains_tax_collector,
)
from domain.ports.contracts import ActiveBond, BondQuote, BondRow, HoldingBook
from domain.ports.repos import IBondRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo
from infra.db.sql_loader import sql


def _bond_maturity_payout(row: Mapping[str, Any] | BondRow, kind: bonds_mod.Kind) -> int:
    face = row.get("face_value")
    if face is not None:
        return int(face)
    return bonds_mod.maturity_payout(kind, int(row["principal"]), row["rate"])


class BondRepo(ScopedRepo, IBondRepo, IBondHoldings):
    """債券（元本を預かり、満期に利息つきで返す。ジャンク債は倒産することがある）。購入・満期の決着・解約。"""

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        bank: IBankCashFlow,
        debt_repay: DebtRepayHook | None = None,
        collateral_guard: IMarginCollateralGuard | None = None,
        guild_id: int = 0,
        strict: bool = False,
        *,
        tax: GainsTaxCollector | None = None,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._bank = bank
        self._debt_repay: DebtRepayHook = debt_repay or noop_debt_repay_hook
        self._collateral_guard: IMarginCollateralGuard = collateral_guard or NoOpMarginCollateralGuard()
        self._tax: GainsTaxCollector = tax or noop_gains_tax_collector

    def bond_buy(self, user_id: int, kind_key: str, amount: int, now: float) -> Outcome[str]:
        """債券を買う。(成功か, Failure | "") を返す。"""
        kind = bonds_mod.KINDS.get(kind_key)
        if kind is None:
            return False, fail("bond_invalid_kind")
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if amount < bonds_mod.MIN_AMOUNT:
                return False, fail("bond_min_amount", min_amount=bonds_mod.MIN_AMOUNT)
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return False, fail("debt_blocks", debt=debt, verb="買えません")
            bal = self._account.raw_balance(gid, user_id)
            if bal < amount:
                return False, fail("insufficient_balance", balance=bal)
            rf = self._bank.risk_free_per_day_for(gid, now)
            surplus = self._bank.excess_reserve_for(gid, now)
            credit_exp = self._bank.credit_exposure_for(gid, now) if kind.is_credit_risky else 0.0
            face_value, rate = rates.bond_issue_quote(kind, rf, surplus, amount, credit_exposure=credit_exp)
            self._account.apply(gid, user_id, -amount, f"債券購入:{kind.name}", kind="bond_buy")
            self._bank.bank_income_for(gid, amount, now, thermo=False)
            self._conn.execute(
                sql("bonds", "insert_bond"),
                (gid, user_id, kind_key, amount, now + kind.hours * 3600, now, rate, face_value),
            )
            return True, ""

    def bond_values(self) -> dict[int, int]:
        """{ユーザーID: 預けている元本の合計}（このサーバーの、保有中の債券。ランキングの総資産に含める）。"""
        with self._lock:
            gid = self._g()
            return {r["user_id"]: r["p"] for r in self._all(sql("bonds", "sum_active_principal_by_user"), (gid,))}

    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        with self._lock:
            for r in self._all(sql("bonds", "sum_active_principal_by_user"), (guild_id,)):
                totals[r["user_id"]] = totals.get(r["user_id"], 0) + r["p"]

    def bond_list(self, user_id: int, recent: int = 5) -> HoldingBook[BondRow]:
        """保有中（満期が近い順）と、直近に決着したもの（新しい順）。"""
        with self._lock:
            rows: list[BondRow] = self._all(sql("bonds", "list_bonds"), (self._g(), user_id))
        active = sorted((r for r in rows if r["status"] == "active"), key=lambda r: r["due"])
        done = [r for r in reversed(rows) if r["status"] != "active"][:recent]
        return {"active": active, "done": done}

    def bond_settle(self, now: float, rng: random.Random | None = None) -> list[BondRow]:
        """ジャンク債の倒産抽選と、満期を過ぎた債券の決着（このサーバー全員分）。決着した行（status と paid つき）を返す。

        倒産抽選は、その時点の銀行の超過準備 S に連動したリアルタイムの信用スプレッド λ(t)（#190）で引く。
        """
        rng = rng if rng is not None else cast("random.Random", random)
        out: list[BondRow] = []
        offset = 0  # このバッチの流入（倒産で返さなくてよくなった元本と、満期で返す元本）
        matured: list[tuple[BondRow, Any, int]] = []
        with self._db.tx():
            gid = self._g()
            surplus = self._bank.excess_reserve_for(gid, now)  # いまの超過準備 S（λ(t) の参照元。#190）
            bond_rows: list[BondRow] = self._all(sql("bonds", "list_active_bonds"), (gid,))
            for row in bond_rows:
                kind = bonds_mod.KINDS[row["kind"]]
                until = min(now, row["due"])
                since = row["checked"] if row["checked"] is not None else row["ts"]
                roll = bool(kind.default_pct) and until > since
                triggered = roll and rng.random() < bonds_mod.default_probability_at(
                    kind, (until - since) / 3600, surplus, rates.LIQ_PARAMS
                )
                if kind.is_protection:
                    if triggered:
                        payout = _bond_maturity_payout(row, kind)
                        offset += row["principal"]
                        matured.append((row, kind, max(0, payout - row["principal"])))
                        continue
                    if roll:
                        self._conn.execute(sql("bonds", "upsert_default_check"), (row["id"], until))
                    if row["due"] <= now:
                        self._conn.execute(sql("bonds", "mark_defaulted"), (row["id"],))
                        self._account.record_pnl(
                            gid,
                            row["user_id"],
                            "bond_default_loss",
                            -row["principal"],
                            taxable=market_mod.is_taxable_category("bonds"),
                            ref_type="bond",
                            ref_id=row["id"],
                        )
                        offset += row["principal"]
                        out.append({**row, "status": "defaulted", "paid": 0})
                    continue
                if triggered:
                    self._conn.execute(sql("bonds", "mark_defaulted"), (row["id"],))
                    self._account.record_pnl(
                        gid,
                        row["user_id"],
                        "bond_default_loss",
                        -row["principal"],
                        taxable=market_mod.is_taxable_category("bonds"),
                        ref_type="bond",
                        ref_id=row["id"],
                    )
                    offset += row["principal"]  # 返さなくてよくなった元本は、銀行の儲け（流入）になる
                    out.append({**row, "status": "defaulted", "paid": 0})
                    continue
                if roll:
                    self._conn.execute(
                        sql("bonds", "upsert_default_check"),
                        (row["id"], until),
                    )
                if row["due"] > now:
                    continue
                payout = _bond_maturity_payout(row, kind)
                interest = max(0, payout - row["principal"])
                # 元本の返済は負債が減るだけなので、サーモスタットには利息だけが流出として残る
                offset += row["principal"]
                matured.append((row, kind, interest))
            # 満期の元本と利息は、社債（シニア）の確定した債務: 倒産の流入と純額にして、まとめて
            # 現金 → 信託 → 熱浴・共済の順で払う（#35）。利息も手元の現金で打ち切らない
            self._bank.bank_pay_batch_for(gid, [r["principal"] + i for r, _, i in matured], now, offset=offset)
            for row, kind, interest in matured:
                # 帝愛の持ち口の分が払われずに残っても、社債は元本と利息を満額払う（シニアの保証。未払いは excess_unpaid）
                paid = row["principal"] + interest
                self._account.ensure(gid, row["user_id"])
                self._account.apply(
                    gid,
                    row["user_id"],
                    paid,
                    f"債券償還:{kind.name}",
                    income=interest,
                    kind="bond_redemption",
                    pnl=(
                        "bond_interest",
                        interest,
                        market_mod.is_taxable_category("bonds"),
                        "bond",
                        row["id"],
                    ),
                )
                self._debt_repay(gid, row["user_id"], row["principal"], f"帝愛への返済（債券の元本:{kind.name}）")
                self._conn.execute(sql("bonds", "mark_paid"), (paid, row["id"]))
                out.append({**row, "status": "paid", "paid": paid})
        return sorted(out, key=lambda o: o["id"])

    def bond_price(self, row: BondRow, now: float) -> int:
        """その債券を、いま売ったときの手取り（売れない債券は 0）。表示用。"""
        kind = bonds_mod.KINDS[row["kind"]]
        if not kind.sellable:
            return 0
        with self._db.tx():
            return self._sale_value_for(self._g(), row, now)

    def bond_quote(self, kind_key: str, amount: int, now: float) -> BondQuote:
        """いま買うときの利率・満期の受取額・すぐ売ったときの手取り（無差別価格。#131・#286）。"""
        kind = bonds_mod.KINDS[kind_key]
        with self._db.tx():
            gid = self._g()
            rf = self._bank.risk_free_per_day_for(gid, now)
            surplus = self._bank.excess_reserve_for(gid, now)
            credit_exp = self._bank.credit_exposure_for(gid, now) if kind.is_credit_risky else 0.0
        face_value, rate = rates.bond_issue_quote(kind, rf, surplus, amount, credit_exposure=credit_exp)
        tau_days = kind.hours / 24.0
        if kind.sellable:
            _, res_w = bonds_mod.credit_payoff_and_reserve_weights(
                kind, tau_days, surplus, rates.LIQ_PARAMS, credit_exposure=credit_exp
            )
            surplus_after = surplus + amount - res_w * face_value
            exp_after = credit_exp + (
                face_value if kind.is_protection else (-face_value if kind.is_credit_risky else 0.0)
            )
            sale = rates.bond_sale_payout(
                kind, float(face_value), rf, surplus_after, tau_days, credit_exposure=exp_after
            )
        else:
            sale = 0
        return BondQuote(rate=rate, payout=face_value, sale=sale)

    def _sale_value_for(self, guild_id: int, row: Any, now: float) -> int:
        """満期前の売却手取り（#131・#190・#286: HJB 無差別買戻価格へ統合）。"""
        kind = bonds_mod.KINDS[row["kind"]]
        face = _bond_maturity_payout(row, kind)
        rf = self._bank.risk_free_per_day_for(guild_id, now)
        surplus = self._bank.excess_reserve_for(guild_id, now)
        credit_exp = self._bank.credit_exposure_for(guild_id, now) if kind.is_credit_risky else 0.0
        remaining_days = max(0.0, (float(row["due"]) - now) / 86400.0)
        return rates.bond_sale_payout(kind, float(face), rf, surplus, remaining_days, credit_exposure=credit_exp)

    def bond_cancel(self, user_id: int, bond_id: int, now: float | None = None) -> Outcome[int]:
        """満期前に、いまの時価（無差別買戻価格。ジャンク債はさらに生存確率つき。#190）で売る。(成功か, 理由か受け取った額) を返す。"""
        with self._db.tx():
            gid = self._g()
            row = self._one(
                sql("bonds", "get_active_bond_kind_principal"),
                (bond_id, gid, user_id),
            )
            if row is not None:
                reason = self._collateral_guard.check_bond_cancel(gid, user_id, bond_id)
                if reason is not None:
                    return False, reason
            return self.bond_cancel_locked_for(gid, user_id, bond_id, now, taxable=True)

    def active_bonds_for(self, guild_id: int, user_id: int) -> list[ActiveBond]:
        """持っている（status='active' の）債券（古い順）。呼び出し側のトランザクションの中で使う。"""
        return [
            ActiveBond(id=r["id"], kind=r["kind"], principal=r["principal"])
            for r in self._all(
                sql("bonds", "list_active_bond_ids"),
                (guild_id, user_id),
            )
        ]

    def bond_write_off_for(self, guild_id: int, user_id: int, bond_id: int, payout: int, now: float) -> None:
        row = self._one(
            sql("bonds", "get_active_bond_principal"),
            (bond_id, guild_id, user_id),
        )
        if row is None:
            return
        self._settle_early_for(
            guild_id, user_id, row["principal"], payout, now, "破産:債券の差し押さえ", kind="bond_seizure"
        )
        self._conn.execute(sql("bonds", "mark_cancelled"), (payout, bond_id))

    def _settle_early_for(
        self,
        guild_id: int,
        user_id: int,
        principal: int,
        payout: int,
        now: float,
        reason: str,
        kind: str = "bond_sell",
        *,
        pnl: tuple[str, int, bool, str, int | None] | None = None,
    ) -> None:
        """満期の前に payout で払い戻す（売却・破産の換金）。

        元本の返済は負債が減るだけなので、元本を流入（offset）として純額にし、元本との差（値引きなら流入、
        上乗せなら流出）だけをサーモスタットに通す。払えない分は 現金 → 信託 → 熱浴・共済 の順で負担する（#33・#35）。
        """
        self._bank.bank_pay_batch_for(guild_id, [payout], now, offset=principal)
        self._account.apply(guild_id, user_id, payout, reason, kind=kind, pnl=pnl)

    def bond_cancel_locked_for(
        self, guild_id: int, user_id: int, bond_id: int, now: float | None = None, *, taxable: bool = False
    ) -> Outcome[int]:
        """bond_cancel の本体（呼び出し側が、ロックとトランザクションの中で使う）。"""
        row = self._one(
            sql("bonds", "get_active_bond_row"),
            (bond_id, guild_id, user_id),
        )
        if row is None:
            return False, fail("bond_not_found")
        kind = bonds_mod.KINDS[row["kind"]]
        if not kind.sellable:
            return False, fail("bond_not_sellable", name=kind.name)
        at = self._now() if now is None else now
        refund = self._sale_value_for(guild_id, row, at)
        # もともと自分のお金なので、借金の徴収はしない
        self._settle_early_for(
            guild_id,
            user_id,
            row["principal"],
            refund,
            at,
            "返金:債券売却",
            pnl=(
                "bond_sell_pnl",
                refund - row["principal"],
                taxable and market_mod.is_taxable_category("bonds"),
                "bond",
                bond_id,
            ),
        )
        self._conn.execute(sql("bonds", "mark_cancelled"), (refund, bond_id))
        return True, refund
