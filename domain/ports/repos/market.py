"""証券市場・現物・信用・債券・オプション・決算のリポジトリポート契約。"""

import random
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Optional

from domain.errors import Outcome
from domain.ports.bridges import (
    IMarginCollateralGuard,
    ISpotCollateralReader,
)
from domain.ports.contracts import (
    BondQuote,
    BondRow,
    ChartBoardRow,
    ChartPostRow,
    EarningsAnnouncement,
    EarningsAnnounceRow,
    EarningsJump,
    EarningsRow,
    FundDetail,
    FundSummary,
    FundTradeResult,
    HoldingBook,
    InsiderStock,
    MarginPosition,
    MarginRateQuote,
    MarginStatus,
    MarketEventPlan,
    MarketEventRow,
    OptionBuyResult,
    OptionRow,
    OptionSettleRow,
    OptionWriteResult,
    PricePoint,
    RumorRow,
    ScheduledOrderRow,
    SpotHolding,
)
from domain.ports.repos.base import IGuildScopedRepo

if TYPE_CHECKING:
    from domain.earnings import MemoHistoryEntry, MemoInfo
    from domain.types import CryptoResult


class IMarketDataRepo(IGuildScopedRepo):
    def latest_prices(self) -> dict[str, float]:
        raise NotImplementedError

    def market_latest(self, symbol: str = "cs") -> PricePoint | None:
        raise NotImplementedError

    def market_set(self, ts: float, price: float, event: int = 0, symbol: str = "cs") -> None:
        raise NotImplementedError

    def market_fair_get(self, symbol: str) -> float | None:
        raise NotImplementedError

    def market_fair_set(self, symbol: str, fair: float, pin: int, ts: float) -> None:
        raise NotImplementedError

    def market_pin(self, symbol: str) -> int:
        raise NotImplementedError

    def market_history(self, since: float, symbol: str = "cs") -> list[PricePoint]:
        raise NotImplementedError

    def market_prune(self, before: float) -> None:
        raise NotImplementedError

    def apply_corporate_action(self, symbol: str, kind: str, ratio: int, current_price: float) -> None:
        """株式分割（kind='split'）または株式併合（kind='merge'）を価格・履歴・保有・信用・オプションへ一括適用する（#311）。"""
        raise NotImplementedError

    def swap_chart_post(
        self, channel_id: int, message_id: int, guild_id: int, period: str, ts: float, symbol: str = "cs"
    ) -> int | None:
        raise NotImplementedError

    def live_chart_posts(self) -> list[ChartPostRow]:
        raise NotImplementedError

    def end_chart_post(self, channel_id: int) -> None:
        raise NotImplementedError

    def delete_chart_post(self, channel_id: int) -> None:
        raise NotImplementedError

    def delete_guild_chart_posts(self, guild_id: int) -> None:
        raise NotImplementedError

    def prune_chart_posts(self, before_ts: float) -> None:
        raise NotImplementedError

    def list_chart_boards(self) -> list[ChartBoardRow]:
        raise NotImplementedError

    def delete_chart_board(self, guild_id: int) -> None:
        raise NotImplementedError

    def scheduled_order_create(
        self,
        guild_id: int,
        user_id: int,
        channel_id: int,
        action: str,
        symbol: str,
        amount: int,
        leverage: int,
        execute_at: float,
        now: float,
    ) -> Outcome[ScheduledOrderRow]:
        raise NotImplementedError

    def scheduled_orders_for_user(self, guild_id: int, user_id: int) -> list[ScheduledOrderRow]:
        raise NotImplementedError

    def scheduled_order_cancel(self, guild_id: int, user_id: int, order_id: int) -> bool:
        raise NotImplementedError

    def scheduled_orders_due(self, now: float) -> list[ScheduledOrderRow]:
        raise NotImplementedError

    def scheduled_order_finish(self, order_id: int, status: str, result_msg: str) -> None:
        raise NotImplementedError


