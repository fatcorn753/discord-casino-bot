"""借金の発生と種銭: 強制執行・貸付・信用枠の判定。"""

from domain import teiai
from domain.errors import Outcome, fail

from .lifecycle import DebtRepo as Base


class DebtRepo(Base):
    # 強制執行と、借金の発生（IDebtOps）

    def seed_for(self, guild_id: int, user_id: int, amount: int) -> None:
        """帝愛が種銭を貸し付ける。手元に入り、同じ額が借金に加わる（天引きの対象にはならない）。"""
        if self.loan_blacklisted_for(guild_id, user_id, self._now()):
            return
        self._account.apply(guild_id, user_id, amount, "帝愛の種銭貸付")
        self._account.add_debt_principal(guild_id, user_id, amount)
        self._bank.grace_update_for(guild_id, user_id, self._now())
        self._notices.note_for(guild_id, user_id, "seed_loan", amount=amount)

    def borrow_seed_for(self, guild_id: int, user_id: int) -> Outcome[int]:
        """（いつでも）手元が種銭の枠に満たなければ、破産猶予未満の範囲で枠まで帝愛から借りる。(成功か, 理由か借りた額)。"""
        with self._db.tx():
            self._account.ensure(guild_id, user_id)
            now = self._now()
            if self.status_for(guild_id, user_id, now) == teiai.BANKRUPT:
                return False, fail("seed_bankrupt_blocked")
            if self.loan_blacklisted_for(guild_id, user_id, now):
                return False, fail("seed_blacklisted")
            debt = self._account.debt(guild_id, user_id)
            if self._bank.grace_until_for(guild_id, user_id) is not None or debt >= teiai.GRACE_DEBT:
                return False, fail("seed_grace_blocked")
            short = teiai.SEED - self._account.raw_balance(guild_id, user_id)
            if short <= 0:
                return False, fail("seed_not_needed", seed=teiai.SEED)
            if self._seed_asset_check(guild_id, user_id):
                return False, fail("seed_assets_held")
            room = teiai.GRACE_DEBT - 1 - debt
            if room <= 0:
                return False, fail("seed_debt_limit", limit=teiai.GRACE_DEBT)
            amount = min(short, room)
            self.seed_for(guild_id, user_id, amount)
            return True, amount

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
            if (
                self._bank.grace_until_for(guild_id, user_id) is not None
                or self._account.debt_readonly(guild_id, user_id) >= teiai.GRACE_DEBT
            ):
                return False, fail("credit_grace_blocked")
            if need > teiai.SEED:
                return False, fail("credit_limit_exceeded", seed=teiai.SEED, need=need)
            return True, ""

    def can_borrow_for_bet(self, user_id: int, need: int) -> Outcome[str]:
        return self.can_borrow_for_bet_for(self._g(), user_id, need)

    def _auto_seed_debt(self, guild_id: int, user_id: int, now: float) -> int | None:
        """自動種銭貸付の対象となる借金額を返す（破産者・ブラックリスト・猶予中・大借金・資産保有中・無借金なら None）。"""
        if self.status_for(guild_id, user_id, now) == teiai.BANKRUPT:
            return None
        if self.loan_blacklisted_for(guild_id, user_id, now):
            return None
        if self._bank.grace_until_for(guild_id, user_id) is not None:
            return None
        debt = self._account.debt(guild_id, user_id)
        if debt <= 0 or debt >= teiai.GRACE_DEBT:
            return None
        if self._seed_asset_check(guild_id, user_id):
            return None
        return debt

    def _seed_if_empty_for(self, guild_id: int, user_id: int) -> int:
        debt = self._auto_seed_debt(guild_id, user_id, self._now())
        if debt is None:
            return 0
        if self._account.raw_balance(guild_id, user_id) != 0:
            return 0
        amount = min(teiai.SEED, teiai.GRACE_DEBT - 1 - debt)  # 猶予ライン（GRACE_DEBT）は超えさせない
        if amount <= 0:
            return 0
        self.seed_for(guild_id, user_id, amount)
        return amount

    def topup_seed_for(self, guild_id: int, user_id: int) -> int:
        debt = self._auto_seed_debt(guild_id, user_id, self._now())
        if debt is None:
            return 0
        short = teiai.SEED - self._account.raw_balance(guild_id, user_id)
        amount = min(short, teiai.GRACE_DEBT - 1 - debt)
        if amount <= 0:
            return 0
        self.seed_for(guild_id, user_id, amount)
        return amount

    def owe_for(self, guild_id: int, user_id: int, shortfall: int, reason: str) -> int:
        """払えなかった shortfall を、強制執行したうえで、残りを帝愛の借金にする。借金に加えた額を返す。"""
        if shortfall <= 0:
            return 0
        need = shortfall - self._seize_assets_for(guild_id, user_id, shortfall, f"強制執行:{reason}")
        if need <= 0:
            return 0
        need -= self._bank.cds_cover_self_for(guild_id, user_id, need, self._now())
        if need <= 0:
            return 0
        self._account.add_debt_principal(guild_id, user_id, need)
        self._account.ledger(
            guild_id, user_id, 0, self._account.raw_balance(guild_id, user_id), f"借金:{reason}（{need:,}ペリカ）"
        )
        self._bank.grace_update_for(guild_id, user_id, self._now())
        self._seed_if_empty_for(guild_id, user_id)
        return need
