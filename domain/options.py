"""オプション（爆騰コール・暴落プット）の値付けと数字。Discord と DB に依存しない純粋なロジック。

- 満期は OPTION_HOURS 時間後（固定）、権利行使価格は、買った時点の価格の ±STRIKE_OTM（固定。コールは上、プットは下）。
- 値付けは Black-Scholes（ヨーロピアン）。この市場は、どの銘柄も期待値が変わらない（マルチンゲール）ので、金利は 0 で、ちょうど公正な値段になる。
  C = S·Φ(d1) − K·Φ(d2)、P = K·Φ(−d2) − S·Φ(−d1)、d1 = (ln(S/K) + v/2) / √v、d2 = d1 − √v（v は満期までの分散の合計）。
- 分散 v は、1分ごとの揺れ Σ_ii の合計に、有事（急騰・急落）の分（EVENT_PROB と大きさ）を足したもの。有事を入れないと、安く売りすぎる。
- #155: events に {"symbol": 銘柄, "pin": π} が入っていれば、情報漏洩度 π の分だけ条件付き期待ジャンプ分散
  π·λ·T·E[(ln Z)²] を加算し、買値/売値の SPREAD にも逆選択分を上乗せする。噂・決算告知で逆日歩が上がる銘柄ほど
  オプションの IV も上がるので、「方向不明のままコール＋プットを両買いする裁定」は封鎖される。
- 買値は公正価格より SPREAD 高く、売値は SPREAD 安い（この差が銀行の収入）。
- 配当は、買った掛け金の PAYOUT_CAP_MULT 倍までに抑える（銀行が、1件の大当たりで崩れないように）。
"""

import math
from collections.abc import Mapping, Sequence
from typing import Any

from domain import market, market_events, rumor
from domain.errors import Outcome, fail
from domain.ports import get_catalogs

_CFG = get_catalogs().market().options

OPTION_HOURS = _CFG.option_hours  # 満期までの時間（固定）
STRIKE_OTM = (
    _CFG.strike_otm
)  # 権利行使価格のずれ（コール = 現在値 ×1.02、プット = 現在値 ×0.98）。6時間の値動き（CSで約2.3%）に合わせた大きさ
TICK_SECONDS = _CFG.tick_seconds  # 価格が動く間隔（cogs/market/cog.py の TICK_MINUTES と同じ）
SPREAD = _CFG.spread  # 買値は公正価格の +1.5%、売値は −1.5%（往復で約3%。ルーレット・パチンコ並みの控除）
PAYOUT_CAP_MULT = _CFG.payout_cap_mult  # 配当の上限（掛け金の何倍までか）
MIN_PREMIUM = _CFG.min_premium  # 1回の掛け金の下限

MARGIN_RATE = _CFG.margin_rate  # オプション売りの基準証拠金率（平時は現在値の20%）
MARGIN_VOL_K = _CFG.margin_vol_k  # 変動バッファ係数 k（≈ RISK_K / √60。決算前など総分散が膨らむと証拠金を引き上げる）
MARGIN_FLOOR_RATE = _CFG.margin_floor_rate  # OTM減免後の最低証拠金ラインの割合（min(spot, strike) 基準）
MAX_UNITS = (
    10**15
)  # 1注文あたりの安全な口数上限（float64整数精度 2^53 と SQLite 64bit符号付き整数 2^63-1 の双方を余裕で下回る）

CALL, PUT, PAIR = "call", "put", "pair"
KINDS = {k: (v.name, v.emoji, v.desc) for k, v in _CFG.kinds.items()}
SHORT_NAMES = dict(_CFG.short_names)  # 売る側（帝愛に売って、プレミアムを先にもらう）


def phi(x: float) -> float:
    """標準正規分布の累積分布関数 Φ(x)。"""
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def jump_variance_per_tick(symbol: str) -> float:
    """有事（全銘柄が同じ向きに急騰・急落）による、1分あたりの分散の増え分。大きさは一様分布 EVENT_RANGE の2乗平均。"""
    lo, hi = market.EVENT_RANGE
    mean_sq = (hi**3 - lo**3) / (3 * (hi - lo))
    scale = min(market.EVENT_SCALE_MAX, market.BY_KEY[symbol].sigma / market.CS.sigma)
    return market.EVENT_PROB * mean_sq * scale * scale


