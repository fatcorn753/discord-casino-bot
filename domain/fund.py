"""投資信託（ファンド運用会社）の純粋な計算・ルール。Discord と DB に依存しない。

- 1人1社の `/会社` の新業種 `fund`（資産運用）として設立・事業変更できる。
- 基準価額（NAV）は保有資産（現金 ＋ 市場銘柄の時価評価）÷ 総発行口数で決まる（実資産連動）。
- 社長は目標配分（CS / TEIO / NUMA / GOLD / 現金 = 合計100%）でリバランスでき、
  信託報酬（日次）と成功報酬（ハイウォーターマーク超え利益）を受け取る。
"""

import json
import math
from collections.abc import Mapping

from domain.errors import Outcome, fail

FUND_KIND = "fund"
FUND_KIND_NAME = "📈 資産運用（ファンド）"

INITIAL_NAV = 1000.0
MIN_SEED = 20_000  # 設立・事業変更時のファンド初期原資の最低額（社長の自己出資）
MIN_BUY = 1_000  # 1回の購入最低額
SIP_MIN = 1_000  # 毎日積立（NISA枠）の1日あたり最低額
SIP_MAX = 1_000_000  # 毎日積立（NISA枠）の1日あたり上限額
OWNER_LOCK_RATIO = 0.5  # 社長の初期口数のうち解約不可ロックする割合

MGMT_FEE_DEFAULT = 0.001  # 信託報酬の初期値（0.10%/日）
MGMT_FEE_MAX = 0.003  # 信託報酬の上限（0.30%/日）
PERF_FEE_DEFAULT = 0.10  # 成功報酬の初期値（10%）
PERF_FEE_MAX = 0.15  # 成功報酬の上限（15%）

TRADE_SPREAD = 0.003  # 購入・解約・リバランス時の市場スプレッド相当コスト（0.3%）
REBALANCE_COOLDOWN_SEC = 1800  # リバランス間隔（30分）
NAV_SNAPSHOT_INTERVAL_SEC = 600  # チャート用の基準価額スナップショット間隔（10分）
NAV_HISTORY_RETENTION_SEC = 90 * 86400  # チャート履歴の保持期間（90日）
FEE_SETTLE_MIN_SEC = 3600  # 日次報酬精算の最小経過時間（1時間）
COMMENT_MAX = 120

SYMBOLS: tuple[str, ...] = ("cs", "teio", "numa", "gold")
ASSET_KEYS: tuple[str, ...] = (*SYMBOLS, "cash")
ASSET_LABELS: dict[str, str] = {
    "cs": "CSトークン",
    "teio": "TEIO重工",
    "numa": "NUMAバイオ",
    "gold": "GOLD地金",
    "cash": "現金",
}
DEFAULT_WEIGHTS: dict[str, float] = {
    "cs": 0.20,
    "teio": 0.25,
    "numa": 0.15,
    "gold": 0.25,
    "cash": 0.15,
}
PERIODS: dict[str, tuple[str, int]] = {
    "24h": ("24時間", 86400),
    "7d": ("7日", 7 * 86400),
    "30d": ("30日", 30 * 86400),
    "all": ("全期間", 0),
}
CHANGE_REFUND_RATE = 0.50  # 事業変更時に既存事業所の建設費累計から会社資金へ戻す割合


def default_weights_json() -> str:
    return json.dumps(DEFAULT_WEIGHTS, sort_keys=True)


def load_weights(raw: str) -> dict[str, float]:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return dict(DEFAULT_WEIGHTS)
    if not isinstance(data, dict):
        return dict(DEFAULT_WEIGHTS)
    out = {k: max(0.0, float(data.get(k, 0.0))) for k in ASSET_KEYS}
    total = sum(out.values())
    if total <= 0:
        return dict(DEFAULT_WEIGHTS)
    return {k: v / total for k, v in out.items()}


def parse_weight_percents(raw: Mapping[str, int]) -> Outcome[dict[str, float]]:
    """整数パーセント（合計100）を検証し、0.0〜1.0 の比率辞書にして返す。"""
    cleaned: dict[str, int] = {}
    for k in ASSET_KEYS:
        v = int(raw.get(k, 0))
        if v < 0 or v > 100:
            return False, fail("fund_bad_weights")
        cleaned[k] = v
    if sum(cleaned.values()) != 100:
        return False, fail("fund_weights_not_100", total=sum(cleaned.values()))
    return True, {k: v / 100.0 for k, v in cleaned.items()}


def check_fees(mgmt_fee_pct: float, perf_fee_pct: float) -> Outcome[tuple[float, float]]:
    """パーセント入力（例: 0.10, 10）を検証し、(mgmt_fee, perf_fee) の小数レートを返す。"""
    if math.isnan(mgmt_fee_pct) or math.isnan(perf_fee_pct):
        return False, fail("fund_bad_fees")
    mgmt = mgmt_fee_pct / 100.0
    perf = perf_fee_pct / 100.0
    if mgmt < 0 or mgmt > MGMT_FEE_MAX + 1e-9 or perf < 0 or perf > PERF_FEE_MAX + 1e-9:
        return False, fail(
            "fund_fee_out_of_range",
            mgmt_max=f"{MGMT_FEE_MAX * 100:.2f}",
            perf_max=f"{PERF_FEE_MAX * 100:.0f}",
        )
    return True, (round(mgmt, 6), round(perf, 6))


def check_comment(text: str) -> Outcome[str]:
    cleaned = " ".join(text.strip().split())
    if len(cleaned) > COMMENT_MAX:
        return False, fail("fund_comment_too_long", max=COMMENT_MAX)
    return True, cleaned


