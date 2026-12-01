"""借金の発生と種銭: 強制執行・貸付・信用枠の判定。"""

from domain import teiai
from domain.errors import Outcome, fail

from .lifecycle import DebtRepo as Base


class DebtRepo(Base):
    # 強制執行と、借金の発生（IDebtOps）

    def _seed_blocked_for(self, guild_id: int, user_id: int, now: float) -> str | None:
        """帝愛が種銭を貸さない理由のコード（貸せるなら None）。借りるボタン・デイリー補充・借金発生時の自動貸付で共通。"""
        if self.status_for(guild_id, user_id, now) == teiai.BANKRUPT:
            return "seed_bankrupt_blocked"
        if self.loan_blacklisted_for(guild_id, user_id, now):
            return "seed_blacklisted"
        if self._bank.grace_until_for(guild_id, user_id) is not None:
            return "seed_grace_blocked"
        if self._account.debt(guild_id, user_id) >= teiai.SEED_MAX_DEBT:
            return "seed_debt_limit"  # 猶予（GRACE_DEBT）より手前で止める。種銭の反復借入による増殖を防ぐ
        return None

    def seed_for(self, guild_id: int, user_id: int, amount: int) -> None:
        """帝愛が種銭を貸し付ける。手元に入り、同じ額が借金に加わる（天引きの対象にはならない）。"""
        if self.loan_blacklisted_for(guild_id, user_id, self._now()):
            return
        self._account.apply(guild_id, user_id, amount, "帝愛の種銭貸付", kind="seed_loan")
        self._account.add_debt_principal(guild_id, user_id, amount)
        self._bank.grace_update_for(guild_id, user_id, self._now())
        self._notices.note_for(guild_id, user_id, "seed_loan", amount=amount)

    def borrow_seed_for(self, guild_id: int, user_id: int) -> Outcome[int]:
        """（いつでも）手元が種銭の枠に満たなければ、枠まで帝愛から借りる。(成功か, 理由か借りた額)。"""
        with self._db.tx():
            self._account.ensure(guild_id, user_id)
            now = self._now()
            blocked = self._seed_blocked_for(guild_id, user_id, now)
            if blocked:
                return False, fail(blocked, limit=teiai.SEED_MAX_DEBT)
            short = teiai.SEED - self._account.raw_balance(guild_id, user_id)
            if short <= 0:
                return False, fail("seed_not_needed", seed=teiai.SEED)
            self.seed_for(guild_id, user_id, short)
            return True, short

    def borrow_seed(self, user_id: int) -> Outcome[int]:
        return self.borrow_seed_for(self._g(), user_id)

    def can_borrow_for_bet_for(self, guild_id: int, user_id: int, need: int) -> Outcome[str]:
        """手元が足りない need を、帝愛の信用で借りて賭けられるか。(可否, Failure | "")。"""
        with self._lock:
            if need <= 0:
                return True, ""
            now = self._now()
            if self.status_for(guild_id, user_id, now) == teiai.BANKRUPT:
                return False, fail("credit_bankrupt_blocked")
            if self.loan_blacklisted_for(guild_id, user_id, now):
                return False, fail("credit_blacklisted")
            if self._bank.grace_until_for(guild_id, user_id) is not None:
                return False, fail("credit_grace_blocked")
            if self._account.debt(guild_id, user_id) >= teiai.SEED_MAX_DEBT:
                return False, fail("credit_debt_limit", limit=teiai.SEED_MAX_DEBT)
            if need > teiai.SEED:
                return False, fail("credit_limit_exceeded", seed=teiai.SEED, need=need)
            return True, ""

    def can_borrow_for_bet(self, user_id: int, need: int) -> Outcome[str]:
        return self.can_borrow_for_bet_for(self._g(), user_id, need)

    def _seed_if_empty_for(self, guild_id: int, user_id: int) -> int:
        if self._seed_blocked_for(guild_id, user_id, self._now()):
            return 0
        if self._account.debt(guild_id, user_id) > 0 and self._account.raw_balance(guild_id, user_id) == 0:
            self.seed_for(guild_id, user_id, teiai.SEED)
            return teiai.SEED
        return 0

    def topup_seed_for(self, guild_id: int, user_id: int) -> int:
        if self._seed_blocked_for(guild_id, user_id, self._now()):
            return 0
        short = teiai.SEED - self._account.raw_balance(guild_id, user_id)
        if self._account.debt(guild_id, user_id) > 0 and short > 0:
            self.seed_for(guild_id, user_id, short)
            return short
        return 0

    def owe_for(self, guild_id: int, user_id: int, shortfall: int, reason: str, *, bank_claim: int = 0) -> int:
        """払えなかった shortfall を、強制執行したうえで、残りを帝愛の借金にする。借金に加えた額を返す。"""
        if shortfall <= 0:
            return 0
        now = self._now()
        covered = self._seize_assets_for(guild_id, user_id, shortfall, f"強制執行:{reason}", now=now)
        if bank_claim > 0 and covered > 0:
            recovered_now = min(bank_claim, covered)
            self._debt_recovery(guild_id, recovered_now, now)
            bank_claim -= recovered_now
        need = shortfall - covered
        if need <= 0:
            return 0
        need -= self._bank.cds_cover_self_for(guild_id, user_id, need, now)
        if need <= 0:
            return 0
        self._account.add_debt_principal(guild_id, user_id, need, bank_claim=min(need, bank_claim))
        self._account.ledger(
            guild_id,
            user_id,
            0,
            self._account.raw_balance(guild_id, user_id),
            f"借金:{reason}（{need:,}ペリカ）",
            kind="debt_incurrence_memo",
        )
        self._bank.grace_update_for(guild_id, user_id, now)  # 猶予入りの判定を先に。猶予中・大借金には種銭を貸さない
        self._seed_if_empty_for(guild_id, user_id)
        return need
