"""台帳・借金ライフサイクル・返済のブリッジ契約。

住み分け:
- 単一メソッドの純粋コールバック契約（DebtRepayHook）は `Callable` 型エイリアス＋ `noop_*` 関数で表す。
- 複数メソッド・不変条件を持つ契約（IDebtLifecycleHook / IStatusReader / IDebtOps）は名目的基底クラスのまま維持する。
"""

from collections.abc import Callable

from domain.errors import Outcome, fail

# 単一コールバック契約（Callable 型エイリアス）: (guild_id, user_id, amount, label) -> 充当額
DebtRepayHook = Callable[[int, int, int, str], int]
# (guild_id, amount, now) -> None（借金の返済・トイチ回収を銀行の現金へ渡す）
DebtRecoverySink = Callable[[int, int, float], None]


def noop_debt_repay_hook(guild_id: int, user_id: int, amount: int, label: str) -> int:
    """返済フック未接続時に 0 充当を返す LSP 準拠の既定動作。"""
    return 0


def noop_debt_recovery_sink(guild_id: int, amount: int, now: float) -> None:
    """借金回収シンク未接続時に何もしない LSP 準拠の既定動作。"""
    return None


class IDebtLifecycleHook:
    """台帳更新に連動する借金利息・天引き・猶予更新のブリッジ契約。"""

    def accrue_interest(self, guild_id: int, user_id: int, now: float | None = None) -> int:
        raise NotImplementedError

    def after_debt_change(self, guild_id: int, user_id: int, now: float | None = None) -> None:
        raise NotImplementedError

    def withhold_income(self, guild_id: int, user_id: int, income: int) -> int:
        raise NotImplementedError


class NoOpDebtLifecycleHook(IDebtLifecycleHook):
    """借金フック未接続時に安全に何もしない LSP 準拠実装。"""

    def accrue_interest(self, guild_id: int, user_id: int, now: float | None = None) -> int:
        return 0

    def after_debt_change(self, guild_id: int, user_id: int, now: float | None = None) -> None:
        return None

    def withhold_income(self, guild_id: int, user_id: int, income: int) -> int:
        return 0


class IStatusReader:
    """ユーザーの借金・身分・ブラックリスト状態の読み取り契約。"""

    def status_for(self, guild_id: int, user_id: int, now: float) -> str:
        raise NotImplementedError

    def debt_for(self, guild_id: int, user_id: int) -> int:
        raise NotImplementedError

    def loan_blacklisted_for(self, guild_id: int, user_id: int, now: float) -> bool:
        raise NotImplementedError


class NoOpStatusReader(IStatusReader):
    """身分契約未接続時の安全デフォルト（カタギ・借金 0・制限なし）。"""

    def status_for(self, guild_id: int, user_id: int, now: float) -> str:
        return "katagi"

    def debt_for(self, guild_id: int, user_id: int) -> int:
        return 0

    def loan_blacklisted_for(self, guild_id: int, user_id: int, now: float) -> bool:
        return False


class IDebtOps:
    """信用取引・クイズ・預かり金・ウォレットが利用する借金・種銭操作契約。"""

    def borrow_seed_for(self, guild_id: int, user_id: int) -> Outcome[int]:
        raise NotImplementedError

    def can_borrow_for_bet_for(self, guild_id: int, user_id: int, need: int) -> Outcome[str]:
        raise NotImplementedError

    def seed_for(self, guild_id: int, user_id: int, amount: int) -> None:
        raise NotImplementedError

    def topup_seed_for(self, guild_id: int, user_id: int) -> int:
        raise NotImplementedError

    def owe_for(self, guild_id: int, user_id: int, shortfall: int, reason: str, *, bank_claim: int = 0) -> int:
        raise NotImplementedError

    def accrue_debt_interest_for(self, guild_id: int, user_id: int, now: float) -> int:
        raise NotImplementedError


class NoOpDebtOps(IDebtOps):
    """借金操作契約未接続時の LSP 準拠 Null 実装。"""

    def borrow_seed_for(self, guild_id: int, user_id: int) -> Outcome[int]:
        return False, fail("unavailable")

    def can_borrow_for_bet_for(self, guild_id: int, user_id: int, need: int) -> Outcome[str]:
        return False, fail("unavailable")

    def seed_for(self, guild_id: int, user_id: int, amount: int) -> None:
        return None

    def topup_seed_for(self, guild_id: int, user_id: int) -> int:
        return 0

    def owe_for(self, guild_id: int, user_id: int, shortfall: int, reason: str, *, bank_claim: int = 0) -> int:
        return 0

    def accrue_debt_interest_for(self, guild_id: int, user_id: int, now: float) -> int:
        return 0