def pin_of(events: Sequence[Mapping[str, Any]], symbol: str) -> float:
    """events の中の {"symbol":…, "pin": π} から、その銘柄の情報漏洩度 π（#155）。なければ 0。"""
    return max((float(ev["pin"]) for ev in events if ev.get("symbol") == symbol and "pin" in ev), default=0.0)


def effective_spread(pin: float) -> float:
    """買値/売値にかけるスプレッド。基底の SPREAD に、情報漏洩度 π の逆選択分を上乗せする（#155）。"""
    return SPREAD + rumor.option_pin_spread(pin)


def total_variance(symbol: str, seconds: float, now: float = 0.0, events=()) -> float:
    """いまから seconds 秒後までの、対数価格の分散の合計（1分ごとの揺れ + 有事 + 市場イベント + 決算 + PIN 逆選択分散）。

    events（domain/market_events.py のボラティリティ予告）と時間が重なる分は、揺れが factor² 倍になる。
    予告が出た瞬間に、全部が値段に織り込まれる（公知の情報で儲けられない）。予告のない平時（events に予告がない）は、
    「これから予告が出る」期待の分（平均で EVENT_FACTOR²−1 倍の揺れを、expected_event_ticks 刻みぶん）を、最初から足す。
    events に {"symbol":…, "pin": π} があれば、その銘柄の π·λ·T·E[(ln Z)²]（噂ジャンプの条件付き期待分散・#155）も足す。
    """
    ticks = max(0.0, seconds) / TICK_SECONDS
    index = [s.key for s in market.SYMBOLS].index(symbol)
    base = market.COVARIANCE[index][index]
    total = ticks * (base + jump_variance_per_tick(symbol))
    total += pin_of(events, symbol) * rumor.pin_variance_per_tick(len(market.SYMBOLS)) * ticks  # #155: PIN 逆選択分散
    if not any(
        "jump_var" not in ev and "pin" not in ev and ev["symbol"] == symbol for ev in events
    ):  # この銘柄に予告がない間は、将来の予告の期待を、最初から織り込む
        total += market_events.expected_event_ticks(seconds, TICK_SECONDS) * base * (market_events.FACTOR**2 - 1)
    for ev in events:
        if "jump_var" in ev:  # 決算の発表（満期までに発表があれば、その分の分散が丸ごと足される）
            if ev["symbol"] == symbol and now < ev["jump_at"] <= now + seconds:
                total += ev["jump_var"]
            continue
        if "pin" in ev:  # PIN の通知（分散は上で一括で足した）
            continue
        if ev["symbol"] == symbol:
            total += market_events.extra_variance_ticks(ev, now, seconds, TICK_SECONDS) * base * (ev["factor"] ** 2 - 1)
    return total


def fair_price(kind: str, spot: float, strike: float, variance: float) -> float:
    """1口あたりでなく「価格の単位」での公正価格（1枚あたり）。variance = 0（満期）なら、本源的価値そのもの。"""
    if variance <= 1e-12:
        return max(0.0, spot - strike) if kind == CALL else max(0.0, strike - spot)
    root = math.sqrt(variance)
    d1 = (math.log(spot / strike) + variance / 2) / root
    d2 = d1 - root
    if kind == CALL:
        return max(0.0, spot * phi(d1) - strike * phi(d2))
    return max(0.0, strike * phi(-d2) - spot * phi(-d1))


