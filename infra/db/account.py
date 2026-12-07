"""台帳・口座残高プリミティブ（全リポジトリがコンポジションで共有する口座台帳）。

クエリ定義は infra/db/sql/account.sql にある。
"""

from domain import economy_throttle
from domain.ports.bridges import IDebtLifecycleHook, NoOpDebtLifecycleHook
from domain.types import INITIAL_BALANCE
from infra import catalogs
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
    ) -> None:
        self._conn.execute(
            sql("account", "insert_ledger"),
            (guild_id, user_id, delta, balance_after, reason, self._db.now_ts(), kind, counterparty_id, ref_id),
        )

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

    def after_debt_change(self, guild_id: int, user_id: int) -> None:
        self._debt_hook.after_debt_change(guild_id, user_id)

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
    ) -> int:
        """残高に delta を足す（0 未満にはならない）。実際に変化した量を返す。"""
        before = self.raw_balance(guild_id, user_id)
        after = max(0, before + delta)
        self._conn.execute(sql("account", "set_balance"), (after, guild_id, user_id))
        if after != before:
            self.ledger(
                guild_id,
                user_id,
                after - before,
                after,
                reason,
                kind=kind,
                counterparty_id=counterparty_id,
                ref_id=ref_id,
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

    # ------------------------------------------------------------------ #
    # 景気連動の入口（読み取りだけ。呼び出し側のトランザクション内で使う） #
    # ------------------------------------------------------------------ #
    def throttle_multiplier(self, guild_id: int) -> float:
        """いまの入口の倍率 g。入口を払うたびに、その場で M（現金＋帝愛の預金＋会社の資金）を数える。"""
        cfg = catalogs.economy().throttle
        total = sum(
            int(fetch_scalar(self._conn, sql("account", q), (guild_id,)))
            for q in ("select_money_cash", "select_money_deposits", "select_money_company_funds")
        )
        since = self._db.now_ts() - cfg.active_days * 86400
        active = int(fetch_scalar(self._conn, sql("account", "select_active_users"), (guild_id, since)))
        target = economy_throttle.money_target(cfg.per_capita_target, active)
        return economy_throttle.multiplier(total, target, cfg.floor)

    def throttle(self, guild_id: int, amount: int) -> int:
        """入口の額 amount に、いまの倍率 g をかけた額（切り捨て、もとが 1 以上なら最低 1）。"""
        if amount <= 0:
            return amount
        return economy_throttle.throttled(amount, self.throttle_multiplier(guild_id))
