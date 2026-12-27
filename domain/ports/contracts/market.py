"""証券市場（現物・信用建玉・オプション・債券・市場イベント・決算・チャート）の行モデル。

対応する表の定義は infra/db/schema/tables.py。キーは `SELECT *` の列と同じ。
"""

from typing import NotRequired, TypedDict

from .core import HoldingBook, MarginPosition, MarginRateQuote, MarginStatus, SpotHolding


class CryptoHoldingRow(TypedDict):
    """銘柄ごとの現物の保有（crypto 表の行）。"""

    guild_id: int
    user_id: int
    symbol: str
    units: int
    cost: int


class MarginRow(TypedDict):
    """信用の建玉（margin_positions 表の行プロジェクト）。"""

    guild_id: int
    user_id: int
    symbol: str
    units: int
    entry_value: float
    margin: int
    interest_at: float
    accrued: float
    unpaid_fee: NotRequired[float]


class OptionRow(TypedDict):
    """オプション（options 表の行）。"""

    id: int
    guild_id: int
    user_id: int
    kind: str  # call / put
    symbol: str
    strike: float
    units: int
    premium: int
    expiry: float
    spot: float
    ts: float
    status: str  # active / exercised / expired / sold
    paid: int
    final: float | None
    symbol2: str | None
    spot2: float | None
    side: str  # long（買い）/ short（オプション売り）
    margin: int


class BondRow(TypedDict):
    """債券（bonds 表の行）。"""

    id: int
    guild_id: int
    user_id: int
    kind: str  # catalogs/bonds.yaml の key（normal_1d / normal / normal_7d / junk）
    principal: int
    due: float
    status: str  # active / paid / defaulted / cancelled
    paid: int
    ts: float
    checked: float | None
    rate: float | None
    face_value: NotRequired[int | None]


class MarketEventPlan(TypedDict):
    """新しい市場イベントの計画（id はまだ無い。event_step の force 引数・plan_event の返り値）。"""

    symbol: str
    announce_ts: float
    start_ts: float
    end_ts: float
    factor: float


class MarketEventRow(MarketEventPlan):
    """市場イベント（ボラティリティ予告。market_events 表の行）。"""


class EarningsRow(TypedDict):
    """定期決算（earnings 表の行）。"""

    symbol: str
    announce_at: float
    release_at: float
    direction: int  # 1 好決算 / -1 悪決算
    size: float
    announced: int
    released: int
    leak_hint: int | None  # 流出している噂の向き（共通シグナル・#155。NULL ならまだ決めていない）


class RumorRow(TypedDict):
    """平時の噂イベント（market_rumors 表の行・#155）。市場は全サーバー共通。"""

    symbol: str
    leak_ts: float  # 噂が漏れ始めた時刻（公開されるのはここまで）
    jump_at: float  # 発動時刻（非公開）
    direction: int  # 本物のときの向き
    size: float
    real: int  # 1 本物 / 0 空騒ぎ
    hint: int  # 流出している噂の向き（共通シグナル）
    resolved: int


class ChartPostRow(TypedDict):
    """市況チャートの投稿（chart_posts 表の行）。"""

    channel_id: int
    message_id: int
    guild_id: int
    period: str
    ts: float
    live: int
    symbol: str


class ChartBoardRow(TypedDict):
    """市況掲示板の投稿（chart_boards 表の行）。"""

    guild_id: int
    channel_id: int
    message_id: int


class EarningsJump(TypedDict):
    """決算の発表による価格ジャンプ（オプションの値付け用。earnings_jumps の返り値）。"""

    symbol: str
    jump_at: float
    jump_var: float


class EarningsAnnouncement(TypedDict):
    """告知ずみの発表前の決算（earnings_upcoming の返り値。方向・大きさはまだ秘密）。"""

    symbol: str
    announce_at: float
    release_at: float


class EarningsAnnounceRow(TypedDict):
    """告知すべき決算（earnings_to_announce の返り値）。"""

    symbol: str
    release_at: float


class OptionBuyResult(TypedDict):
    """オプションを買った結果（option_buy の成功ペイロード）。"""

    id: int
    units: int
    cost: int
    strike: float
    expiry: float
    spot: float
    spot2: float | None


class OptionWriteResult(TypedDict):
    """オプション売りした結果（option_write の成功ペイロード）。"""

    id: int
    units: int
    premium: int
    margin: int
    strike: float
    expiry: float
    spot: float


class OptionSettleRow(OptionRow):
    """決済したオプションの行（option_settle の返り値の要素）。"""

    gross: int


class InsiderStock(TypedDict):
    """裏情報メモの在庫（insider_stock の返り値）。"""

    left: int  # 残り
    total: int  # 全部の数


class HoldingsSnapshot(TypedDict):
    """保有のスナップショット（services の holdings_snapshot の返り値。満期の決済を済ませたあとの全保有）。"""

    prices: dict[str, float]  # {銘柄: いまの価格}
    spots: dict[str, SpotHolding]  # {銘柄: (口数,買った総額)}
    margins: dict[tuple[str, str], MarginPosition]  # {(向き,銘柄): (口数,建てた総額,担保)}
    options: HoldingBook[OptionRow]
    bond_data: HoldingBook[BondRow]
    option_quotes: dict[int, int]  # {オプションID: いまの買い戻し費用/売値}
    bond_quotes: dict[int, int]  # {債券ID: いま売ったときの手取り}
    margin_status: MarginStatus | None  # 建玉がなければ None
    margin_unpaid: NotRequired[dict[tuple[str, str], float]]
    margin_rates: NotRequired[MarginRateQuote]
    exec_prices: NotRequired[
        dict[tuple[str, str], float]
    ]  # {(spot / long / short, 銘柄): いま全部手放したときの約定価格の見込み}
    spreads: NotRequired[dict[str, float]]  # {銘柄: いまのスプレッド}


class FundSummary(TypedDict):
    owner_id: int
    name: str
    nav: float
    change_24h_pct: float
    aum: int
    total_units: float
    investors: int
    mgmt_fee: float
    perf_fee: float
    weights: dict[str, float]
    target_weights: dict[str, float]
    comment: str
    last_rebalance: float
    created: float


class FundDetail(TypedDict):
    summary: FundSummary
    history: list[tuple[float, float]]
    period_change_pct: float
    viewer_units: float
    viewer_avg_cost: float
    viewer_value: int
    viewer_pnl: int
    viewer_sip_amount: int
    owner_locked_units: float
    cash: float
    holdings: dict[str, float]


class FundTradeResult(TypedDict):
    owner_id: int
    name: str
    amount: int
    units: float
    nav: float
    spread_cost: int


class ScheduledOrderRow(TypedDict):
    id: int
    guild_id: int
    user_id: int
    channel_id: int
    action: str
    symbol: str
    amount: int
    leverage: int
    execute_at: float
    status: str
    result_msg: str
    created: float