def event_conditional_fair_price(
    kind: str,
    forward: float,
    strike: float,
    total_var: float,
    jump_var: float,
    mean_tanh: float,
    p_hint_up: float,
    truth: float,
    real_prob: float = 1.0,
) -> float:
    """イベント方向シグナルの事後確率 p_hint_up を織り込んだ条件付きオプション公正価格（#441）。

    ジャンプ方向 D ∈ {+1, -1} の事後確率:
      P(D = +1 | flow) = p_hint_up * truth + (1 - p_hint_up) * (1 - truth)
      P(D = -1 | flow) = 1 - P(D = +1 | flow)
    本物確率 real_prob とジャンプ期待倍率 (1 ± mean_tanh) を使い、ジャンプ以外の残余分散
    v_rem = max(0, total_var - jump_var) で 3 状態混合（本物上 / 本物下 / ガセ）の期待価値を算出する。
    """
    p = min(1.0, max(0.0, p_hint_up))
    p_up = p * truth + (1.0 - p) * (1.0 - truth)
    p_down = 1.0 - p_up
    v_rem = max(0.0, total_var - max(0.0, jump_var))
    up_mult = 1.0 + mean_tanh
    down_mult = max(0.01, 1.0 - mean_tanh)
    val_real = p_up * fair_price(kind, forward * up_mult, strike, v_rem) + p_down * fair_price(
        kind, forward * down_mult, strike, v_rem
    )
    if real_prob >= 1.0:
        return val_real
    val_fake = fair_price(kind, forward, strike, v_rem)
    return real_prob * val_real + (1.0 - real_prob) * val_fake


def ask_per_unit_event(
    kind: str,
    symbol: str,
    spot: float,
    strike: float,
    seconds: float,
    now: float = 0.0,
    events=(),
    *,
    risk_free_per_day: float = market.BASE_RISK_FREE_PER_DAY,
    p_hint_up: float = 0.5,
    truth: float = 0.5,
    real_prob: float = 1.0,
    mean_tanh: float = 0.0,
    jump_var: float = 0.0,
    inventory_mult: float = 1.0,
) -> float:
    """イベント擬似板の事後確率と在庫調整を織り込んだ 1 口あたり買値（#441）。"""
    forward = spot * forward_factor(symbol, seconds, risk_free_per_day) * inventory_mult
    tot_v = total_variance(symbol, seconds, now, events)
    fair = event_conditional_fair_price(
        kind, forward, strike, tot_v, jump_var, mean_tanh, p_hint_up, truth, real_prob
    )
    return fair * (1 + effective_spread(pin_of(events, symbol))) / market.UNIT


def bid_per_unit_event(
    kind: str,
    symbol: str,
    spot: float,
    strike: float,
    seconds: float,
    now: float = 0.0,
    events=(),
    *,
    risk_free_per_day: float = market.BASE_RISK_FREE_PER_DAY,
    p_hint_up: float = 0.5,
    truth: float = 0.5,
    real_prob: float = 1.0,
    mean_tanh: float = 0.0,
    jump_var: float = 0.0,
    inventory_mult: float = 1.0,
) -> float:
    """イベント擬似板の事後確率と在庫調整を織り込んだ 1 口あたり売値（#441）。"""
    forward = spot * forward_factor(symbol, seconds, risk_free_per_day) * inventory_mult
    tot_v = total_variance(symbol, seconds, now, events)
    fair = event_conditional_fair_price(
        kind, forward, strike, tot_v, jump_var, mean_tanh, p_hint_up, truth, real_prob
    )
    return fair * (1 - effective_spread(pin_of(events, symbol))) / market.UNIT


STRIKE_BY_SYMBOL = dict(_CFG.strike_by_symbol)  # 目標割合を省略したときの、銘柄ごとのずれ（6時間の値動きの約1〜1.5倍）
MAX_TARGET_PCT = _CFG.max_target_pct  # 目標割合（%）のコマンド上の最大幅（±MAX_TARGET_PCT）


def is_valid_strike_pct(pct: float) -> bool:
    """目標割合（小数表記）が開区間 (-1, 1) の有限値かどうか（K <= 0 による対数・ゼロ割りエラーを防ぐ）。"""
    return math.isfinite(pct) and -1.0 < pct < 1.0


def is_reachable_strike(kind: str, strike: float) -> bool:
    """価格上下限（MIN_PRICE..MAX_PRICE）の範囲内でイン・ザ・マネーになり得る権利行使価格か（#312）。"""
    if kind == CALL:
        return 0 < strike < market.MAX_PRICE
    return strike > market.MIN_PRICE