class IEventBookRepo(IGuildScopedRepo):
    """イベント時の全サーバー共通な連続二面擬似板の抽象ポート（#441）。"""

    def quote(self, symbol: str, spot: float, signed_notional: float, now: float) -> Any | None:
        raise NotImplementedError

    def spot_buy_quote(self, symbol: str, spot: float, amount: int, spread: float, now: float) -> Any | None:
        raise NotImplementedError

    def prune(self, now: float) -> None:
        raise NotImplementedError


class IMarketEventRepo(IGuildScopedRepo):
    def market_events(self, now: float) -> list[MarketEventRow]:
        raise NotImplementedError

    def vol_multipliers(self, now: float) -> dict[str, float]:
        raise NotImplementedError

    def event_step(
        self, now: float, rng: random.Random | None = None, force: MarketEventPlan | None = None
    ) -> MarketEventRow | None:
        raise NotImplementedError

    def rumor_step(self, now: float, rng: random.Random | None = None) -> RumorRow | None:
        """1分ごとに呼ぶ。基底の漏洩強度 x を進め、確率で新しい噂（非公開材料）を始める。始めたらその行を返す（#155）。"""
        raise NotImplementedError

    def rumors(self, now: float) -> list[RumorRow]:
        """漏れている（未発動の）噂と、直近に終わった噂。表示用（jump_at は画面に出さない）。"""
        raise NotImplementedError

    def rumor_jumps_due(self, now: float) -> list[RumorRow]:
        """発動時刻を過ぎた未発動の噂を、発動ずみにして返す。本物なら理論価格にジャンプを反映するのは呼び出し側。"""
        raise NotImplementedError

    def active_rumor(self, now: float) -> RumorRow | None:
        """いま漏れている噂を1つ（噂メモの対象）。なければ None。"""
        raise NotImplementedError

    def pin_map(self, now: float) -> dict[str, float]:
        """銘柄ごとの情報漏洩度 π = x/(1+x)（基底 x + 噂リーク + 告知後の決算対象）。なければ π=0（#155）。"""
        raise NotImplementedError


class IEarningsRepo(IGuildScopedRepo):
    def earnings_ensure(self, now: float, tz_hours: float, rng: random.Random | None = None) -> EarningsRow | None:
        raise NotImplementedError

    def earnings_jumps(self, now: float, seconds: float) -> list[EarningsJump]:
        raise NotImplementedError

    def earnings_upcoming(self, now: float) -> EarningsAnnouncement | None:
        raise NotImplementedError

    def earnings_to_announce(self, now: float) -> list[EarningsAnnounceRow]:
        raise NotImplementedError

    def earnings_release_due(self, now: float) -> list[EarningsRow]:
        raise NotImplementedError

    def earnings_memo(self, user_id: int, now: float, rng: random.Random | None = None) -> Optional["MemoInfo"]:
        raise NotImplementedError

    def memo_history(self, user_id: int, limit: int = 25) -> list["MemoHistoryEntry"]:
        """帝愛市で買った決算メモ・噂メモを、新しい順に返す（本人のぶんだけ）。元の決算・噂が消えたら、記録も消える。"""
        raise NotImplementedError

    def earnings_margin_jump(self, now: float) -> dict[str, float]:
        """{銘柄: クロスマージン Σ に織り込む決算ジャンプ分散（jump_variance()/60）}。告知後・未発表の決算の対象銘柄（#155）。"""
        raise NotImplementedError

    def insider_stock(self, now: float) -> InsiderStock | None:
        raise NotImplementedError

    def insider_price(self, now: float) -> int | None:
        """週1決算メモの、次の1枚のオークション価格（サーバーで売れた枚数で逓増・#155）。売っていなければ None。"""
        raise NotImplementedError

    def insider_buy(self, user_id: int, now: float, rng: random.Random | None = None) -> "Outcome[MemoInfo]":
        raise NotImplementedError

    def rumor_stock(self, now: float) -> InsiderStock | None:
        """平時の噂メモの在庫（漏れている噂があるときだけ）。{残り, 全部の数}。"""
        raise NotImplementedError

    def rumor_price(self, now: float, capacity: float) -> int | None:
        """平時の噂メモのいまの値段。サーモスタットの長期規模 E（capacity）に比例する基準額 × 残り在庫の逓増（#155）。"""
        raise NotImplementedError

    def rumor_buy(
        self, user_id: int, now: float, capacity: float, rng: random.Random | None = None
    ) -> "Outcome[MemoInfo]":
        """平時の噂メモを買う。価格は tx 内で capacity から再計算する（確認画面の表示価格をそのまま課金しない）。"""
        raise NotImplementedError


