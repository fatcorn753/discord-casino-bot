"""帝愛銀行リポジトリの基礎部分: コンストラクタ・2層熟成・利付債トランシェ同期・手元現金管理。

クエリ定義は infra/db/sql/bank/base.sql にある。
"""

import math
import random
from typing import cast

from domain import bonds as bonds_mod
from domain import rates, teiai, yield_curve
from domain.ports.bridges import (
    AdjustedWealthReader,
    BankruptExecutor,
    DebtorRiskReader,
    ExcessLossSink,
    GraceEnterHook,
    INoticeSink,
    IStatusReader,
    MarginRatioReader,
    NoOpNoticeSink,
    NoOpStatusReader,
    TaxShortfallHook,
    noop_adjusted_wealth_reader,
    noop_bankrupt_executor,
    noop_debtor_risk_reader,
    noop_excess_loss_sink,
    noop_grace_enter_hook,
    noop_margin_ratio_reader,
    noop_tax_shortfall_hook,
)
from domain.ports.repos import IBankRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo
from infra.db.sql_loader import sql

_DAY = 86400.0


class BankRepo(ScopedRepo, IBankRepo):
    """帝愛銀行・破産猶予・CDS。"""

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        notices: INoticeSink | None = None,
        status_reader: IStatusReader | None = None,
        margin_ratio_reader: MarginRatioReader | None = None,
        grace_enter_hook: GraceEnterHook | None = None,
        bankrupt_executor: BankruptExecutor | None = None,
        excess_sink: ExcessLossSink | None = None,
        tax_shortfall_hook: TaxShortfallHook | None = None,
        debtor_risk_reader: DebtorRiskReader | None = None,
        adjusted_wealth_reader: AdjustedWealthReader | None = None,
        guild_id: int = 0,
        strict: bool = False,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._notices: INoticeSink = notices or NoOpNoticeSink()
        self._status_reader: IStatusReader = status_reader or NoOpStatusReader()
        self._margin_ratio_reader: MarginRatioReader = margin_ratio_reader or noop_margin_ratio_reader
        self._grace_enter_hook: GraceEnterHook = grace_enter_hook or noop_grace_enter_hook
        self._bankrupt_executor: BankruptExecutor = bankrupt_executor or noop_bankrupt_executor
        self._excess_sink: ExcessLossSink = excess_sink or noop_excess_loss_sink
        self._tax_shortfall_hook: TaxShortfallHook = tax_shortfall_hook or noop_tax_shortfall_hook
        self._debtor_risk_reader: DebtorRiskReader = debtor_risk_reader or noop_debtor_risk_reader
        self._adjusted_wealth_reader: AdjustedWealthReader = (
            adjusted_wealth_reader if adjusted_wealth_reader is not None else noop_adjusted_wealth_reader
        )

    def _ensure_bank_children(self, guild_id: int) -> None:
        self._conn.execute(sql("bank/base", "ensure_thermostat"), (guild_id,))
        self._conn.execute(sql("bank/base", "ensure_trust"), (guild_id,))

    def _risk_free_raw_for(self, guild_id: int) -> float:
        v = self._scalar(sql("bank/base", "select_rf"), (guild_id,))
        return float(v) if v is not None and v > 0 else rates.BASE_RISK_FREE_PER_DAY

    def _season_deposits_for(self, guild_id: int, now: float) -> None:
        """未熟成信託枠 $D_{\\mathrm{new}}$ を現在時刻 `now` まで連続熟成させる（#142）。"""
        rows = self._all(sql("bank/base", "list_unseasoned_deposits"), (guild_id,))
        for r in rows:
            amount = float(r["amount"])
            unseasoned = min(amount, max(0.0, float(r["unseasoned_amount"])))
            core = max(0.0, amount - unseasoned)
            s_ts = float(r["seasoned_ts"])
            if s_ts <= 0.0:
                self._conn.execute(
                    sql("bank/base", "set_seasoning"),
                    (unseasoned, now, guild_id, r["user_id"]),
                )
                continue
            dt_days = (now - s_ts) / _DAY
            if dt_days <= 0.0:
                continue
            next_bal = yield_curve.season_trust_balance(
                yield_curve.TrustBalance(unseasoned=unseasoned, core=core),
                dt_days,
                rates.TRUST_PARAMS,
            )
            self._conn.execute(
                sql("bank/base", "set_seasoning"),
                (min(amount, next_bal.unseasoned), now, guild_id, r["user_id"]),
            )

    def _sync_loan_tranches_for(self, guild_id: int, cash: float, now: float) -> tuple[float, float]:
        """利付債トランシェのクーポン受取と満期元本回収を反映し、(更新後現金, 稼働中元本合計) を返す（#127）。"""
        rows = self._all(sql("bank/base", "list_active_tranches"), (guild_id,))
        active_principal = 0.0
        for r in rows:
            principal = float(r["principal"])
            rate = float(r["rate_per_day"])
            due_at = float(r["due_at"])
            last_at = float(r["last_coupon_at"])
            if now >= due_at:
                dt_days = max(0.0, (due_at - last_at) / _DAY)
                coupon = principal * math.expm1(rate * dt_days) if dt_days > 0.0 else 0.0
                cash += principal + coupon
                self._conn.execute(
                    sql("bank/base", "mark_tranche_matured"),
                    (due_at, r["id"]),
                )
                continue
            dt_days = max(0.0, (now - last_at) / _DAY)
            if dt_days > 0.0:
                cash += principal * math.expm1(rate * dt_days)
                self._conn.execute(sql("bank/base", "set_tranche_coupon_at"), (now, r["id"]))
            active_principal += principal
        return cash, active_principal

    def _credit_exposure_raw_for(self, guild_id: int) -> float:
        """銀行の純信用エクスポージャー X_credit = L_loan - J + P（#286）。"""
        loan_total = float(self._scalar(sql("bank/base", "sum_active_tranches"), (guild_id,)) or 0.0)
        junk_face = 0.0
        prot_face = 0.0
        for r in self._all(sql("bank/base", "list_active_bonds_full"), (guild_id,)):
            kind = bonds_mod.KINDS.get(r["kind"])
            if kind is None or not kind.is_credit_risky:
                continue
            face = self._bond_face_of(r)
            if kind.is_protection:
                prot_face += face
            else:
                junk_face += face
        return loan_total - junk_face + prot_face

    def credit_exposure_for(self, guild_id: int, now: float) -> float:
        """銀行の純信用エクスポージャー X_credit = L_loan - J + P（#286）。"""
        self.bank_sync_for(guild_id, now)
        return self._credit_exposure_raw_for(guild_id)

    def _bond_face_of(self, r: dict[str, object]) -> float:
        if r["face_value"] is not None:
            return float(cast(float, r["face_value"]))
        rate = float(cast(float, r["rate"])) if r["rate"] is not None else 0.0
        return float(cast(float, r["principal"])) * (1.0 + rate / 100.0)

    def _required_reserve_for_sync(self, guild_id: int, now: float, *, cash_hint: float | None = None) -> float:
        """sync 時に余剰貸出バッファ判定へ使う必要準備額（#142・#286: ジャンク債・保護買いのデフォルト確率を反映）。"""
        dep = self._one(sql("bank/base", "sum_deposits"), (guild_id,))
        total_dep = float(dep["total"]) if dep is not None else 0.0
        unseasoned = min(total_dep, float(dep["unseasoned"]) if dep is not None else 0.0)
        locks = self.bank_locks_for(guild_id, now)
        rf_obs, credit_rows = self._split_bond_obligations_for_sync(guild_id, now)
        base_req = yield_curve.required_reserve(
            locks,
            total_dep,
            rf_obs,
            rates.LIQ_PARAMS,
            unseasoned_deposits=unseasoned,
        )
        if not credit_rows:
            return base_req
        if cash_hint is None:
            bank_row = self._one(sql("bank/base", "get_bank_row"), (guild_id,))
            cash_hint = float(bank_row["cash"]) if bank_row is not None else 0.0
        base_surplus = cash_hint - base_req
        credit_exp = self._credit_exposure_raw_for(guild_id)
        credit_reserve = 0.0
        for kind, face, tau in credit_rows:
            _, res_w = bonds_mod.credit_payoff_and_reserve_weights(
                kind, tau, base_surplus, rates.LIQ_PARAMS, credit_exposure=credit_exp
            )
            credit_reserve += res_w * face
        return base_req + credit_reserve

    def _excess_reserve_from_cash_for(self, guild_id: int, cash: float, now: float) -> float:
        """預金残高・引当金ロック・社債償還債務から超過準備 $S$ を計算する。"""
        return cash - self._required_reserve_for_sync(guild_id, now, cash_hint=cash)

    def _split_bond_obligations_for_sync(
        self, guild_id: int, now: float
    ) -> tuple[list[tuple[float, float]], list[tuple[bonds_mod.Kind, float, float]]]:
        rows = self._all(sql("bank/base", "list_active_bonds_full"), (guild_id,))
        rf_obs: list[tuple[float, float]] = []
        credit_rows: list[tuple[bonds_mod.Kind, float, float]] = []
        for r in rows:
            face = self._bond_face_of(r)
            tau = max(0.0, (float(r["due"]) - now) / _DAY)
            kind = bonds_mod.KINDS.get(r["kind"])
            if kind is not None and kind.is_credit_risky:
                credit_rows.append((kind, face, tau))
            else:
                rf_obs.append((face, tau))
        return rf_obs, credit_rows

    def _bond_obligations_for_sync(self, guild_id: int, now: float) -> list[tuple[float, float]]:
        rows = self._all(sql("bank/base", "list_active_bonds_full"), (guild_id,))
        return [(self._bond_face_of(r), max(0.0, (float(r["due"]) - now) / _DAY)) for r in rows]

    def _deploy_surplus_tranche(
        self, guild_id: int, cash: float, active_principal: float, req_reserve: float, dt_days: float, now: float
    ) -> tuple[float, float]:
        """超過準備バッファを超える余剰のみを Duffie–Singleton リスク調整金利の利付債トランシェとして貸し出す（#142・#286）。"""
        deploy_rate = rates.TRUST_PARAMS.deploy_rate_per_day
        if dt_days <= 0.0 or deploy_rate <= 0.0:
            return cash, active_principal
        surplus = cash - req_reserve
        room = surplus - rates.TRUST_PARAMS.deploy_buffer
        if room <= 0.0:
            return cash, active_principal
        deploy_amt = room * (-math.expm1(-deploy_rate * dt_days))
        if deploy_amt < teiai.LOAN_TRANCHE_MIN_AMOUNT:
            return cash, active_principal
        r_t = self._risk_free_raw_for(guild_id)
        term_days = teiai.LOAN_TRANCHE_DAYS
        credit_exp = self._credit_exposure_raw_for(guild_id)
        lam_q = bonds_mod.risk_neutral_hazard_per_day(
            bonds_mod.JUNK, surplus, rates.LIQ_PARAMS, credit_exposure=credit_exp
        )
        coupon_rate = yield_curve.duffie_singleton_loan_yield(
            rates.CIR_PARAMS, r_t, term_days, lam_q, bonds_mod.LOAN_LGD
        )
        self._conn.execute(
            sql("bank/base", "insert_tranche"),
            (guild_id, deploy_amt, coupon_rate, now, now + term_days * _DAY, now),
        )
        return cash - deploy_amt, active_principal + deploy_amt

    def apply_loan_credit_loss_for(
        self, guild_id: int, dt_days: float, now: float, rng: random.Random | None = None
    ) -> float:
        """稼働中の地下融資トランシェへ λ^P(S) 連動の焦げ付き（LGD 減損）を適用し、損失合計を返す（#286）。"""
        if dt_days <= 0.0:
            return 0.0
        rng_use = rng if rng is not None else cast("random.Random", random)
        state = self.bank_sync_for(guild_id, now)
        surplus = self._excess_reserve_from_cash_for(guild_id, state["cash"], now)
        p_def = bonds_mod.default_probability_at(bonds_mod.JUNK, dt_days * 24.0, surplus, rates.LIQ_PARAMS)
        if p_def <= 0.0:
            return 0.0
        rows = self._all(sql("bank/base", "list_active_tranches"), (guild_id,))
        total_loss = 0.0
        for r in rows:
            if rng_use.random() >= p_def:
                continue
            principal = float(r["principal"])
            loss = principal * bonds_mod.LOAN_LGD
            remaining = principal - loss
            total_loss += loss
            if remaining < 1.0:
                self._conn.execute(sql("bank/base", "mark_tranche_matured"), (now, r["id"]))
            else:
                self._conn.execute(sql("bank/base", "set_tranche_principal"), (remaining, r["id"]))
        if total_loss > 0.0:
            new_loaned = max(0.0, state["loaned"] - total_loss)
            self.bank_set_for(guild_id, state["cash"], new_loaned)
        return total_loss

    def bank_loan_credit_tick(self, now: float, dt_days: float, rng: random.Random | None = None) -> float:
        """稼働中の地下融資トランシェへ λ^P(S) 連動の焦げ付き（LGD 減損）を適用する（#286）。"""
        with self._db.tx():
            return self.apply_loan_credit_loss_for(self._g(), dt_days, now, rng)

    def bank_sync_for(self, guild_id: int, now: float) -> dict[str, float]:
        """銀行の現金・信託熟成・利付債トランシェ回収・余剰貸出を現在時刻まで同期する。"""
        row = self._one(sql("bank/base", "get_bank_row"), (guild_id,))
        if row is None:
            self._conn.execute(sql("bank/base", "insert_bank"), (guild_id, now))
            self._ensure_bank_children(guild_id)
            return {"cash": 0.0, "loaned": 0.0}
        self._ensure_bank_children(guild_id)
        self._season_deposits_for(guild_id, now)
        cash = float(row["cash"])
        loaned = float(row["loaned"])
        prev_ts = float(row["ts"])
        dt_days = max(0.0, (now - prev_ts) / _DAY) if prev_ts > 0.0 else 0.0

        cash, active_principal = self._sync_loan_tranches_for(guild_id, cash, now)
        legacy_loaned = max(0.0, loaned - active_principal)
        if dt_days > 0.0 and legacy_loaned > 0.0:
            recovered = legacy_loaned * (-math.expm1(-rates.LIQ_PARAMS.loan_recovery_per_day * dt_days))
            legacy_loaned = max(0.0, legacy_loaned - recovered)
            cash += recovered

        if dt_days > 0.0:
            req_reserve = self._required_reserve_for_sync(guild_id, now)
            cash, active_principal = self._deploy_surplus_tranche(
                guild_id, cash, active_principal, req_reserve, dt_days, now
            )

        loaned_next = active_principal + legacy_loaned
        next_ts = max(prev_ts, now)
        if cash != float(row["cash"]) or loaned_next != loaned or next_ts != prev_ts:
            self._conn.execute(
                sql("bank/base", "set_bank_state"),
                (cash, loaned_next, next_ts, guild_id),
            )
        return {"cash": cash, "loaned": loaned_next}

    def bank_locks_for(self, guild_id: int, now: float) -> float:
        """引当金のロック額（基底実装; `reserve.py` で詳細を定義）。"""
        return cast(float, 0.0)

    def bank_set_for(self, guild_id: int, cash: float, loaned: float) -> None:
        self._conn.execute(sql("bank/base", "set_bank_cash_loaned"), (cash, loaned, guild_id))
