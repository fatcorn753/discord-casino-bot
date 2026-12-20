"""借金のライフサイクル: 利息・後始末・収入からの天引き・非収入の全額充当。

クエリ定義は infra/db/sql/debt/lifecycle.sql にある。
"""

from domain import teiai
from domain.errors import Outcome, fail
from infra.db.sql_loader import sql

from .base import DebtRepo as Base


class DebtRepo(Base):
    # 利息・後始末・天引き（IDebtLifecycleHook / IDebtRepayHook）

    def _auto_seize_on_interest_for(
        self, guild_id: int, user_id: int, new_debt: int, new_since: float, now: float
    ) -> None:
        """利息加算で破産猶予ラインに達したとき、猶予入り前に流動資産を差し押さえて返済する（A-1）。"""
        seized = self._seize_assets_for(guild_id, user_id, new_debt, "強制回収:帝愛の利息超過", now=now)
        if seized > 0:
            cur = self._one(sql("debt/lifecycle", "get_debt_row"), (guild_id, user_id))
            if cur is not None:
                remaining = max(0, cur["debt"] - seized)
                new_principal = min(cur["principal"], remaining)
                to_bank = min(seized, cur["bank_claim"])
                new_claim = max(0, min(remaining, cur["bank_claim"] - to_bank))
                self._account.set_debt(
                    guild_id,
                    user_id,
                    remaining,
                    new_principal,
                    0.0 if remaining == 0 else new_since,
                    bank_claim=new_claim,
                )
                if to_bank > 0:
                    self._debt_recovery(guild_id, to_bank, now)
                self._account.ledger(
                    guild_id,
                    user_id,
                    0,
                    self._account.raw_balance(guild_id, user_id),
                    f"強制回収:帝愛の利息超過（{seized:,}ペリカ）",
                    kind="seizure_memo",
                )
                self._notices.note_for(guild_id, user_id, "debt_auto_seized", seized=seized, debt=remaining)
        self.after_debt_change(guild_id, user_id, now=now)

    def accrue_debt_interest_for(self, guild_id: int, user_id: int, now: float) -> int:
        """帝愛の利息（トイチ）を、借金に加える。加えた額を返す。呼び出し側のトランザクションの中で使う。"""
        row = self._one(sql("debt/lifecycle", "get_debt_with_grace"), (guild_id, user_id))
        if row is None:
            return 0
        debt, since = row["debt"], row["interest_at"]
        if debt <= 0:
            self._account.set_debt(guild_id, user_id, 0)
            return 0
        principal = min(row["principal"], debt) if row["principal"] > 0 else debt
        if not since:
            self._account.set_debt(guild_id, user_id, debt, principal, now)
            return 0
        days = int(max(0.0, now - since) // 86400)
        if days <= 0:
            return 0
        add = teiai.compound_debt_interest(debt, principal, days)
        new_since = since + days * 86400.0
        new_debt = debt + add
        # 差し押さえフック内で debt() が再帰的に呼ばれても days == 0 に収束するよう先に更新する
        self._account.set_debt(
            guild_id,
            user_id,
            new_debt,
            principal,
            new_since,
            bank_claim=row["bank_claim"] + add,
        )
        if add <= 0:
            return 0
        balance = self._account.raw_balance(guild_id, user_id)
        ledger_id = self._account.ledger(
            guild_id,
            user_id,
            0,
            balance,
            f"帝愛の利息（トイチ・日利{teiai.DEBT_RATE_PER_DAY:.0%}の日次複利・{days}日分）+{add:,}",
            kind="debt_interest_memo",
        )
        self._account.record_pnl(
            guild_id,
            user_id,
            "debt_interest",
            -add,
            taxable=False,
            ref_type="debt",
            ledger_id=ledger_id,
        )
        self._notices.note_for(guild_id, user_id, "debt_interest", add=add, rate=teiai.DEBT_RATE_PER_DAY)
        if new_debt >= teiai.GRACE_DEBT and row["grace_until"] is None:
            self._auto_seize_on_interest_for(guild_id, user_id, new_debt, new_since, now)
        return add

    def accrue_all_debt_interest(self, now: float) -> int:
        """このサーバーのすべての債務者に帝愛の利息（トイチ）を反映する。加えた利息の合計を返す。"""
        total = 0
        with self._db.tx():
            gid = self._g()
            uids = [r["user_id"] for r in self._all(sql("debt/lifecycle", "list_debtors"), (gid,))]
            for uid in uids:
                total += self.accrue_debt_interest_for(gid, uid, now)
        return total

    def accrue_interest(self, guild_id: int, user_id: int, now: float | None = None) -> int:
        return self.accrue_debt_interest_for(guild_id, user_id, self._now() if now is None else now)

    def _katagi_effective_start_for(self, guild_id: int, user_id: int, now: float) -> float | None:
        """カタギ時間減算の起算時刻を返す。借金中・延滞中・破産者（未完済）なら None、BL 中なら BL 終了時刻（未来）。"""
        if self._account.debt_readonly(guild_id, user_id) > 0 or self._loans.has_overdue_for(guild_id, user_id):
            return None
        row = self._one(sql("debt/base", "get_bankruptcy_row"), (guild_id, user_id))
        if row is not None and row["bankrupt_at"] is not None:
            if row["blacklist_until"] is None:
                return None
            return max(now, float(row["blacklist_until"]))
        return now

    def _compute_escape_recovery_for(
        self, guild_id: int, user_id: int, now: float
    ) -> tuple[float, float, float | None]:
        """現在の (recovery_left, unlock_at, next_katagi_since) を算出する（読み取り専用）。"""
        row = self._one(sql("debt/escape", "get_escape_row"), (guild_id, user_id))
        if row is None:
            return 0.0, 0.0, None
        recovery_left = float(row["recovery_left"] or 0.0)
        unlock_at = float(row["unlock_at"] or 0.0)
        katagi_since = row["katagi_since"]
        if recovery_left <= 0.0:
            return 0.0, 0.0, None
        if katagi_since is not None and now > float(katagi_since):
            recovery_left = max(0.0, recovery_left - (now - float(katagi_since)))
        if recovery_left <= 0.0:
            return 0.0, 0.0, None
        return recovery_left, unlock_at, self._katagi_effective_start_for(guild_id, user_id, now)

    def _sync_escape_recovery_for(self, guild_id: int, user_id: int, now: float) -> tuple[float, float]:
        """カタギ経過時間を残存回復タイマーへ遅延反映して永続化する（#422）。"""
        row = self._one(sql("debt/escape", "get_escape_row"), (guild_id, user_id))
        if row is None:
            return 0.0, 0.0
        recovery_left, unlock_at, next_since = self._compute_escape_recovery_for(guild_id, user_id, now)
        self._conn.execute(
            sql("debt/escape", "update_escape_recovery"),
            (recovery_left, unlock_at, next_since, guild_id, user_id),
        )
        return recovery_left, unlock_at

    def after_debt_change(self, guild_id: int, user_id: int, now: float | None = None) -> None:
        """借金が増減したあとの後始末。破産猶予の出入りを直し、破産者が完済したら、そこから BLACKLIST_DAYS 日が始まる。"""
        ts = self._now() if now is None else now
        self._bank.grace_update_for(guild_id, user_id, ts)
        debt = self._scalar(sql("debt/lifecycle", "select_debt"), (guild_id, user_id))
        if debt is None or debt <= 0:
            self._conn.execute(
                sql("debt/lifecycle", "set_blacklist_until"),
                (ts + teiai.BLACKLIST_DAYS * 86400, guild_id, user_id),
            )
        self._sync_escape_recovery_for(guild_id, user_id, ts)

    def bribe_clear_blacklist_for(self, guild_id: int, user_id: int, now: float) -> Outcome[int]:
        """完済済みのブラックリスト期間中、帝愛へ賄賂を払って名簿から一括揉み消しする。払った額を返す。"""
        with self._db.tx():
            debt = self._account.debt_readonly(guild_id, user_id)
            if debt > 0:
                return False, fail("bribe_has_debt", debt=debt)
            row = self._one(sql("debt/base", "get_bankruptcy_row"), (guild_id, user_id))
            if row is None or row["bankrupt_at"] is None or row["blacklist_until"] is None:
                return False, fail("bribe_not_blacklisted")
            until = float(row["blacklist_until"])
            if now >= until:
                return False, fail("bribe_not_blacklisted")
            cost = teiai.blacklist_bribe_cost(until - now)
            bal = self._account.raw_balance(guild_id, user_id)
            if bal < cost:
                return False, fail("insufficient_balance_need", need=cost, balance=bal)
            self._account.apply(
                guild_id,
                user_id,
                -cost,
                "帝愛への賄賂（ブラックリスト揉み消し）",
                kind="teiai_bribe",
            )
            self._debt_recovery(guild_id, cost, now)
            self._conn.execute(sql("debt/base", "delete_bankruptcy"), (guild_id, user_id))
            self._sync_escape_recovery_for(guild_id, user_id, now)
            return True, cost

    def bribe_clear_blacklist(self, user_id: int, now: float | None = None) -> Outcome[int]:
        return self.bribe_clear_blacklist_for(self._g(), user_id, self._now() if now is None else now)

    def withhold_income(self, guild_id: int, user_id: int, income: int) -> int:
        """収入 income の REPAY_RATE を、借金の返済へ天引きする。先に帝愛、残りを延滞中の貸付へ。天引きした合計を返す。"""
        amount = teiai.withhold(income)
        if amount <= 0:
            return 0
        pay = min(self._account.debt(guild_id, user_id), amount, self._account.raw_balance(guild_id, user_id))
        if pay > 0:
            to_bank = self._account.pay_debt_from_balance(guild_id, user_id, pay)
            if to_bank > 0:
                self._debt_recovery(guild_id, to_bank, self._now())
            self._account.ledger(
                guild_id,
                user_id,
                -pay,
                self._account.raw_balance(guild_id, user_id),
                "帝愛への返済（収入から天引き）",
                kind="debt_withhold",
            )
            self.after_debt_change(guild_id, user_id)
        return pay + self._loans.collect_overdue_for(guild_id, user_id, amount - pay)

    def repay_all_of_for(self, guild_id: int, user_id: int, amount: int, label: str) -> int:
        """入ってきた amount（元本など、収入ではないお金）を、借金があれば全額、返済に充てる。返済した合計を返す。"""
        pay = min(self._account.debt(guild_id, user_id), amount, self._account.raw_balance(guild_id, user_id))
        if pay > 0:
            to_bank = self._account.pay_debt_from_balance(guild_id, user_id, pay)
            if to_bank > 0:
                self._debt_recovery(guild_id, to_bank, self._now())
            self._account.ledger(
                guild_id, user_id, -pay, self._account.raw_balance(guild_id, user_id), label, kind="debt_repay"
            )
            self.after_debt_change(guild_id, user_id)
        return pay + self._loans.collect_overdue_for(
            guild_id, user_id, min(amount - pay, self._account.raw_balance(guild_id, user_id))
        )
