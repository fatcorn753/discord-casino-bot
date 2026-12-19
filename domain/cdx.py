"""サーバー全体 CDX トランチの数理モデル（#287: Merton 構造型 × 1ファクター・ガウス・コピュラ × HJB）。

Discord・DB に依存しない純粋ロジック。
- 原資産: エポック（既定14日）中の帝愛債務免責額（compressed）の累積 L。
- トランチ [A, D]: ペイオフ率 T(L) = min(max(L - A, 0), D - A) / (D - A) ∈ [0, 1]。
- 各債務者 i のデフォルト確率 p_i(τ): First-Passage / Barrier Merton 閉形式。
- 同時破産分布: 1ファクター・ガウス・コピュラ × 15点ガウス＝エルミート求積 × 離散畳み込み（厳密・高速）。
- 価格付け・途中売却: domain/yield_curve.py の HJB 無差別価格（Ψ(S; E)）に統合。
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from domain import market, rates, teiai, yield_curve
from domain.ports import get_catalogs

_CFG = get_catalogs().teiai().cdx

EPOCH_DAYS = _CFG.epoch_days
ATTACH_RATIO = _CFG.attach_ratio
DETACH_RATIO = _CFG.detach_ratio
MIN_AMOUNT = _CFG.min_amount
BUY_FEE_RATE = _CFG.buy_fee_rate
SELL_FEE_RATE = _CFG.sell_fee_rate
BASE_SIGMA_PER_DAY = _CFG.base_sigma_per_day
COPULA_RHO = _CFG.copula_rho
GRID_STEP = _CFG.grid_step
MIN_PAYOFF_PROB = _CFG.min_payoff_prob
BYPASS_THERMOSTAT = _CFG.bypass_thermostat

_SQRT2 = math.sqrt(2.0)
_SQRT_PI = math.sqrt(math.pi)
_SOLVE_ITERS = 80

# 15点ガウス＝エルミート求積の (ノード x_k, 重み w_k)（標準正規密度には z = √2 x_k, weight = w_k / √π を用いる）
_GH15: tuple[tuple[float, float], ...] = (
    (-4.499990707309391, 1.522475804253517e-9),
    (-3.669950373404453, 1.059115547711067e-6),
    (-2.967166927905603, 1.000044412325000e-4),
    (-2.325732486173858, 2.778068842912776e-3),
    (-1.719992575186489, 3.078003387254608e-2),
    (-1.136115585210921, 1.584889157959357e-1),
    (-0.565069583255576, 4.120286874988986e-1),
    (0.0, 5.641003087264175e-1),
    (0.565069583255576, 4.120286874988986e-1),
    (1.136115585210921, 1.584889157959357e-1),
    (1.719992575186489, 3.078003387254608e-2),
    (2.325732486173858, 2.778068842912776e-3),
    (2.967166927905603, 1.000044412325000e-4),
    (3.669950373404453, 1.059115547711067e-6),
    (4.499990707309391, 1.522475804253517e-9),
)


@dataclass(frozen=True)
class DebtorRisk:
    """CDX 評価に使うアクティブ債務者1人分のリスク要素。"""

    user_id: int
    liquid_net: float  # 流動純資産 W_i（担保余力）
    debt: float  # 帝愛への借金残高
    loss_given_default: float  # 破産時の想定帝愛免責額 L_i = max(0, debt - BANKRUPT_FLOOR)
    sigma_per_day: float  # ポートフォリオ＋基礎ボラティリティ σ_i（ペリカ/日）


def tranche_bounds(capacity: float) -> tuple[int, int]:
    """サーモスタット容量 E に連動したトランチ境界 (A, D) を返す。"""
    e = max(1.0, float(capacity))
    attach = max(1, int(round(e * ATTACH_RATIO)))
    detach = max(attach + 1, int(round(e * DETACH_RATIO)))
    return attach, detach


def tranche_payoff_rate(loss: float, attach: float, detach: float) -> float:
    """累積実現不良債権 L に対するトランチペイオフ率 T(L) ∈ [0, 1]。"""
    width = detach - attach
    if width <= 0.0:
        return 1.0 if loss >= detach else 0.0
    return max(0.0, min(1.0, (loss - attach) / width))


def norm_cdf(x: float) -> float:
    """標準正規分布の累積分布関数 Φ(x)。"""
    return 0.5 * math.erfc(-x / _SQRT2)


_LOG_SQRT_2PI = 0.5 * math.log(2.0 * math.pi)


def log_norm_cdf(z: float) -> float:
    """log Φ(z)。z が大きく負でもアンダーフローせずに評価する（#467: Merton の反射項の連続評価用）。

    z >= -36 では erfc ベースの norm_cdf が正確に非ゼロなのでそのまま対数を取る。
    それより負では Mills ratio の漸近展開 Φ(z) = φ(z)/(-z)·(1 − z⁻² + 3z⁻⁴ − 15z⁻⁶ + …) を使う
    （境界 z = -36 で両者は ~1e-11 の相対精度で一致し、不連続にならない）。
    """
    if z >= -36.0:
        return math.log(norm_cdf(z))
    inv2 = 1.0 / (z * z)
    series = 1.0 - inv2 + 3.0 * inv2 * inv2 - 15.0 * inv2 * inv2 * inv2
    return -0.5 * z * z - math.log(-z) - _LOG_SQRT_2PI + math.log(series)


def norm_ppf(p: float) -> float:
    """標準正規分布の逆累積分布関数 Φ^{-1}(p)（Acklam 有理近似、精度 ~1e-9）。"""
    p = max(1e-12, min(1.0 - 1e-12, p))
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        num = ((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]
        den = (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        return num / den
    if p <= p_high:
        q = p - 0.5
        r = q * q
        num = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        den = ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
        return num / den
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    num = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
    den = (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    return num / den


def portfolio_daily_sigma(exposures: Mapping[str, float], base_sigma: float = BASE_SIGMA_PER_DAY) -> float:
    """銘柄別エクスポージャー w_i と市場共分散行列 Σ から 1日あたりの金額ボラ σ_i を計算する。"""
    w = [float(exposures.get(sym.key, 0.0)) for sym in market.SYMBOLS]
    var_1m = 0.0
    for i, wi in enumerate(w):
        if wi == 0.0:
            continue
        row = market.COVARIANCE[i]
        var_1m += wi * sum(row[j] * wj for j, wj in enumerate(w))
    var_day = max(0.0, var_1m) * 1440.0 + max(0.0, base_sigma) ** 2
    return math.sqrt(var_day)


def merton_default_prob(
    liquid_net: float,
    debt: float,
    sigma_per_day: float,
    tau_days: float,
    *,
    barrier: float = -float(teiai.GRACE_DEBT),
    debt_rate: float = teiai.DEBT_RATE_PER_DAY,
) -> float:
    """First-Passage / Barrier Merton 閉形式による残存期間 τ 内の破産境界到達確率 p_i(τ)。"""
    x = liquid_net - barrier
    if x <= 0.0:
        return 1.0
    if tau_days <= 0.0:
        return 0.0
    sigma = max(1.0, sigma_per_day)
    mu = -max(0.0, debt) * max(0.0, debt_rate)
    s = sigma * math.sqrt(tau_days)
    term1 = norm_cdf((-x - mu * tau_days) / s)
    expo = -2.0 * mu * x / (sigma * sigma)
    z2 = (-x + mu * tau_days) / s
    # 反射項 exp(expo) * Φ(z2) は、対数空間で log_term2 = expo + log Φ(z2) として評価する（#467）。
    # expo >= 500 で打ち切ると、負債の増加に対して破産確率が不連続に下がるため。
    # 真の term2 は確率の一部なので 1 以下（log_term2 <= 0）であり、exp のオーバーフローも起きない。
    log_term2 = expo + log_norm_cdf(z2)
    term2 = math.exp(min(0.0, log_term2))
    return max(0.0, min(1.0, term1 + term2))


def _convolve_conditional(probs: Sequence[tuple[float, int]], max_bins: int) -> list[float]:
    """条件付き独立な損失 (p_i, bins_i) の厳密離散畳み込み（上限 max_bins でキャップ）。"""
    dist = [0.0] * (max_bins + 1)
    dist[0] = 1.0
    for p, bins in probs:
        if p <= 0.0 or bins <= 0:
            continue
        q = 1.0 - p
        nxt = [0.0] * (max_bins + 1)
        for k, pk in enumerate(dist):
            if pk == 0.0:
                continue
            nxt[k] += pk * q
            nxt[min(max_bins, k + bins)] += pk * p
        dist = nxt
    return dist


def expected_tranche_payoff(
    debtors: Sequence[DebtorRisk],
    realized_loss: float,
    attach: float,
    detach: float,
    tau_days: float,
    *,
    rho: float = COPULA_RHO,
    grid_step: int = GRID_STEP,
) -> float:
    """1ファクター・ガウス・コピュラ × ガウス＝エルミート求積 × 離散畳み込みによる期待トランチ損失 E[T(L)]。"""
    if realized_loss >= detach:
        return 1.0
    if tau_days <= 0.0 or not debtors:
        return tranche_payoff_rate(realized_loss, attach, detach)
    items: list[tuple[float, int]] = []
    for d in debtors:
        if d.loss_given_default <= 0.0:
            continue
        p = merton_default_prob(d.liquid_net, d.debt, d.sigma_per_day, tau_days)
        if p <= 1e-12:
            continue
        bins = max(1, int(round(d.loss_given_default / max(1, grid_step))))
        items.append((p, bins))
    if not items:
        return tranche_payoff_rate(realized_loss, attach, detach)
    rem_needed = max(0.0, detach - realized_loss)
    max_bins = max(1, int(math.ceil(rem_needed / max(1, grid_step))) + 1)
    sqrt_rho = math.sqrt(max(0.0, min(0.9999, rho)))
    denom = math.sqrt(max(1e-6, 1.0 - rho))
    thresholds = [(norm_ppf(p), bins) for p, bins in items]
    expected = 0.0
    for x_k, w_k in _GH15:
        z = _SQRT2 * x_k
        cond = [(norm_cdf((thr - sqrt_rho * z) / denom), bins) for thr, bins in thresholds]
        dist = _convolve_conditional(cond, max_bins)
        cond_payoff = sum(
            pk * tranche_payoff_rate(realized_loss + k * grid_step, attach, detach)
            for k, pk in enumerate(dist)
            if pk > 0.0
        )
        expected += (w_k / _SQRT_PI) * cond_payoff
    return max(0.0, min(1.0, expected))


def solve_cdx_notional(
    r: float,
    surplus: float,
    payment: int,
    tau_days: float,
    expected_payoff: float,
    *,
    fee_rate: float = BUY_FEE_RATE,
) -> int:
    """支払額 `payment` に対して HJB 無差別価値 V を保存する CDX 想定元本（最大受取額）を二分法で逆算する。"""
    if payment <= 0:
        return 0
    pi = max(MIN_PAYOFF_PROB, min(1.0, expected_payoff))
    tau = max(0.0, tau_days)
    p0 = yield_curve.cir_bond_price(rates.CIR_PARAMS, r, tau)
    lo = 0.0
    hi = max(1.0, float(payment) / max(1e-9, p0 * pi))
    while (
        yield_curve.indifference_credit_issue_price(
            rates.CIR_PARAMS, rates.LIQ_PARAMS, r, surplus, hi, tau, pi, pi, fee_rate=fee_rate
        )
        < payment
    ):
        hi *= 2.0
    for _ in range(_SOLVE_ITERS):
        mid = 0.5 * (lo + hi)
        if (
            yield_curve.indifference_credit_issue_price(
                rates.CIR_PARAMS, rates.LIQ_PARAMS, r, surplus, mid, tau, pi, pi, fee_rate=fee_rate
            )
            < payment
        ):
            lo = mid
        else:
            hi = mid
    return max(payment, int(round(0.5 * (lo + hi))))


def cdx_buyback_payout(
    notional: float,
    r: float,
    surplus: float,
    tau_days: float,
    expected_payoff: float,
    *,
    fee_rate: float = SELL_FEE_RATE,
) -> int:
    """CDX トランチポジション（想定元本 notional）を満期前に HJB 無差別買戻価格で途中売却する手取り。"""
    if notional <= 0.0:
        return 0
    tau = max(0.0, tau_days)
    if tau <= 0.0:
        return int(notional * max(0.0, min(1.0, expected_payoff)))
    pi = max(MIN_PAYOFF_PROB, min(1.0, expected_payoff))
    price = yield_curve.indifference_credit_buyback_price(
        rates.CIR_PARAMS, rates.LIQ_PARAMS, r, surplus, notional, tau, pi, pi, fee_rate=fee_rate
    )
    return max(0, min(int(notional), int(price)))
