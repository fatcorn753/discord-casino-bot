"""帝愛銀行リポジトリの基礎部分: コンストラクタ・2層熟成・利付債トランシェ同期・手元現金管理。"""

import math
from typing import cast

from domain import rates, teiai, yield_curve
from domain.ports.bridges import (
    BankruptExecutor,
    ExcessLossSink,
    GraceEnterHook,
    INoticeSink,
    IStatusReader,
    MarginRatioReader,
    NoOpNoticeSink,
    NoOpStatusReader,
    noop_bankrupt_executor,
    noop_excess_loss_sink,
    noop_grace_enter_hook,
    noop_margin_ratio_reader,
)
from domain.ports.repos import IBankRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo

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

    def _ensure_bank_children(self, guild_id: int) -> None:
        self._conn.execute("INSERT OR IGNORE INTO teiai_thermostat (guild_id) VALUES (?)", (guild_id,))
        self._conn.execute("INSERT OR IGNORE INTO teiai_trust (guild_id) VALUES (?)", (guild_id,))

    def _risk_free_raw_for(self, guild_id: int) -> float:
        v = self._scalar("SELECT rf FROM teiai_trust WHERE guild_id=?", (guild_id,))
        return float(v) if v is not None and v > 0 else rates.BASE_RISK_FREE_PER_DAY

    def _season_deposits_for(self, guild_id: int, now: float) -> None:
        """未熟成信託枠 $D_{\\mathrm{new}}$ を現在時刻 `now` まで連続熟成させる（#142）。"""
        rows = self._all(
            "SELECT user_id, amount, unseasoned_amount, seasoned_ts FROM teiai_deposits "
            "WHERE guild_id=? AND unseasoned_amount > 0",
            (guild_id,),
        )
        for r in rows:
            amount = float(r["amount"])
            unseasoned = min(amount, max(0.0, float(r["unseasoned_amount"])))
            core = max(0.0, amount - unseasoned)
            s_ts = float(r["seasoned_ts"])
            if s_ts <= 0.0:
                self._conn.execute(
                    "UPDATE teiai_deposits SET unseasoned_amount=?, seasoned_ts=? WHERE guild_id=? AND user_id=?",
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
                "UPDATE teiai_deposits SET unseasoned_amount=?, seasoned_ts=? WHERE guild_id=? AND user_id=?",
                (min(amount, next_bal.unseasoned), now, guild_id, r["user_id"]),
            )

    def _sync_loan_tranches_for(self, guild_id: int, cash: float, now: float) -> tuple[float, float]:
        """利付債トランシェのクーポン受取と満期元本回収を反映し、(更新後現金, 稼働中元本合計) を返す（#127）。"""
        rows = self._all(
            "SELECT id, principal, rate_per_day, due_at, last_coupon_at FROM teiai_loan_tranches "
            "WHERE guild_id=? AND status='active' ORDER BY id",
            (guild_id,),
        )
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
                    "UPDATE teiai_loan_tranches SET status='matured', last_coupon_at=? WHERE id=?",
                    (due_at, r["id"]),
                )
                continue
            dt_days = max(0.0, (now - last_at) / _DAY)
            if dt_days > 0.0:
                cash += principal * math.expm1(rate * dt_days)
                self._conn.execute("UPDATE teiai_loan_tranches SET last_coupon_at=? WHERE id=?", (now, r["id"]))
            active_principal += principal
        return cash, active_principal

    def _required_reserve_for_sync(self, guild_id: int, now: float) -> float:
        """sync 時に余剰貸出バッファ判定へ使う必要準備額（#142）。"""
        dep = self._one(
            "SELECT COALESCE(SUM(amount), 0) AS total, COALESCE(SUM(unseasoned_amount), 0) AS unseasoned "
            "FROM teiai_deposits WHERE guild_id=? AND amount>0",
            (guild_id,),
        )
        total_dep = float(dep["total"]) if dep is not None else 0.0
        unseasoned = min(total_dep, float(dep["unseasoned"]) if dep is not None else 0.0)
        locks = self.bank_locks_for(guild_id, now)
        bond_obs = self._bond_obligations_for_sync(guild_id, now)
        return yield_curve.required_reserve(
            locks,
            total_dep,
            bond_obs,
            rates.LIQ_PARAMS,
            unseasoned_deposits=unseasoned,
        )

    def _excess_reserve_from_cash_for(self, guild_id: int, cash: float, now: float) -> float:
        """預金残高・引当金ロック・社債償還債務から超過準備 $S$ を計算する。"""
        return cash - self._required_reserve_for_sync(guild_id, now)

    def _bond_obligations_for_sync(self, guild_id: int, now: float) -> list[tuple[float, float]]:
        rows = self._all(
            "SELECT kind, principal, due, rate, face_value FROM bonds WHERE guild_id=? AND status='active'",
            (guild_id,),
        )
        obs: list[tuple[float, float]] = []
        for r in rows:
            if r["face_value"] is not None:
                face = float(r["face_value"])
            else:
                rate = float(r["rate"]) if r["rate"] is not None else 0.0
                face = float(r["principal"]) * (1.0 + rate / 100.0)
            obs.append((face, max(0.0, (float(r["due"]) - now) / _DAY)))
        return obs

    def _deploy_surplus_tranche(
        self, guild_id: int, cash: float, active_principal: float, req_reserve: float, dt_days: float, now: float
    ) -> tuple[float, float]:
        """超過準備バッファを超える余剰のみを利付債トランシェとして貸し出す（#142・#127）。"""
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
        coupon_rate = yield_curve.cir_yield(rates.CIR_PARAMS, r_t, term_days)
        self._conn.execute(
            "INSERT INTO teiai_loan_tranches "
            "(guild_id, principal, rate_per_day, issued_at, due_at, last_coupon_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'active')",
            (guild_id, deploy_amt, coupon_rate, now, now + term_days * _DAY, now),
        )
        return cash - deploy_amt, active_principal + deploy_amt

    def bank_sync_for(self, guild_id: int, now: float) -> dict[str, float]:
        """銀行の現金・信託熟成・利付債トランシェ回収・余剰貸出を現在時刻まで同期する。"""
        row = self._one("SELECT cash, loaned, ts FROM teiai_bank WHERE guild_id=?", (guild_id,))
        if row is None:
            self._conn.execute(
                "INSERT INTO teiai_bank (guild_id, cash, loaned, ts) VALUES (?, 0, 0, ?)", (guild_id, now)
            )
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
                "UPDATE teiai_bank SET cash=?, loaned=?, ts=? WHERE guild_id=?",
                (cash, loaned_next, next_ts, guild_id),
            )
        return {"cash": cash, "loaned": loaned_next}

    def bank_locks_for(self, guild_id: int, now: float) -> float:
        """引当金のロック額（基底実装; `reserve.py` で詳細を定義）。"""
        return cast(float, 0.0)

    def bank_set_for(self, guild_id: int, cash: float, loaned: float) -> None:
        self._conn.execute("UPDATE teiai_bank SET cash=?, loaned=? WHERE guild_id=?", (cash, loaned, guild_id))