def forward_factor(symbol: str, seconds: float, risk_free_per_day: float = market.BASE_RISK_FREE_PER_DAY) -> float:
    """満期 seconds 秒後までの期待成長率倍率 exp(μ_i · T)（#312）。"""
    mu_per_day = market.drift_per_day(market.BY_KEY[symbol], risk_free_per_day)
    return math.exp(mu_per_day * max(0.0, seconds) / 86400.0)


def units_for_budget(amount: int, per_unit: float) -> Outcome[int]:
    """1口あたり単価の精度下限と口数の安全上限を検証し、budget で扱える口数を返す。

    amount <= 0 は 0 口（#467）。per_unit が極小の正値で amount / per_unit が inf になる場合も、
    OverflowError を送出せず option_price_underflow を返す。
    """
    if amount <= 0:
        return True, 0
    if not math.isfinite(per_unit) or per_unit <= 0:
        return False, fail("option_price_underflow")
    quotient = amount / per_unit
    if not math.isfinite(quotient):
        return False, fail("option_price_underflow")
    units = int(quotient)
    if units > MAX_UNITS:
        return False, fail("option_price_underflow")
    return True, units


def preview_moves(kind: str, strike_pct: float) -> tuple[float, float]:
    """注文時の試算・確認表示に使う2つの価格変動幅（符号なし割合）。

    - ITM（strike_pct < 0）: 0%（現在値のまま）と 10%（すでに損益が発生するため 0% から示す）
    - 0%〜20%未満: 従来の 10% と 20%
    - 20%以上: 行使価格を超える変動幅（プットで -100% 以上にならないよう上限 1.0 未満に収める）
    """
    if strike_pct < 0:
        return (0.0, 0.10)
    if strike_pct < 0.20:
        return (0.10, 0.20)
    if kind == PUT and strike_pct >= 0.85:
        rem = 1.0 - strike_pct
        return (round(strike_pct + rem * 0.4, 4), round(strike_pct + rem * 0.8, 4))
    return (round(strike_pct + 0.05, 4), round(strike_pct + 0.15, 4))


def default_strike_pct(symbol: str) -> float:
    """目標割合を省略したときの、その銘柄の権利行使価格のずれ（割合）。"""
    return STRIKE_BY_SYMBOL.get(symbol, STRIKE_OTM)


def strike_for(kind: str, spot: float, pct: float | None = None) -> float:
    """買った時点の価格から決まる、権利行使価格（小数2桁）。

    低価格帯で 0.0 に丸まる場合も 0.01 以上に収め、fair_price の log(spot / strike) が
    ゼロ割りにならないようにする（#467）。
    """
    pct = STRIKE_OTM if pct is None else pct
    strike = round(spot * (1 + pct if kind == CALL else 1 - pct), 2)
    return max(strike, 0.01)


def ask_per_unit(
    kind: str,
    symbol: str,
    spot: float,
    strike: float,
    seconds: float,
    now: float = 0.0,
    events=(),
    *,
    risk_free_per_day: float = market.BASE_RISK_FREE_PER_DAY,
) -> float:
    """買うときの、1口あたりの値段（ペリカ）。フォワード価格での公正価格 +SPREAD（#155・#312）。1口 = 1枚の 1/UNIT。"""
    forward = spot * forward_factor(symbol, seconds, risk_free_per_day)
    fair = fair_price(kind, forward, strike, total_variance(symbol, seconds, now, events))
    return fair * (1 + effective_spread(pin_of(events, symbol))) / market.UNIT


def bid_per_unit(
    kind: str,
    symbol: str,
    spot: float,
    strike: float,
    seconds: float,
    now: float = 0.0,
    events=(),
    *,
    risk_free_per_day: float = market.BASE_RISK_FREE_PER_DAY,
) -> float:
    """売るときの、1口あたりの値段（ペリカ）。フォワード価格での公正価格 −SPREAD（#155・#312）。"""
    forward = spot * forward_factor(symbol, seconds, risk_free_per_day)
    fair = fair_price(kind, forward, strike, total_variance(symbol, seconds, now, events))
    return fair * (1 - effective_spread(pin_of(events, symbol))) / market.UNIT


