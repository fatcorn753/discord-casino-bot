"""台帳・口座残高プリミティブ（全リポジトリがコンポジションで共有する口座台帳）。

クエリ定義は infra/db/sql/account.sql にある。
"""

from domain import financials as fin
from domain import weekly
from domain.ports.bridges import IDebtLifecycleHook, NoOpDebtLifecycleHook
from domain.types import INITIAL_BALANCE
from infra.db.base import EcoDb, fetch_scalar
from infra.db.sql_loader import sql


class AccountCore:
    """口座の作成・残高操作・台帳記録を担う共有ストア（Mixin 継承に依存しない）。"""

    def __init__(self, db: EcoDb, debt_hook: IDebtLifecycleHook | None = None) -> None:
        self._db = db
        self._conn = db.conn
        self._lock = db.lock
        self._debt_hook: IDebtLifecycleHook = debt_hook or NoOpDebtLifecycleHook()

    def ensure(self, guild_id: int, user_id: int) -> None:
        """未登録なら初期残高つきで作る（呼び出し側のトランザクション内で使う）。"""
        cur = self._conn.execute(
            sql("account", "insert_account"),
            (guild_id, user_id, INITIAL_BALANCE, self._db.now_ts()),
        )
        if cur.rowcount:
            self.ledger(guild_id, user_id, INITIAL_BALANCE, INITIAL_BALANCE, "初期支給", kind="initial_grant")
            # 帝愛共済の口は配らない（総口数は固定。新しい人は、譲渡か帝愛の競りで手に入れる。#93）

    def record_pnl(
        self,
        guild_id: int,
        user_id: int,
        kind: str,
        amount: int,
        *,
        taxable: bool = False,
        ref_type: str = "",
        ref_id: int | None = None,
        ledger_id: int | None = None,
        ts: float | None = None,
        week: str | None = None,
    ) -> None:
        """実現損益明細（realized_pnl_entries）に 1 件記録する（#307）。amount == 0 は記録しない。"""
        if amount == 0:
            return
        now_ts = self._db.now_ts() if ts is None else ts
        wk = weekly.week_id(self._db.clock.today()) if week is None else week
        self._conn.execute(
            sql("account", "insert_realized_pnl"),
            (guild_id, user_id, now_ts, wk, kind, amount, 1 if taxable else 0, ref_type, ref_id, ledger_id),
        )

    def ledger(
        self,
        guild_id: int,
        user_id: int,
        delta: int,
        balance_after: int,
        reason: str,
        *,
        kind: str = "",
        counterparty_id: int | None = None,
        ref_id: int | None = None,
        taxable: bool = False,
        record_pnl: bool = True,
    ) -> int:
        now_ts = self._db.now_ts()
        cur = self._conn.execute(
            sql("account", "insert_ledger"),
            (guild_id, user_id, delta, balance_after, reason, now_ts, kind, counterparty_id, ref_id),
        )
        ledger_id = int(cur.lastrowid or 0)
        if record_pnl and delta != 0:
            resolved = fin.resolve_kind(kind, reason)
            if fin.pl_role(resolved) in (fin.PL_REVENUE, fin.PL_EXPENSE):
                self.record_pnl(
                    guild_id,
                    user_id,
                    resolved,
                    delta,
                    taxable=taxable,
                    ref_type="ledger",
                    ref_id=ref_id,
                    ledger_id=ledger_id,
                    ts=now_ts,
                )
        return ledger_id

    def raw_balance(self, guild_id: int, user_id: int) -> int:
        return fetch_scalar(self._conn, sql("account", "select_balance"), (guild_id, user_id))

    def debt(self, guild_id: int, user_id: int) -> int:
        self._debt_hook.accrue_interest(guild_id, user_id)
        v = fetch_scalar(self._conn, sql("account", "select_debt"), (guild_id, user_id))
        return int(v) if v is not None else 0

    def debt_readonly(self, guild_id: int, user_id: int) -> int:
        """トランザクション内で蓄積利息を反映したうえの借金額（口座がなければ 0）。"""
        with self._db.tx():
            self._debt_hook.accrue_interest(guild_id, user_id)
            v = fetch_scalar(self._conn, sql("account", "select_debt"), (guild_id, user_id))
            return int(v) if v is not None else 0

    def after_debt_change(self, guild_id: int, user_id: int, now: float | None = None) -> None:
        self._debt_hook.after_debt_change(guild_id, user_id, now)

    def debt_bank_claim(self, guild_id: int, user_id: int) -> int:
        v = fetch_scalar(self._conn, sql("account", "select_bank_claim"), (guild_id, user_id))
        return int(v) if v is not None else 0

    def set_debt(
        self,
        guild_id: int,
        user_id: int,
        debt: int,
        principal: int | None = None,
        interest_at: float = 0.0,
        *,
        bank_claim: int | None = None,
    ) -> None:
        """借金・元本・利息時計・銀行回収権を設定する（0 以下なら teiai_debts 行を削除する）。"""
        if debt <= 0:
            self._conn.execute(sql("account", "delete_debt"), (guild_id, user_id))
            return
        eff_principal = max(0, debt if principal is None else principal)
        if bank_claim is None:
            self._conn.execute(
                sql("account", "upsert_debt"),
                (guild_id, user_id, debt, eff_principal, interest_at),
            )
            return
        eff_claim = max(0, min(debt, bank_claim))
        self._conn.execute(
            sql("account", "upsert_debt_with_claim"),
            (guild_id, user_id, debt, eff_principal, interest_at, eff_claim),
        )

    def add_debt_principal(self, guild_id: int, user_id: int, amount: int, *, bank_claim: int = 0) -> None:
        """帝愛の借金と元本を amount だけ増やす（既存の利息は元本に組み込まない）。"""
        if amount <= 0:
            return
        claim = max(0, min(amount, bank_claim))
        self._conn.execute(
            sql("account", "add_debt_principal"),
            (guild_id, user_id, amount, amount, claim),
        )

    def pay_debt_from_balance(self, guild_id: int, user_id: int, pay: int) -> int:
        """手元の残高から借金を pay だけ返済し、銀行への実回収額（トイチ収益等）を返す。"""
        if pay <= 0:
            return 0
        to_bank = min(pay, self.debt_bank_claim(guild_id, user_id))
        self._conn.execute(
            sql("account", "pay_balance"),
            (pay, guild_id, user_id),
        )
        self._conn.execute(
            sql("account", "pay_debt"),
            (pay, pay, pay, pay, to_bank, guild_id, user_id),
        )
        self._conn.execute(sql("account", "delete_debt_nonpositive"), (guild_id, user_id))
        return to_bank

    def apply(
        self,
        guild_id: int,
        user_id: int,
        delta: int,
        reason: str,
        income: int = 0,
        *,
        kind: str = "",
        counterparty_id: int | None = None,
        ref_id: int | None = None,
        taxable: bool = False,
        pnl: tuple[str, int, bool, str, int | None] | None = None,
    ) -> int:
        """残高に delta を足す（0 未満にはならない）。実際に変化した量を返す。"""
        before = self.raw_balance(guild_id, user_id)
        after = max(0, before + delta)
        self._conn.execute(sql("account", "set_balance"), (after, guild_id, user_id))
        ledger_id: int | None = None
        if after != before:
            ledger_id = self.ledger(
                guild_id,
                user_id,
                after - before,
                after,
                reason,
                kind=kind,
                counterparty_id=counterparty_id,
                ref_id=ref_id,
                taxable=taxable,
                record_pnl=(pnl is None),
            )
        if pnl is not None:
            pnl_kind, pnl_amount, pnl_taxable, pnl_ref_type, pnl_ref_id = pnl
            self.record_pnl(
                guild_id,
                user_id,
                pnl_kind,
                pnl_amount,
                taxable=pnl_taxable,
                ref_type=pnl_ref_type,
                ref_id=pnl_ref_id,
                ledger_id=ledger_id,
            )
        if delta > 0 and income > 0:
            self._debt_hook.withhold_income(guild_id, user_id, min(income, delta))
        return self.raw_balance(guild_id, user_id) - before

    def reduce_debt(self, guild_id: int, user_id: int, amount: int) -> int:
        """シニア債権（帝愛への借金）を amount だけ減らし、銀行への実回収額を返す（呼び出し側のトランザクション内で使う）。"""
        if amount <= 0:
            return 0
        to_bank = min(amount, self.debt_bank_claim(guild_id, user_id))
        self._conn.execute(
            sql("account", "reduce_debt"),
            (amount, to_bank, guild_id, user_id),
        )
        return to_bank

    def record_wager(self, guild_id: int, user_id: int, amount: int) -> None:
        """賭け金の累計を amount だけ増やす（呼び出し側のトランザクション内で使う）。"""
        if amount <= 0:
            return
        self._conn.execute(
            sql("account", "upsert_wager"),
            (guild_id, user_id, amount),
        )

    def record_game_result(self, guild_id: int, user_id: int, won: int, net: int) -> None:
        """対局結果を記録する（呼び出し側のトランザクション内で使う）。biggest_win には max(0, net) を入れる。"""
        self._conn.execute(
            sql("account", "upsert_game_result"),
            (guild_id, user_id, won, max(0, net)),
        )
