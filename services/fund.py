"""投資信託（ファンド運用会社）のアプリケーションサービス。"""

from domain.errors import Outcome
from domain.ports.clock import IClock
from domain.ports.contracts import FundDetail, FundSummary, FundTradeResult
from domain.ports.repos import IFundRepo


class FundService:
    """投資信託ファンドの一覧・詳細・購入・解約・リバランス・報酬設定・定期更新。"""

    def __init__(self, funds: IFundRepo, clock: IClock) -> None:
        self._funds = funds
        self._clock = clock

    def list_funds(self, guild_id: int) -> list[FundSummary]:
        return self._funds.list_funds_for(guild_id, self._clock.now().timestamp())

    def detail(self, guild_id: int, owner_id: int, viewer_id: int, period_key: str = "24h") -> FundDetail | None:
        return self._funds.detail_for(guild_id, owner_id, viewer_id, period_key, self._clock.now().timestamp())

    def buy(self, guild_id: int, owner_id: int, investor_id: int, amount: int) -> Outcome[FundTradeResult]:
        return self._funds.buy_for(guild_id, owner_id, investor_id, amount, self._clock.now().timestamp())

    def sell(self, guild_id: int, owner_id: int, investor_id: int, ratio: float) -> Outcome[FundTradeResult]:
        return self._funds.sell_for(guild_id, owner_id, investor_id, ratio, self._clock.now().timestamp())

    def rebalance(
        self, guild_id: int, owner_id: int, raw_percents: dict[str, int], comment: str
    ) -> Outcome[FundSummary]:
        return self._funds.rebalance_for(guild_id, owner_id, raw_percents, comment, self._clock.now().timestamp())

    def update_fees(
        self, guild_id: int, owner_id: int, mgmt_fee_pct: float, perf_fee_pct: float
    ) -> Outcome[FundSummary]:
        return self._funds.update_fees_for(
            guild_id, owner_id, mgmt_fee_pct, perf_fee_pct, self._clock.now().timestamp()
        )

    def set_sip(self, guild_id: int, owner_id: int, investor_id: int, amount: int) -> Outcome[int]:
        return self._funds.set_sip_for(guild_id, owner_id, investor_id, amount, self._clock.now().timestamp())

    def trade_asset(self, guild_id: int, owner_id: int, symbol: str, side: str, amount: int) -> Outcome[FundSummary]:
        return self._funds.trade_asset_for(guild_id, owner_id, symbol, side, amount, self._clock.now().timestamp())

    def set_comment(self, guild_id: int, owner_id: int, comment: str) -> Outcome[FundSummary]:
        return self._funds.set_comment_for(guild_id, owner_id, comment, self._clock.now().timestamp())

    def tick_guild(self, guild_id: int) -> int:
        return self._funds.tick_guild(guild_id, self._clock.now().timestamp())