def intrinsic(kind: str, units: int, spot: float, strike: float) -> int:
    """満期の配当（上限をかける前）。"""
    per = max(0.0, spot - strike) if kind == CALL else max(0.0, strike - spot)
    return int(per * units / market.UNIT)


# ---- ペア・ワラント（銘柄 A が、銘柄 B より上がると当たる。Margrabe の交換オプション）----
def pair_variance(a: str, b: str, seconds: float, now: float = 0.0, events=()) -> float:
    """A と B の値動きの差（相対ボラティリティ）の、満期までの分散の合計。

    1分ごとは Σ_AA + Σ_BB − 2Σ_AB（連動が強いほど小さい）。有事（同じ向きに、銘柄ごとの大きさで動く）の差と、
    市場イベント（その銘柄の揺れが m 倍）の分も足す。
    """
    ticks = max(0.0, seconds) / TICK_SECONDS
    symbols = [s.key for s in market.SYMBOLS]
    ia, ib = symbols.index(a), symbols.index(b)
    cov = market.COVARIANCE
    saa, sbb, sab = cov[ia][ia], cov[ib][ib], cov[ia][ib]
    lo, hi = market.EVENT_RANGE
    mean_sq = (hi**3 - lo**3) / (3 * (hi - lo))

    def scale(k: str) -> float:
        return min(market.EVENT_SCALE_MAX, market.BY_KEY[k].sigma / market.CS.sigma)

    jump = market.EVENT_PROB * mean_sq * (scale(a) - scale(b)) ** 2
    total = ticks * (saa + sbb - 2 * sab + jump)
    # #155: PIN 逆選択分散（A・B どちらかの噂ジャンプも相対ボラティリティに効く）
    total += ticks * rumor.pin_variance_per_tick(len(symbols)) * (pin_of(events, a) + pin_of(events, b))
    if a != b and not any(
        "jump_var" not in ev and "pin" not in ev and ev["symbol"] in (a, b) for ev in events
    ):  # A・B に予告がない間は、将来の予告の期待を織り込む（同じ銘柄どうしは、差が 0）
        weight = market_events.expected_event_ticks(seconds, TICK_SECONDS)
        m = market_events.FACTOR
        total += weight * ((m * m - 1) * saa - 2 * (m - 1) * sab) + weight * ((m * m - 1) * sbb - 2 * (m - 1) * sab)
    for ev in events:
        if "jump_var" in ev:  # 決算の発表（A と B は独立に動くので、どちらの分も差の分散に足される）
            if ev["symbol"] in (a, b) and now < ev["jump_at"] <= now + seconds:
                total += ev["jump_var"]
            continue
        if "pin" in ev:  # PIN の通知（分散は上で一括で足した）
            continue
        m, weight = ev["factor"], market_events.extra_variance_ticks(ev, now, seconds, TICK_SECONDS)
        if ev["symbol"] == a:
            total += weight * ((m * m - 1) * saa - 2 * (m - 1) * sab)
        elif ev["symbol"] == b:
            total += weight * ((m * m - 1) * sbb - 2 * (m - 1) * sab)
    return max(total, 0.0)


def pair_fair_rate(rel_a: float, rel_b: float, variance: float) -> float:
    """ペア・ワラントの公正価格（想定元本 1 あたり）。rel_a・rel_b は、買った時点を 1 とした、いまの A・B の価格。

    交換オプション max(0, A_T − B_T) の Margrabe の式。比 A/B に対する、金利 0 のコールと同じ形になる。
    """
    return fair_price(CALL, rel_a, rel_b, variance)


def pair_ask_rate(
    a: str,
    b: str,
    seconds: float,
    now: float = 0.0,
    events=(),
    *,
    risk_free_per_day: float = market.BASE_RISK_FREE_PER_DAY,
    mult_a: float = 1.0,
    mult_b: float = 1.0,
) -> float:
    """買うときの、想定元本 1 ペリカあたりの値段（買った直後。A も B も 1）。各銘柄のフォワード倍率とイベント板倍率を反映（#155・#312・#441）。"""
    spread = effective_spread(max(pin_of(events, a), pin_of(events, b)))
    fa = forward_factor(a, seconds, risk_free_per_day) * mult_a
    fb = forward_factor(b, seconds, risk_free_per_day) * mult_b
    return pair_fair_rate(fa, fb, pair_variance(a, b, seconds, now, events)) * (1 + spread)