def aum_of(cash: float, holdings: Mapping[str, float], prices: Mapping[str, float]) -> float:
    """ファンドの純資産総額（現金 ＋ 保有銘柄の現在時価評価）。"""
    total = max(0.0, float(cash))
    for sym, units in holdings.items():
        if units > 0 and sym in prices:
            total += units * float(prices[sym])
    return total


def nav_per_unit(aum: float, total_units: float) -> float:
    """1口あたりの基準価額（NAV）。口数 0 なら INITIAL_NAV。

    真の NAV（= 純資産総額 ÷ 総口数）を返す。1.0 への下限クランプはしない
    （クランプすると解約払戻しが実資産を超え、ペリカが無から生成されてしまう）。
    """
    if total_units <= 1e-9:
        return INITIAL_NAV
    return max(0.0, aum / total_units)


def actual_weights(cash: float, holdings: Mapping[str, float], prices: Mapping[str, float]) -> dict[str, float]:
    """現在の実保有ベースの資産構成比率（合計 1.0）。"""
    aum = aum_of(cash, holdings, prices)
    if aum <= 1e-9:
        return {k: (1.0 if k == "cash" else 0.0) for k in ASSET_KEYS}
    out: dict[str, float] = {}
    for sym in SYMBOLS:
        val = max(0.0, float(holdings.get(sym, 0.0))) * float(prices.get(sym, 0.0))
        out[sym] = val / aum
    out["cash"] = max(0.0, float(cash)) / aum
    return out


def rebalance_plan(
    cash: float,
    holdings: Mapping[str, float],
    prices: Mapping[str, float],
    weights: Mapping[str, float],
    spread: float = TRADE_SPREAD,
) -> tuple[float, dict[str, float], float]:
    """現在ポートフォリオを target weights へリバランスした後の (new_cash, new_holdings, spread_cost) を返す。"""
    cur_aum = aum_of(cash, holdings, prices)
    if cur_aum <= 1e-9:
        return 0.0, dict.fromkeys(SYMBOLS, 0.0), 0.0
    # まず理想評価額と現在評価額の差（売買回転額の片道分）からスプレッドコストを見積もる
    turnover = 0.0
    for sym in SYMBOLS:
        cur_val = max(0.0, float(holdings.get(sym, 0.0))) * float(prices.get(sym, 0.0))
        tgt_val = cur_aum * float(weights.get(sym, 0.0))
        turnover += abs(tgt_val - cur_val)
    cost = min(cur_aum * 0.05, turnover * spread)
    net_aum = max(0.0, cur_aum - cost)
    new_holdings: dict[str, float] = {}
    allocated = 0.0
    for sym in SYMBOLS:
        p = float(prices.get(sym, 0.0))
        w = max(0.0, float(weights.get(sym, 0.0)))
        if p > 0 and w > 0:
            val = net_aum * w
            new_holdings[sym] = val / p
            allocated += val
        else:
            new_holdings[sym] = 0.0
    new_cash = max(0.0, net_aum - allocated)
    return new_cash, new_holdings, cost


def buy_allocation(
    amount: int,
    prices: Mapping[str, float],
    weights: Mapping[str, float],
    spread: float = TRADE_SPREAD,
) -> tuple[float, dict[str, float], float]:
    """新規購入額を現在の目標配分どおりに現金・銘柄へ配分した増分 (add_cash, add_holdings, spread_cost)。"""
    stock_weight = sum(max(0.0, float(weights.get(s, 0.0))) for s in SYMBOLS)
    cost = float(amount) * stock_weight * spread
    net = max(0.0, float(amount) - cost)
    add_holdings: dict[str, float] = {}
    allocated = 0.0
    for sym in SYMBOLS:
        p = float(prices.get(sym, 0.0))
        w = max(0.0, float(weights.get(sym, 0.0)))
        if p > 0 and w > 0:
            val = net * w
            add_holdings[sym] = val / p
            allocated += val
        else:
            add_holdings[sym] = 0.0
    add_cash = max(0.0, net - allocated)
    return add_cash, add_holdings, cost


def fee_mint_units(
    aum: float,
    total_units: float,
    hwm: float,
    mgmt_fee_rate: float,
    perf_fee_rate: float,
    elapsed_days: float,
) -> tuple[float, float, float]:
    """経過日数ぶんの信託報酬＋成功報酬（HWM超え利益）を社長へ付与する口数と新HWMを計算する。

    Returns: (minted_units, new_hwm, fee_value_pelica)
    """
    if aum <= 1e-9 or total_units <= 1e-9 or elapsed_days <= 0:
        return 0.0, hwm, 0.0
    nav = nav_per_unit(aum, total_units)
    mgmt_val = aum * max(0.0, mgmt_fee_rate) * elapsed_days
    perf_val = 0.0
    new_hwm = hwm
    if nav > hwm and perf_fee_rate > 0:
        gain_per_unit = nav - hwm
        perf_val = gain_per_unit * total_units * perf_fee_rate
        new_hwm = nav
    elif nav > hwm:
        new_hwm = nav
    total_fee = min(aum * 0.20, mgmt_val + perf_val)
    if total_fee <= 1e-6 or total_fee >= aum:
        return 0.0, new_hwm, 0.0
    # 社長へ付与する口数 m は、付与後の持ち分価値 m / (U + m) * AUM = total_fee を満たす
    minted = total_units * total_fee / (aum - total_fee)
    # 成功報酬を引いた後の NAV を新 HWM に反映
    post_nav = nav_per_unit(aum, total_units + minted)
    new_hwm = max(hwm, post_nav)
    return minted, new_hwm, total_fee