class ICryptoRepo(IGuildScopedRepo, ISpotCollateralReader):
    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        raise NotImplementedError

    def crypto_holding(self, user_id: int, symbol: str = "cs") -> SpotHolding:
        raise NotImplementedError

    def holdings(self, user_id: int) -> list[tuple[str, int, int]]:
        raise NotImplementedError

    def crypto_holders(self, limit: int = 10, symbol: str = "cs") -> list[tuple[int, int, int]]:
        raise NotImplementedError

    def crypto_values(self) -> dict[int, int]:
        raise NotImplementedError

    def crypto_buy(self, user_id: int, amount: int, price: float, symbol: str = "cs") -> "CryptoResult":
        raise NotImplementedError

    def crypto_sell(self, user_id: int, units: int | None, price: float, symbol: str = "cs") -> "CryptoResult":
        raise NotImplementedError


class IMarginRepo(IGuildScopedRepo, IMarginCollateralGuard):
    def margin_ratio_for(self, guild_id: int, user_id: int) -> float | None:
        raise NotImplementedError

    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        raise NotImplementedError

    def margin_position(self, user_id: int, symbol: str, side: str) -> MarginPosition:
        raise NotImplementedError

    def short_position(self, user_id: int, symbol: str = "cs") -> MarginPosition:
        raise NotImplementedError

    def long_position(self, user_id: int, symbol: str = "cs") -> MarginPosition:
        raise NotImplementedError

    def margin_positions(self, user_id: int) -> list[tuple[str, str, int, float, int]]:
        raise NotImplementedError

    def short_positions(self, user_id: int) -> list[tuple[str, int, float, int]]:
        raise NotImplementedError

    def long_positions(self, user_id: int) -> list[tuple[str, int, float, int]]:
        raise NotImplementedError

    def short_holders(self, limit: int = 10, symbol: str = "cs") -> list[tuple[int, int, int]]:
        raise NotImplementedError

    def margin_equity(self) -> dict[int, int]:
        raise NotImplementedError

    def margin_status(self, user_id: int, prices: Mapping[str, float] | None = None) -> MarginStatus:
        raise NotImplementedError

    def margin_unpaid_fees(self, user_id: int) -> dict[tuple[str, str], float]:
        raise NotImplementedError

    def margin_rates_info(self, now: float) -> MarginRateQuote:
        raise NotImplementedError

    def short_open(self, user_id: int, units: int, price: float, leverage: int, symbol: str = "cs") -> "CryptoResult":
        raise NotImplementedError

    def long_open(self, user_id: int, units: int, price: float, leverage: int, symbol: str = "cs") -> "CryptoResult":
        raise NotImplementedError

    def margin_close(
        self, user_id: int, side: str, units: int | None, price: float, symbol: str = "cs"
    ) -> "CryptoResult":
        raise NotImplementedError

    def short_close(self, user_id: int, units: int | None, price: float, symbol: str = "cs") -> "CryptoResult":
        raise NotImplementedError

    def long_close(self, user_id: int, units: int | None, price: float, symbol: str = "cs") -> "CryptoResult":
        raise NotImplementedError

    def margin_cut_map(self, prices: Mapping[str, float] | None = None) -> list[tuple[str, str, float, int]]:
        raise NotImplementedError

    def margin_interest(self, now: float) -> list[tuple[int, int, str, str, int]]:
        raise NotImplementedError

    def margin_losscut(self, prices: Mapping[str, float]) -> list[tuple[int, int, str, str, int]]:
        raise NotImplementedError


