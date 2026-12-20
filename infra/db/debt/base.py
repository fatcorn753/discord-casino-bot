"""帝愛ファイナンスリポジトリの基礎部分: コンストラクタと身分・借金の読み取り。

クエリ定義は infra/db/sql/debt/base.sql にある。
"""

from domain import teiai
from domain.ports.bridges import (
    AdjustedWealthReader,
    AssetSeizureStep,
    BankruptPrepHook,
    DebtRecoverySink,
    IBankCdsBridge,
    INoticeSink,
    IOverdueLoanCollector,
    LiquidationStep,
    NoOpBankCdsBridge,
    NoOpNoticeSink,
    NoOpOverdueLoanCollector,
    SeizureValueStep,
    noop_adjusted_wealth_reader,
    noop_asset_seizure_step,
    noop_bankrupt_prep_hook,
    noop_debt_recovery_sink,
    noop_liquidation_step,
    noop_seizure_value_step,
)
from domain.ports.repos import IDebtRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo
from infra.db.sql_loader import sql


def _take_cash(account: AccountCore, guild_id: int, user_id: int, need: int, reason: str) -> int:
    """手元の現金から need まで差し押さえる。取れた額を返す。"""
    take = min(account.raw_balance(guild_id, user_id), need)
    if take > 0:
        account.apply(guild_id, user_id, -take, reason, kind="seizure_cash")
    return take


class DebtRepo(ScopedRepo, IDebtRepo):
    """借金・強制執行・種銭・身分・自己破産。"""

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        notices: INoticeSink | None = None,
        bank: IBankCdsBridge | None = None,
        loans: IOverdueLoanCollector | None = None,
        *,
        debt_recovery: DebtRecoverySink | None = None,
        seizure_step: AssetSeizureStep | None = None,
        liquidation_step: LiquidationStep | None = None,
        seizure_value_step: SeizureValueStep | None = None,
        bankrupt_prep_hook: BankruptPrepHook | None = None,
        adjusted_wealth_reader: AdjustedWealthReader | None = None,
        guild_id: int = 0,
        strict: bool = False,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._notices: INoticeSink = notices or NoOpNoticeSink()
        self._bank: IBankCdsBridge = bank or NoOpBankCdsBridge()
        self._loans: IOverdueLoanCollector = loans or NoOpOverdueLoanCollector()
        self._debt_recovery: DebtRecoverySink = debt_recovery or noop_debt_recovery_sink
        self._seizure_step: AssetSeizureStep = seizure_step or noop_asset_seizure_step
        self._liquidation_step: LiquidationStep = liquidation_step or noop_liquidation_step
        self._seizure_value_step: SeizureValueStep = seizure_value_step or noop_seizure_value_step
        self._bankrupt_prep_hook: BankruptPrepHook = bankrupt_prep_hook or noop_bankrupt_prep_hook
        self._adjusted_wealth_reader: AdjustedWealthReader = (
            adjusted_wealth_reader if adjusted_wealth_reader is not None else noop_adjusted_wealth_reader
        )

    def seed_max_debt_for(self, guild_id: int, user_id: int, now: float) -> int:
        """その人の種銭・信用借入の貸付後借金上限（基礎上限 + 調整済み純資産による担保余力）。"""
        return teiai.seed_max_debt(self._adjusted_wealth_reader(guild_id, user_id, now))

    # 身分・読み取り契約（IStatusReader）

    def status_for(self, guild_id: int, user_id: int, now: float) -> str:
        """身分。読み取り専用で、口座は作らない。"""
        with self._lock:
            row = self._one(sql("debt/base", "get_status_row"), (guild_id, user_id))
            if row is None:
                return teiai.KATAGI
            if row["bankrupt_at"] is not None and row["blacklist_until"] is None and row["debt"] > 0:
                return teiai.BANKRUPT
            if row["debt"] > 0 or self._loans.has_overdue_for(guild_id, user_id):
                return teiai.UNDERGROUND
            return teiai.KATAGI

    def status(self, user_id: int, now: float | None = None) -> str:
        return self.status_for(self._g(), user_id, self._now() if now is None else now)

    def loan_blacklisted_for(self, guild_id: int, user_id: int, now: float) -> bool:
        """破産のブラックリストの間か（貸付・種銭・帝愛の信用を使えない）。"""
        with self._lock:
            row = self._one(sql("debt/base", "get_bankruptcy_row"), (guild_id, user_id))
        if row is None or row["bankrupt_at"] is None:
            return False
        if row["blacklist_until"] is None:
            return True
        return now < row["blacklist_until"]

    def loan_blacklisted(self, user_id: int, now: float | None = None) -> bool:
        return self.loan_blacklisted_for(self._g(), user_id, self._now() if now is None else now)

    def blacklist_until_for(self, guild_id: int, user_id: int, now: float) -> float | None:
        """完済後のブラックリスト解除予定時刻（BL 中でなければ None）。"""
        with self._lock:
            row = self._one(sql("debt/base", "get_bankruptcy_row"), (guild_id, user_id))
        if row is None or row["bankrupt_at"] is None or row["blacklist_until"] is None:
            return None
        until = float(row["blacklist_until"])
        return until if now < until else None

    def blacklist_until(self, user_id: int, now: float | None = None) -> float | None:
        return self.blacklist_until_for(self._g(), user_id, self._now() if now is None else now)

    def clear_blacklist(self, user_id: int) -> bool:
        """破産ブラックリストを解除する（管理者用）。解除できたら True。"""
        with self._db.tx():
            cur = self._conn.execute(sql("debt/base", "delete_bankruptcy"), (self._g(), user_id))
            return cur.rowcount > 0

    def debt_for(self, guild_id: int, user_id: int) -> int:
        return self._account.debt_readonly(guild_id, user_id)

    def debt(self, user_id: int) -> int:
        """借金の残り。口座が無ければ 0（口座は作らない）。"""
        return self._account.debt_readonly(self._g(), user_id)

    def _seize_assets_for(self, guild_id: int, user_id: int, need: int, reason: str, now: float | None = None) -> int:
        """現金と流動資産を順に差し押さえ、確保できた合計額を返す。"""
        ts = self._now() if now is None else now
        covered = _take_cash(self._account, guild_id, user_id, need, reason)
        if covered >= need:
            return covered
        return covered + self._seizure_step(guild_id, user_id, need - covered, reason, ts)
