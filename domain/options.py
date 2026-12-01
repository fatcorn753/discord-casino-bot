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

MARGIN_RATE = _CFG.margin_rate  # オプション売りの証拠金（行使価格 × 口数 の、この割合を、売るときに預ける）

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
        return spot * phi(d1) - strike * phi(d2)
    return strike * phi(-d2) - spot * phi(-d1)


STRIKE_BY_SYMBOL = dict(_CFG.strike_by_symbol)  # 目標割合を省略したときの、銘柄ごとのずれ（6時間の値動きの約1〜1.5倍）
MAX_TARGET_PCT = _CFG.max_target_pct  # 目標割合（%）の上限


def default_strike_pct(symbol: str) -> float:
    """目標割合を省略したときの、その銘柄の権利行使価格のずれ（割合）。"""
    return STRIKE_BY_SYMBOL.get(symbol, STRIKE_OTM)


def strike_for(kind: str, spot: float, pct: float | None = None) -> float:
    """買った時点の価格から決まる、権利行使価格（小数2桁）。"""
    pct = STRIKE_OTM if pct is None else pct
    return round(spot * (1 + pct if kind == CALL else 1 - pct), 2)


def ask_per_unit(
    kind: str, symbol: str, spot: float, strike: float, seconds: float, now: float = 0.0, events=()
) -> float:
    """買うときの、1口あたりの値段（ペリカ）。公正価格 +SPREAD（情報漏洩度が高い銘柄はさらに上乗せ・#155）。1口 = 1枚の 1/UNIT。"""
    fair = fair_price(kind, spot, strike, total_variance(symbol, seconds, now, events))
    return fair * (1 + effective_spread(pin_of(events, symbol))) / market.UNIT


def bid_per_unit(
    kind: str, symbol: str, spot: float, strike: float, seconds: float, now: float = 0.0, events=()
) -> float:
    """売るときの、1口あたりの値段（ペリカ）。公正価格 −SPREAD（#155 の上乗せあり）。"""
    fair = fair_price(kind, spot, strike, total_variance(symbol, seconds, now, events))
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


def pair_ask_rate(a: str, b: str, seconds: float, now: float = 0.0, events=()) -> float:
    """買うときの、想定元本 1 ペリカあたりの値段（買った直後。A も B も 1）。公正価格 +SPREAD（#155 の上乗せあり）。"""
    spread = effective_spread(max(pin_of(events, a), pin_of(events, b)))
    return pair_fair_rate(1.0, 1.0, pair_variance(a, b, seconds, now, events)) * (1 + spread)


def pair_bid_rate(a: str, b: str, rel_a: float, rel_b: float, seconds: float, now: float = 0.0, events=()) -> float:
    """売るときの、想定元本 1 ペリカあたりの値段（いまの相対価格で）。公正価格 −SPREAD（#155 の上乗せあり）。"""
    spread = effective_spread(max(pin_of(events, a), pin_of(events, b)))
    return pair_fair_rate(rel_a, rel_b, pair_variance(a, b, seconds, now, events)) * (1 - spread)


def pair_intrinsic(notional: int, a0: float, b0: float, a_t: float, b_t: float) -> int:
    """満期の配当（上限をかける前）: 想定元本 × max(0, A の上昇率 − B の上昇率)。"""
    return int(notional * max(0.0, a_t / a0 - b_t / b0))


def margin_per_unit(strike: float) -> float:
    """オプション売りの、1口あたりの証拠金（ペリカ）。"""
    return MARGIN_RATE * strike / market.UNIT


def name_of(row) -> str:
    """表示用の名前（買いは種類の名前、売りは「コール売り」など）。"""
    return SHORT_NAMES[row["kind"]] if row["side"] == "short" else KINDS[row["kind"]][0]