class IBondRepo(IGuildScopedRepo):
    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        raise NotImplementedError

    def bond_buy(self, user_id: int, kind_key: str, amount: int, now: float) -> Outcome[str]:
        raise NotImplementedError

    def bond_values(self) -> dict[int, int]:
        raise NotImplementedError

    def bond_list(self, user_id: int, recent: int = 5) -> HoldingBook[BondRow]:
        raise NotImplementedError

    def bond_settle(self, now: float, rng: random.Random | None = None) -> list[BondRow]:
        raise NotImplementedError

    def bond_price(self, row: BondRow, now: float) -> int:
        raise NotImplementedError

    def bond_quote(self, kind_key: str, amount: int, now: float) -> BondQuote:
        raise NotImplementedError

    def bond_cancel(self, user_id: int, bond_id: int, now: float | None = None) -> Outcome[int]:
        raise NotImplementedError


class IOptionRepo(IGuildScopedRepo):
    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        raise NotImplementedError

    def option_buy(
        self,
        user_id: int,
        kind: str,
        symbol: str,
        amount: int,
        now: float,
        symbol2: str | None = None,
        strike_pct: float | None = None,
    ) -> Outcome[OptionBuyResult]:
        raise NotImplementedError

    def option_write(
        self,
        user_id: int,
        kind: str,
        symbol: str,
        amount: int,
        now: float,
        strike_pct: float | None = None,
    ) -> Outcome[OptionWriteResult]:
        raise NotImplementedError

    def option_close_cost(self, row: OptionRow, now: float, prices: Mapping[str, float]) -> int:
        raise NotImplementedError

    def option_value(self, row: OptionRow, now: float, prices: Mapping[str, float]) -> int:
        raise NotImplementedError

    def option_values(self) -> dict[int, int]:
        raise NotImplementedError

    def option_list(self, user_id: int, recent: int = 5) -> HoldingBook[OptionRow]:
        raise NotImplementedError

    def option_sell(self, user_id: int, option_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def option_settle(self, now: float) -> list[OptionSettleRow]:
        raise NotImplementedError


class IFundRepo(IGuildScopedRepo):
    def list_funds_for(self, guild_id: int, now: float) -> list[FundSummary]:
        raise NotImplementedError

    def detail_for(
        self, guild_id: int, owner_id: int, viewer_id: int, period_key: str, now: float
    ) -> FundDetail | None:
        raise NotImplementedError

    def buy_for(
        self, guild_id: int, owner_id: int, investor_id: int, amount: int, now: float
    ) -> Outcome[FundTradeResult]:
        raise NotImplementedError

    def sell_for(
        self, guild_id: int, owner_id: int, investor_id: int, ratio: float, now: float
    ) -> Outcome[FundTradeResult]:
        raise NotImplementedError

    def rebalance_for(
        self, guild_id: int, owner_id: int, raw_percents: dict[str, int], comment: str, now: float
    ) -> Outcome[FundSummary]:
        raise NotImplementedError

    def update_fees_for(
        self, guild_id: int, owner_id: int, mgmt_fee_pct: float, perf_fee_pct: float, now: float
    ) -> Outcome[FundSummary]:
        raise NotImplementedError

    def set_sip_for(self, guild_id: int, owner_id: int, investor_id: int, amount: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def trade_asset_for(
        self, guild_id: int, owner_id: int, symbol: str, side: str, amount: int, now: float
    ) -> Outcome[FundSummary]:
        raise NotImplementedError

    def set_comment_for(self, guild_id: int, owner_id: int, comment: str, now: float) -> Outcome[FundSummary]:
        raise NotImplementedError

    def tick_guild(self, guild_id: int, now: float) -> int:
        raise NotImplementedError
