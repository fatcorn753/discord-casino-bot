"""金利・イールドカーブの共通計算（#33・#131 Phase 2）。金利はすべて「1日あたり・連続複利」で表す。

外生短期無リスク金利 $r_t$（厳密 1 ファクター CIR）と超過準備凸ポテンシャル $\\Psi(S; E)$ に基づき、
社債の発行・途中買戻の厳密無差別価格、実効短期金利、および信託の 2 層熟成・余剰貸出パラメータを提供する。
"""

import math
import random

from domain import bonds, teiai, thermostat, yield_curve

CIR_PARAMS = yield_curve.CirParams(
    kappa=teiai.CIR_KAPPA_PER_DAY,
    mu=teiai.CIR_MU_PER_DAY,
    sigma=teiai.CIR_SIGMA,
    lam=teiai.CIR_LAMBDA,
)

LIQ_PARAMS = yield_curve.LiquidityParams(
    reserve_ratio=teiai.RESERVE_RATIO,
    loan_recovery_per_day=teiai.LOAN_RECOVERY_PER_DAY,
    distress_cost=teiai.LIQ_DISTRESS_COST,
    capacity=float(thermostat.E_MIN),
)

TRUST_PARAMS = yield_curve.TrustParams(
    seasoning_rate_per_day=teiai.TRUST_SEASONING_RATE_PER_DAY,
    deploy_rate_per_day=teiai.TRUST_DEPLOY_RATE_PER_DAY,
    deploy_buffer=teiai.TRUST_DEPLOY_BUFFER,
)

BASE_RISK_FREE_PER_DAY = CIR_PARAMS.mu  # 平時の長期平均短期金利（0.3%/日）
_SOLVE_FACE_ITERS = 80


def per_day(rate_pct: float, hours: float) -> float:
    """hours 時間で rate_pct ％増える利率を、1日あたりの連続複利に直す。"""
    return math.log(1 + rate_pct / 100) / (hours / 24)


def growth(rate_per_day: float, days: float) -> float:
    """rate_per_day で days 日運用したときの増え方（元本に対する割合。exp(r·t) − 1）。"""
    return math.expm1(rate_per_day * max(0.0, days))


def cir_step(r: float, days: float, rng: random.Random) -> float:
    """外生短期金利 $r_t$ を非心カイ二乗厳密遷移で `days` 日進める（#131）。"""
    if days <= 0.0:
        return r
    return yield_curve.cir_exact_step(CIR_PARAMS, r, days, rng, risk_neutral=False)


def effective_short_rate(r: float, surplus: float) -> float:
    """銀行の超過準備 $S$ を織り込んだ実効短期金利 $r_{\\mathrm{eff}}(r_t, S)$。"""
    return yield_curve.effective_short_rate(LIQ_PARAMS, r, surplus)


def solve_face_for_payment(r: float, surplus: float, payment: float, tau_days: float) -> float:
    """支払額 `payment` に対して無差別価値 $V$ を保存する社債の満期受取額 $F$ を二分法で逆算する。"""
    if payment <= 0.0:
        return 0.0
    if tau_days <= 0.0:
        return payment
    lo = 0.0
    hi = max(1.0, payment / max(1e-9, yield_curve.cir_bond_price(CIR_PARAMS, r, tau_days)))
    while yield_curve.indifference_issue_price(CIR_PARAMS, LIQ_PARAMS, r, surplus, hi, tau_days) < payment:
        hi *= 2.0
    for _ in range(_SOLVE_FACE_ITERS):
        mid = 0.5 * (lo + hi)
        if yield_curve.indifference_issue_price(CIR_PARAMS, LIQ_PARAMS, r, surplus, mid, tau_days) < payment:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def bond_issue_quote(kind: bonds.Kind, r: float, surplus: float, payment: int) -> tuple[int, float]:
    """購入額 `payment` の社債を発行したときの (満期受取額, 満期までの利率 ％) を無差別価格で求める。"""
    if payment <= 0:
        return (0, 0.0)
    tau = kind.hours / 24.0
    rf_face = solve_face_for_payment(r, surplus, float(payment), tau)
    if kind.default_pct > 0:
        # 信用リスク債（ジャンク債）は信用スプレッド λ(t) を織り込む（#190）: いまの超過準備 S での生存確率
        # exp(-λ(t)τ) が平時（1 - default_pct）から下がった分だけ、無差別額面を上乗せする。平時は従来どおりの倍率
        base_p0 = yield_curve.cir_bond_price(CIR_PARAMS, CIR_PARAMS.mu, tau)
        survival = bonds.survival_probability(kind, tau, surplus, LIQ_PARAMS)
        survival_base = 1.0 - kind.default_pct / 100.0
        junk_mult = (1.0 + kind.rate / 100.0) * base_p0 * (survival_base / max(survival, 1e-12))
        face_exact = max(float(payment), rf_face * junk_mult)
    else:
        face_exact = max(float(payment), rf_face)
    payout = max(payment, round(face_exact))
    rate_pct = round((payout / payment - 1.0) * 100.0, 2)
    return (payout, rate_pct)


def bond_buyback_payout(
    face_value: float,
    r: float,
    surplus: float,
    remaining_days: float,
    *,
    fee_rate: float = bonds.SALE_FEE_RATE,
) -> int:
    """残存 `remaining_days` の社債（満期受取額 `face_value`）を途中買戻する無差別手取りを返す。"""
    if face_value <= 0.0:
        return 0
    if remaining_days <= 0.0:
        return int(face_value)
    price = yield_curve.indifference_buyback_price(
        CIR_PARAMS,
        LIQ_PARAMS,
        r,
        surplus,
        face_value,
        remaining_days,
        fee_rate=fee_rate,
    )
    return max(0, min(int(face_value), int(price)))


def bond_sale_payout(
    kind: bonds.Kind,
    face_value: float,
    r: float,
    surplus: float,
    remaining_days: float,
    *,
    fee_rate: float = bonds.SALE_FEE_RATE,
) -> int:
    """満期前の売却手取り（#190）。無リスク社債は HJB 無差別買戻価格そのもの。

    倒産しうる債券（ジャンク債）は、無差別買戻価格（無リスク割引＋流動性ポテンシャル＋売却手数料）に
    さらに生存確率 exp(-λ(t)τ) を掛ける: P = M・exp(-(r_f + λ(t))τ)・(1-δ) を HJB 基盤のうえに無裁定に統合した価格。
    経過して生き残った分だけ τ が縮んで時価は上がり、銀行が逼迫して λ(t) が跳ねると時価は即座に下がる。
    """
    if face_value <= 0.0:
        return 0
    if remaining_days <= 0.0:
        return int(face_value)
    base = bond_buyback_payout(face_value, r, surplus, remaining_days, fee_rate=fee_rate)
    if kind.default_pct <= 0:
        return base
    survival = bonds.survival_probability(kind, remaining_days, surplus, LIQ_PARAMS)
    return max(0, min(int(face_value), int(base * survival)))
