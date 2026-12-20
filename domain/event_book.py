"""イベント時の全参加者共通な連続二面擬似板（#441）。Discord と DB に依存しない純粋なロジック。

決算（告知〜発表）・噂（情報漏洩開始〜発動・解決）の期間中だけ、全ユーザー・全サーバー共通の
連続二面擬似板を適用する。新しい実行時乱数は一切使わず、すべての状態遷移は決定論的である。

数理モデルの要点:
1. 条件付き公正価値:
   現行のジャンプ倍率 Z(D, s) = exp(D·ln(1+s)) / cosh(ln(1+s)) = 1 + D·tanh(ln(1+s)) と
   共通シグナル精度 q（決算: SHOP_TRUTH=0.65、噂: MEMO_TRUTH=0.62）および本物確率 p_real から、
   ヒント条件付きの期待優位幅 δ = p_real · (2q - 1) · E[tanh(ln(1+s))] を厳密に算出する。
   F_H+ = S_0·(1 + δ), F_H- = S_0·(1 - δ)。
2. 情報状態（事後対数オッズ L）:
   通常注文フロー尺度 Q_N = c_N · E_global（ペリカ）と構造 PIN パラメータ x = λ_I / (2λ_N) から、
   情報インパクト係数 α = ln(1 + 2x) / Q_N [1/ペリカ] を定義する。
   符号付き注文想定元本 q（買い > 0, 売り < 0）により dL = α·dq、事後確率 p(H=+1) = σ(L)。
   条件付き mid は M(L) = S_0 · (1 + δ · tanh(L/2)) で常に [F_H-, F_H+] に収まる。
   L は時間経過では減衰させない（イベント解決時に確定）。
3. CARA-Normal 在庫価格付けと資金調達逼迫（在庫 I_MM）:
   仮想 MM 在庫 I_MM（ペリカ; 買い注文 +q で I_MM は -q 変化）に対し、
   対象銘柄のイベント分散 Σ_event = σ_day²·T_hold + σ_jump² と
   キャリー＋流動性逼迫コスト (r_t + β_liq·max(0, r_eff - r_t))·T_hold を
   リスク許容量 W_risk = ρ_E · E_global で割った係数 λ_inv [1/ペリカ] を用いる。
   在庫プレミアムは κ_inv · tanh(-λ_inv · I_MM / κ_inv) として有界・対称・厳密単調に保ち、
   無注文時間は半減期 τ_{1/2} の指数減衰で決定論的に回復させる。
4. 積分約定価格:
   限界価格比 f(q') = 1 + δ·tanh(L(q')/2) + κ_inv·tanh(-λ_inv·I_MM(q')/κ_inv) を
   [0, q] で閉形式積分し、数量加重平均約定価格 P_exec = S_0 · (1/q)∫_0^q f(q') dq' を求める。
   同一時刻・同一市場状態なら一括注文と分割注文の加重平均約定価格は厳密に一致する。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from domain import earnings, market, rumor, thermostat
from domain.ports import get_catalogs

_CFG = get_catalogs().market().event_book

NORMAL_FLOW_RATIO = _CFG.normal_flow_ratio
RISK_CAPACITY_RATIO = _CFG.risk_capacity_ratio
INVENTORY_CAP_MULT = _CFG.inventory_cap_mult
MAX_INVENTORY_IMPACT = _CFG.max_inventory_impact
RESILIENCE_HALF_LIFE_MIN = _CFG.resilience_half_life_min
HOLDING_HORIZON_HOURS = _CFG.holding_horizon_hours
LIQUIDITY_STRESS_WEIGHT = _CFG.liquidity_stress_weight
OPTION_MIN_DELTA = _CFG.option_min_delta
ACTIVE_GUILD_DAYS = _CFG.active_guild_days
KEEP_DAYS = _CFG.keep_days


@dataclass(frozen=True)
class BookParams:
    """擬似板の構造パラメータ（感度分析・テスト用に差し替え可能）。"""

    normal_flow_ratio: float = NORMAL_FLOW_RATIO
    risk_capacity_ratio: float = RISK_CAPACITY_RATIO
    inventory_cap_mult: float = INVENTORY_CAP_MULT
    max_inventory_impact: float = MAX_INVENTORY_IMPACT
    resilience_half_life_min: float = RESILIENCE_HALF_LIFE_MIN
    holding_horizon_hours: float = HOLDING_HORIZON_HOURS
    liquidity_stress_weight: float = LIQUIDITY_STRESS_WEIGHT
    option_min_delta: float = OPTION_MIN_DELTA


DEFAULT_PARAMS = BookParams()


@dataclass(frozen=True)
class EventSignalSpec:
    """アクティブな方向シグナル付きイベントの数理仕様（銘柄単位）。"""

    event_key: str
    symbol: str
    kind: str  # "earnings" | "rumor" | "combined"
    edge: float  # 条件付き期待優位幅 δ（F_H± = S_0 (1 ± δ)）
    mean_tanh: float  # 本物ジャンプ時の E[tanh(ln(1+s))]
    truth: float  # 共通ヒントの一致率 q
    real_prob: float  # 本物確率 p_real
    pin_x: float  # 構造 PIN パラメータ x = λ_I / (2λ_N)
    jump_var: float  # イベント対数ジャンプ分散 σ_jump²
    remaining_seconds: float  # 推定残存時間（秒）


@dataclass(frozen=True)
class LiquidityContext:
    """全サーバー集約の経済規模・金利・流動性逼迫コンテキスト。"""

    e_global: float = float(thermostat.E_MIN)
    r_t: float = market.BASE_RISK_FREE_PER_DAY
    r_eff: float = market.BASE_RISK_FREE_PER_DAY


@dataclass(frozen=True)
class BookState:
    """イベント・銘柄単位の全サーバー共通擬似板状態。"""

    log_odds: float = 0.0  # 事後対数オッズ L（時間減衰しない）
    inventory: float = 0.0  # 仮想 MM 在庫 I_MM [ペリカ]（買いで減少、売りで増加）
    updated_at: float = 0.0


@dataclass(frozen=True)
class QuoteResult:
    """連続擬似板による約定見積もり・更新後状態。"""

    spot: float
    exec_price: float
    marginal_before: float
    marginal_after: float
    avg_multiplier: float
    signed_notional: float
    next_state: BookState
    posterior_up_before: float
    posterior_up_after: float
    posterior_up_avg: float
    inventory_mult_avg: float


def _mean_tanh_uniform(lo: float, hi: float, n: int = 200) -> float:
    """size ~ Uniform(lo, hi) のときの E[tanh(ln(1+size))] を中点則で厳密近似する。"""
    if hi <= lo:
        return math.tanh(math.log1p(lo))
    return sum(math.tanh(math.log1p(lo + (hi - lo) * (i + 0.5) / n)) for i in range(n)) / n


def earnings_mean_tanh() -> float:
    """決算ジャンプの E[tanh(ln(1+size))]（通常と大サプライズの混合）。"""
    return (1.0 - earnings.SURPRISE_PROB) * _mean_tanh_uniform(*earnings.SIZE_RANGE) + (
        earnings.SURPRISE_PROB * _mean_tanh_uniform(*earnings.SURPRISE_RANGE)
    )


def rumor_mean_tanh() -> float:
    """本物の噂ジャンプの E[tanh(ln(1+size))]。"""
    return _mean_tanh_uniform(*rumor.SIZE_RANGE)


def earnings_conditional_edge(truth: float = earnings.SHOP_TRUTH) -> float:
    """決算メモの条件付き期待優位幅 δ = (2q - 1) · E[tanh(ln(1+size))]（約 5.18〜5.21%）。"""
    return max(0.0, (2.0 * truth - 1.0) * earnings_mean_tanh())


def rumor_conditional_edge(truth: float = rumor.MEMO_TRUTH, real_prob: float = rumor.REAL_PROB) -> float:
    """噂メモの条件付き期待優位幅 δ = p_real · (2q - 1) · E[tanh(ln(1+size))]（約 1.29%）。"""
    return max(0.0, real_prob * (2.0 * truth - 1.0) * rumor_mean_tanh())


def earnings_spec(symbol: str, release_at: float, now: float) -> EventSignalSpec:
    """告知済み・未発表の決算イベント仕様を作る。"""
    mt = earnings_mean_tanh()
    truth = earnings.SHOP_TRUTH
    return EventSignalSpec(
        event_key=f"earnings:{symbol}:{int(release_at)}",
        symbol=symbol,
        kind="earnings",
        edge=max(0.0, (2.0 * truth - 1.0) * mt),
        mean_tanh=mt,
        truth=truth,
        real_prob=1.0,
        pin_x=rumor.EARNINGS_X,
        jump_var=earnings.jump_variance(),
        remaining_seconds=max(60.0, release_at - now),
    )


def rumor_spec(symbol: str, leak_ts: float, now: float) -> EventSignalSpec:
    """情報漏洩中の噂イベント仕様を作る（発動時刻 jump_at は非公開のため平均待ち時間を使う）。"""
    mt = rumor_mean_tanh()
    truth = rumor.MEMO_TRUTH
    real_prob = rumor.REAL_PROB
    del now  # jump_at をリークさせないよう期待残存時間は平均待ち時間を使う
    return EventSignalSpec(
        event_key=f"rumor:{symbol}:{int(leak_ts)}",
        symbol=symbol,
        kind="rumor",
        edge=max(0.0, real_prob * (2.0 * truth - 1.0) * mt),
        mean_tanh=mt,
        truth=truth,
        real_prob=real_prob,
        pin_x=rumor.LEAK_X,
        jump_var=rumor.jump_log_second_moment(),
        remaining_seconds=rumor.MEAN_LEAK_HOURS * 3600.0,
    )


def combine_specs(symbol: str, specs: Sequence[EventSignalSpec]) -> EventSignalSpec | None:
    """同一銘柄でアクティブなイベント仕様を 1 つに統合する。空なら None。"""
    if not specs:
        return None
    if len(specs) == 1:
        return specs[0]
    ordered = sorted(specs, key=lambda s: s.event_key)
    total_edge = min(0.25, sum(s.edge for s in ordered))
    total_jump_var = sum(s.jump_var for s in ordered)
    total_x = sum(s.pin_x for s in ordered)
    dominant = max(ordered, key=lambda s: s.edge)
    return EventSignalSpec(
        event_key="combined:" + "+".join(s.event_key for s in ordered),
        symbol=symbol,
        kind="combined",
        edge=total_edge,
        mean_tanh=dominant.mean_tanh,
        truth=dominant.truth,
        real_prob=dominant.real_prob,
        pin_x=total_x,
        jump_var=total_jump_var,
        remaining_seconds=min(s.remaining_seconds for s in ordered),
    )


def _log_cosh(u: float) -> float:
    """オーバーフロー安全な ln(cosh(u))。"""
    au = abs(u)
    return au + math.log1p(math.exp(-2.0 * au)) - math.log(2.0)


def _avg_tanh(b: float, a: float, q: float) -> float:
    """(1/q) ∫_0^q tanh(b + a·x) dx の厳密閉形式。|a·q| 極小時は中点則で桁落ちを防ぐ。"""
    aq = a * q
    if abs(aq) <= 1e-9:
        return math.tanh(b + 0.5 * aq)
    return (_log_cosh(b + aq) - _log_cosh(b)) / aq


def posterior_up(log_odds: float) -> float:
    """事後対数オッズ L から p(H = +1 | flow) = 1 / (1 + exp(-L)) を安全に計算する。"""
    if log_odds >= 0:
        return 1.0 / (1.0 + math.exp(-log_odds))
    e = math.exp(log_odds)
    return e / (1.0 + e)


def decay_inventory(state: BookState, now: float, params: BookParams = DEFAULT_PARAMS) -> BookState:
    """無注文時間の決定論的 resilience で在庫 I_MM のみを指数減衰させる（log_odds は維持）。"""
    if state.updated_at <= 0.0 or now <= state.updated_at:
        return BookState(log_odds=state.log_odds, inventory=state.inventory, updated_at=max(now, state.updated_at))
    dt_min = (now - state.updated_at) / 60.0
    factor = math.exp(-math.log(2.0) * dt_min / params.resilience_half_life_min)
    return BookState(log_odds=state.log_odds, inventory=state.inventory * factor, updated_at=now)


def _symbol_daily_variance(symbol: str) -> float:
    """対象銘柄の平時＋有事の 1 日あたり対数分散。"""
    idx = [s.key for s in market.SYMBOLS].index(symbol)
    base_per_min = market.COVARIANCE[idx][idx]
    lo, hi = market.EVENT_RANGE
    mean_sq = (hi**3 - lo**3) / (3.0 * (hi - lo))
    scale = min(market.EVENT_SCALE_MAX, market.BY_KEY[symbol].sigma / market.CS.sigma)
    event_per_min = market.EVENT_PROB * mean_sq * scale * scale
    return (base_per_min + event_per_min) * 1440.0


def info_slope(spec: EventSignalSpec, liq: LiquidityContext, params: BookParams = DEFAULT_PARAMS) -> float:
    """情報更新係数 α_info = ln(1 + 2x) / (c_N · E_global) [1/ペリカ]。"""
    e_global = max(float(thermostat.E_MIN), float(liq.e_global))
    q_normal = params.normal_flow_ratio * e_global
    return math.log1p(2.0 * max(0.0, spec.pin_x)) / q_normal


def inventory_slope(spec: EventSignalSpec, liq: LiquidityContext, params: BookParams = DEFAULT_PARAMS) -> float:
    """CARA-Normal 在庫インパクト係数 λ_inv [1/ペリカ]。

    λ_inv = (Σ_event + (r_t + β_liq·max(0, r_eff - r_t))·T_hold) / (ρ_E · E_global)
    """
    e_global = max(float(thermostat.E_MIN), float(liq.e_global))
    w_risk = params.risk_capacity_ratio * e_global
    t_hold_days = min(max(spec.remaining_seconds / 86400.0, 1.0 / 1440.0), params.holding_horizon_hours / 24.0)
    sigma_event = _symbol_daily_variance(spec.symbol) * t_hold_days + max(0.0, spec.jump_var)
    carry = max(0.0, liq.r_t) + params.liquidity_stress_weight * max(0.0, liq.r_eff - liq.r_t)
    return (sigma_event + carry * t_hold_days) / w_risk


def inventory_cap(spec: EventSignalSpec, params: BookParams = DEFAULT_PARAMS) -> float:
    """在庫プレミアムの有界幅 κ_inv（基準価格比）。"""
    return min(params.max_inventory_impact, params.inventory_cap_mult * spec.edge)


def marginal_multiplier(
    state: BookState,
    spec: EventSignalSpec,
    liq: LiquidityContext,
    params: BookParams = DEFAULT_PARAMS,
) -> float:
    """現在の板状態 (L, I_MM) における限界相対価格倍率 f(L, I_MM) = P_marg / S_0。

    L = 0, I_MM = 0 なら厳密に 1.0。
    """
    info_term = spec.edge * math.tanh(0.5 * state.log_odds)
    kappa = inventory_cap(spec, params)
    if kappa > 0.0:
        lam = inventory_slope(spec, liq, params)
        inv_term = kappa * math.tanh(-lam * state.inventory / kappa)
    else:
        inv_term = 0.0
    return max(0.05, 1.0 + info_term + inv_term)


def execution_quote(
    spot: float,
    signed_notional: float,
    state: BookState,
    spec: EventSignalSpec,
    liq: LiquidityContext,
    now: float,
    params: BookParams = DEFAULT_PARAMS,
) -> QuoteResult:
    """符号付き想定元本 signed_notional（買い > 0, 売り < 0、ペリカ）を連続擬似板で積分約定する。

    - 無注文時間の在庫減衰を先に適用する。
    - signed_notional == 0 のときは限界価格（L=0, I=0 なら厳密に spot）を返し、状態は減衰のみ反映。
    - 同一時刻・同一市場状態では一括注文と分割注文の加重平均約定価格が厳密に一致する。
    """
    decayed = decay_inventory(state, now, params)
    alpha = info_slope(spec, liq, params)
    kappa = inventory_cap(spec, params)
    lam = inventory_slope(spec, liq, params)

    marg_before_mult = marginal_multiplier(decayed, spec, liq, params)
    p_before = posterior_up(decayed.log_odds)

    next_state = BookState(
        log_odds=decayed.log_odds + alpha * signed_notional,
        inventory=decayed.inventory - signed_notional,
        updated_at=now,
    )
    marg_after_mult = marginal_multiplier(next_state, spec, liq, params)
    p_after = posterior_up(next_state.log_odds)

    avg_info_tanh = _avg_tanh(0.5 * decayed.log_odds, 0.5 * alpha, signed_notional)
    if kappa > 0.0:
        avg_inv_tanh = _avg_tanh(-lam * decayed.inventory / kappa, lam / kappa, signed_notional)
        inv_shift_avg = kappa * avg_inv_tanh
    else:
        inv_shift_avg = 0.0

    avg_mult = max(0.05, 1.0 + spec.edge * avg_info_tanh + inv_shift_avg)
    p_avg = 0.5 * (1.0 + avg_info_tanh)

    return QuoteResult(
        spot=spot,
        exec_price=max(0.01, spot * avg_mult),
        marginal_before=max(0.01, spot * marg_before_mult),
        marginal_after=max(0.01, spot * marg_after_mult),
        avg_multiplier=avg_mult,
        signed_notional=signed_notional,
        next_state=next_state,
        posterior_up_before=p_before,
        posterior_up_after=p_after,
        posterior_up_avg=p_avg,
        inventory_mult_avg=max(0.05, 1.0 + inv_shift_avg),
    )


def spot_buy_quote(
    amount: int,
    spot: float,
    spread: float,
    state: BookState,
    spec: EventSignalSpec,
    liq: LiquidityContext,
    now: float,
    params: BookParams = DEFAULT_PARAMS,
) -> tuple[int, int, int, QuoteResult]:
    """予算 amount ペリカで買える最大口数と (units, total, fee, quote) を二分探索で厳密に求める。"""
    if amount <= 0 or spot <= 0:
        zero_q = execution_quote(spot, 0.0, state, spec, liq, now, params)
        return 0, 0, 0, zero_q

    def cost_for(u: int) -> tuple[int, int, QuoteResult]:
        q_notional = u * spot / market.UNIT
        qr = execution_quote(spot, q_notional, state, spec, liq, now, params)
        gross = u * qr.exec_price / market.UNIT
        fee = math.ceil(round(gross * (market.FEE_RATE + spread), 6))
        total = math.ceil(round(gross, 6)) + fee
        return total, fee, qr

    # まず下限価格での上界を見積もり、total > amount になるまで指数探索
    hi = max(1, int(amount * market.UNIT / max(0.01, spot * 0.5)))
    while cost_for(hi)[0] <= amount:
        hi *= 2
    lo = 0
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if cost_for(mid)[0] <= amount:
            lo = mid
        else:
            hi = mid - 1
    if lo < 1:
        zero_q = execution_quote(spot, 0.0, state, spec, liq, now, params)
        return 0, 0, 0, zero_q
    total, fee, qr = cost_for(lo)
    return lo, total, fee, qr


def option_direction_sign(kind: str, action: str) -> int:
    """オプション取引の原資産方向符号（+1: 原資産買い方向 / -1: 原資産売り方向）。

    action は "buy"（新規買い）, "sell"（買い建玉の途中売却）,
    "write"（新規売り）, "buyback"（売り建玉の買い戻し）。
    """
    is_bullish = (kind == "call" and action in ("buy", "buyback")) or (
        kind == "put" and action in ("sell", "write")
    )
    return 1 if is_bullish else -1


def option_delta_magnitude(kind: str, forward: float, strike: float, variance: float) -> float:
    """ヨーロピアンオプションの |Δ| ∈ [0, 1]。"""
    if forward <= 0 or strike <= 0:
        return 0.5
    if variance <= 1e-12:
        if kind == "call":
            return 1.0 if forward > strike else 0.0
        return 1.0 if strike > forward else 0.0
    root = math.sqrt(variance)
    d1 = (math.log(forward / strike) + 0.5 * variance) / root
    phi_d1 = 0.5 * (1.0 + math.erf(d1 / math.sqrt(2.0)))
    return phi_d1 if kind == "call" else (1.0 - phi_d1)


def equivalent_option_notional(
    kind: str,
    action: str,
    spot: float,
    forward: float,
    strike: float,
    units: int,
    variance: float,
    params: BookParams = DEFAULT_PARAMS,
) -> float:
    """オプション取引のデルタ等価な符号付き想定元本（ペリカ）。

    ディープ OTM 大量購入による迂回を防ぐため、|Δ| に下限 option_min_delta を設ける。
    """
    if units <= 0 or spot <= 0:
        return 0.0
    sign = option_direction_sign(kind, action)
    eff_delta = max(params.option_min_delta, option_delta_magnitude(kind, forward, strike, variance))
    return sign * eff_delta * (units * spot / market.UNIT)


def equivalent_pair_notional(
    action: str,
    notional: int,
    rel_a: float,
    rel_b: float,
    variance: float,
    params: BookParams = DEFAULT_PARAMS,
) -> tuple[float, float]:
    """ペア・ワラント（A > B で勝ち）の銘柄 A・B それぞれのデルタ等価な符号付き想定元本 (q_a, q_b)。"""
    if notional <= 0 or rel_a <= 0 or rel_b <= 0:
        return 0.0, 0.0
    sign = 1 if action == "buy" else -1
    eff_delta = max(params.option_min_delta, option_delta_magnitude("call", rel_a, rel_b, variance))
    q = sign * eff_delta * float(notional)
    return q, -q
