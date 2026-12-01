"""帝愛信託の預金: 2層残高の読み取り・利率決定・100%現金預入・LIFO+HJBスイング引出・強制差し押さえ。"""

import math

from domain import rates, teiai, yield_curve
from domain.errors import Outcome, fail
from domain.ports.contracts import TrustAccountStatus, TrustWithdrawPreview

from .thermostat import BankRepo as Base


class BankRepo(Base):
    def _deposits_for(self, guild_id: int) -> list[tuple[int, int]]:
        return [
            (r["user_id"], r["amount"])
            for r in self._all(
                "SELECT user_id, amount FROM teiai_deposits WHERE guild_id=? AND amount>0 ORDER BY user_id",
                (guild_id,),
            )
        ]

    def _deposit_layers_for(self, guild_id: int) -> tuple[int, float, float]:
        """(信託総額, 未熟成合計 D_new, コア合計 D_core) を返す。"""
        row = self._one(
            "SELECT COALESCE(SUM(amount), 0) AS total, COALESCE(SUM(unseasoned_amount), 0) AS unseasoned "
            "FROM teiai_deposits WHERE guild_id=? AND amount>0",
            (guild_id,),
        )
        if row is None:
            return 0, 0.0, 0.0
        total = int(row["total"])
        unseasoned = min(float(total), max(0.0, float(row["unseasoned"])))
        core = max(0.0, float(total) - unseasoned)
        return total, unseasoned, core

    def _user_trust_balance_for(self, guild_id: int, user_id: int) -> tuple[int, yield_curve.TrustBalance]:
        row = self._one(
            "SELECT amount, unseasoned_amount FROM teiai_deposits WHERE guild_id=? AND user_id=?",
            (guild_id, user_id),
        )
        if row is None or row["amount"] <= 0:
            return 0, yield_curve.TrustBalance(unseasoned=0.0, core=0.0)
        total = int(row["amount"])
        unseasoned = min(float(total), max(0.0, float(row["unseasoned_amount"])))
        core = max(0.0, float(total) - unseasoned)
        return total, yield_curve.TrustBalance(unseasoned=unseasoned, core=core)

    def deposit_of_for(self, guild_id: int, user_id: int) -> int:
        with self._lock:
            v = self._scalar("SELECT amount FROM teiai_deposits WHERE guild_id=? AND user_id=?", (guild_id, user_id))
            return v if v is not None else 0

    def deposit_of(self, user_id: int) -> int:
        return self.deposit_of_for(self._g(), user_id)

    def bank_values(self) -> dict[int, int]:
        """{ユーザーID: 帝愛への預金額}（このサーバー。ランキングの総資産に含める）。"""
        with self._lock:
            return dict(self._deposits_for(self._g()))

    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        with self._lock:
            for uid, amt in self._deposits_for(guild_id):
                totals[uid] = totals.get(uid, 0) + amt

    def trust_rate_per_day_for(self, guild_id: int, now: float) -> float:
        """帝愛信託の利率 r_trust = 外生短期金利 r_t + 上乗せ（1日あたり。連続複利）。"""
        return self.risk_free_per_day_for(guild_id, now) + self.trust_premium_for(guild_id)

    def trust_premium_for(self, guild_id: int) -> float:
        """信託の上乗せ金利。共済の動議で決まっていればその値、なければ設定の既定値（#34）。"""
        row = self._one("SELECT premium FROM teiai_trust WHERE guild_id=?", (guild_id,))
        if row is None or row["premium"] is None:
            return teiai.TRUST_PREMIUM_PER_DAY
        return row["premium"]

    def set_trust_premium_for(self, guild_id: int, premium: float | None, now: float) -> None:
        """共済の動議で決まった信託の上乗せ金利を保存する。"""
        self.bank_sync_for(guild_id, now)
        self._conn.execute(
            "INSERT INTO teiai_trust (guild_id, premium) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET premium=excluded.premium",
            (guild_id, premium),
        )

    def _quote_withdraw_locked_for(
        self, guild_id: int, user_id: int, amount: int | None, cash: float, now: float
    ) -> tuple[int, yield_curve.TrustBalance, yield_curve.TrustWithdrawalQuote, int, int]:
        have, bal = self._user_trust_balance_for(guild_id, user_id)
        if have <= 0:
            empty = yield_curve.TrustWithdrawalQuote(0.0, 0.0, 0.0, 0.0, 0.0)
            return 0, bal, empty, 0, 0
        want = have if amount is None else amount
        surplus = self._excess_reserve_from_cash_for(guild_id, cash, now)
        quote = yield_curve.trust_withdraw_payout(rates.LIQ_PARAMS, surplus, bal, float(want))
        payout = min(want, max(0, int(math.floor(quote.payout + 1e-9))))
        exit_fee = max(0, want - payout)
        return want, bal, quote, payout, exit_fee

    def trust_account_status(self, user_id: int, now: float) -> TrustAccountStatus:
        """個人の 2 層信託残高（未熟成・コア）と全額解約見込を返す。"""
        with self._db.tx():
            gid = self._g()
            state = self.bank_sync_for(gid, now)
            have, bal, _quote, payout, exit_fee = self._quote_withdraw_locked_for(
                gid, user_id, None, state["cash"], now
            )
            return {
                "total": have,
                "core": bal.core,
                "unseasoned": bal.unseasoned,
                "full_payout": payout,
                "full_exit_fee": exit_fee,
            }

    def trust_withdraw_quote(self, user_id: int, amount: int | None, now: float) -> TrustWithdrawPreview:
        """指定額（None は全額）を引き出す際の見積り（信託財産留保額を含む）を返す。"""
        with self._db.tx():
            gid = self._g()
            state = self.bank_sync_for(gid, now)
            want, _bal, quote, payout, exit_fee = self._quote_withdraw_locked_for(
                gid, user_id, amount, state["cash"], now
            )
            return {
                "amount": want,
                "from_unseasoned": quote.from_unseasoned,
                "from_core": quote.from_core,
                "payout": payout,
                "exit_fee": exit_fee,
            }

    # 預金

    def bank_deposit(self, user_id: int, amount: int, now: float) -> Outcome[int]:
        """帝愛信託へ 100% 現金で預け入れ、未熟成枠 $D_{\\mathrm{new}}$ へ積む（#142）。"""
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if self._status_reader.status_for(gid, user_id, now) != teiai.KATAGI:
                return False, fail("bank_katagi_only")
            if amount < teiai.BANK_MIN_DEPOSIT:
                return False, fail("bank_min_deposit", min_deposit=teiai.BANK_MIN_DEPOSIT)
            bal = self._account.raw_balance(gid, user_id)
            if bal < amount:
                return False, fail("insufficient_balance", balance=bal)
            state = self.bank_sync_for(gid, now)
            self._account.apply(gid, user_id, -amount, "帝愛への預金", kind="trust_deposit")
            self._conn.execute(
                "INSERT INTO teiai_deposits (guild_id, user_id, amount, unseasoned_amount, seasoned_ts) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(guild_id, user_id) DO UPDATE SET "
                "amount=amount+excluded.amount, "
                "unseasoned_amount=unseasoned_amount+excluded.unseasoned_amount, "
                "seasoned_ts=excluded.seasoned_ts",
                (gid, user_id, amount, float(amount), now),
            )
            self.bank_set_for(gid, state["cash"] + float(amount), state["loaned"])
            return True, self.deposit_of_for(gid, user_id)

    def bank_withdraw(self, user_id: int, amount: int | None = None, now: float | None = None) -> Outcome[int]:
        """LIFO＋HJB スイングプライシングで引き出す（amount が None なら全額）。(成功か, 理由か受取額) を返す。"""
        now = self._now() if now is None else now
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            state = self.bank_sync_for(gid, now)
            have = self.deposit_of_for(gid, user_id)
            if have <= 0:
                return False, fail("bank_no_deposit")
            want = have if amount is None else amount
            if want <= 0 or want > have:
                return False, fail("bank_withdraw_range", max_amount=have)
            _, bal, quote, payout, exit_fee = self._quote_withdraw_locked_for(gid, user_id, want, state["cash"], now)
            available = int(state["cash"] - self.bank_locks_for(gid, now))
            if available <= 0:
                return False, fail("bank_frozen")
            if payout > available:
                return False, fail("bank_available_limit", available=available)
            new_amount = have - want
            new_unseasoned = 0.0 if new_amount <= 0 else max(0.0, bal.unseasoned - quote.from_unseasoned)
            self._conn.execute(
                "UPDATE teiai_deposits SET amount=?, unseasoned_amount=?, seasoned_ts=? WHERE guild_id=? AND user_id=?",
                (new_amount, min(float(new_amount), new_unseasoned), now, gid, user_id),
            )
            self.bank_set_for(gid, state["cash"] - float(payout), state["loaned"])
            reason = (
                f"帝愛からの引き出し（信託財産留保額 {exit_fee:,}ペリカ）" if exit_fee > 0 else "帝愛からの引き出し"
            )
            self._account.apply(gid, user_id, payout, reason, kind="trust_withdraw")
            return True, payout

    def deposit_take_for(self, guild_id: int, user_id: int, need: int, now: float) -> int:
        """強制執行・破産のとき、預金から need まで差し押さえる（LIFO で未熟成枠優先。手元には入れない）。"""
        state = self.bank_sync_for(guild_id, now)
        have, bal = self._user_trust_balance_for(guild_id, user_id)
        take = min(have, need)
        if take <= 0:
            return 0
        new_amount = have - take
        from_unseasoned = min(float(take), bal.unseasoned)
        new_unseasoned = 0.0 if new_amount <= 0 else max(0.0, bal.unseasoned - from_unseasoned)
        self._conn.execute(
            "UPDATE teiai_deposits SET amount=?, unseasoned_amount=?, seasoned_ts=? WHERE guild_id=? AND user_id=?",
            (new_amount, min(float(new_amount), new_unseasoned), now, guild_id, user_id),
        )
        self.bank_set_for(guild_id, max(0.0, state["cash"] - take), state["loaned"])
        return take