def pair_bid_rate(
    a: str,
    b: str,
    rel_a: float,
    rel_b: float,
    seconds: float,
    now: float = 0.0,
    events=(),
    *,
    risk_free_per_day: float = market.BASE_RISK_FREE_PER_DAY,
    mult_a: float = 1.0,
    mult_b: float = 1.0,
) -> float:
    """売るときの、想定元本 1 ペリカあたりの値段（いまの相対価格に各銘柄のフォワード倍率とイベント板倍率を反映・#155・#312・#441）。"""
    spread = effective_spread(max(pin_of(events, a), pin_of(events, b)))
    fa = rel_a * forward_factor(a, seconds, risk_free_per_day) * mult_a
    fb = rel_b * forward_factor(b, seconds, risk_free_per_day) * mult_b
    return pair_fair_rate(fa, fb, pair_variance(a, b, seconds, now, events)) * (1 - spread)


def pair_intrinsic(notional: int, a0: float, b0: float, a_t: float, b_t: float) -> int:
    """満期の配当（上限をかける前）: 想定元本 × max(0, A の上昇率 − B の上昇率)。"""
    return int(notional * max(0.0, a_t / a0 - b_t / b0))


def margin_rate_for(variance: float) -> float:
    """総分散 variance に応じた変動バッファ率 max(MARGIN_RATE, MARGIN_VOL_K * √variance)。"""
    return max(MARGIN_RATE, MARGIN_VOL_K * math.sqrt(max(0.0, variance)))


def margin_per_share(kind: str, spot: float, strike: float, variance: float) -> float:
    """オプション売りの、1枚あたりの必要証拠金（価格単位）:

    現在の本源的価値 + max(変動バッファ率 × 現在値 − OTM距離, 非ゼロの下限フロア)
    下限フロアは min(spot, strike) × MARGIN_FLOOR_RATE（OTMコールは spot 基準、OTMプットは strike 基準）。
    """
    intrinsic_val = max(0.0, spot - strike) if kind == CALL else max(0.0, strike - spot)
    otm_dist = max(0.0, strike - spot) if kind == CALL else max(0.0, spot - strike)
    buffer = margin_rate_for(variance) * spot
    floor = MARGIN_FLOOR_RATE * min(spot, strike)
    return intrinsic_val + max(buffer - otm_dist, floor)


def margin_per_unit(
    kind: str, symbol: str, spot: float, strike: float, seconds: float, now: float = 0.0, events=()
) -> float:
    """オプション売りの、1口あたりの必要証拠金（ペリカ）。"""
    variance = total_variance(symbol, seconds, now, events)
    return margin_per_share(kind, spot, strike, variance) / market.UNIT


def margin_elevation_kind(
    kind: str, symbol: str, spot: float, strike: float, seconds: float, now: float = 0.0, events=()
) -> str | None:
    """平時より高い証拠金率が実際に効いているなら要因キー（'earnings' / 'volatility'）、そうでなければ None。"""
    variance = total_variance(symbol, seconds, now, events)
    rate = margin_rate_for(variance)
    if rate <= MARGIN_RATE:
        return None
    otm_dist = max(0.0, strike - spot) if kind == CALL else max(0.0, spot - strike)
    if rate * spot - otm_dist <= MARGIN_FLOOR_RATE * min(spot, strike):
        return None
    if any("jump_var" in ev and ev["symbol"] == symbol and now < ev["jump_at"] <= now + seconds for ev in events):
        return "earnings"
    return "volatility"


def name_of(row) -> str:
    """表示用の名前（買いは種類の名前、売りは「コール売り」など）。"""
    return SHORT_NAMES[row["kind"]] if row["side"] == "short" else KINDS[row["kind"]][0]
