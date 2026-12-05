"""債券の種類と計算。利率・期間は catalogs/bonds.yaml の数字だけで決まる（調整はそこを書き換える）。

無リスク社債（短期債 1日・通常債 3日・長期債 7日）: 元本保証。満期の前でも、無差別価格（HJB 買戻し。domain/yield_curve.py）の値段でいつでも売れる（待つほど値段が満期の額に近づく）。
ジャンク債: 利息が高い代わりに、満期までのどの瞬間にも倒産しうる（毎分の倒産抽選。ポアソン過程）。満期の前でも時価で売れる（#190）。

倒産の強さ（ハザード率・信用スプレッド）λ(t) は、平時は「満期までに倒産する確率が default_pct になる」基準値 λ0: 1-exp(-λ0×期間) = default_pct だが、
帝愛銀行の超過準備 S が減って流動性が逼迫すると、つなぎ融資の貸し渋りとして λ(t) = λ0 + Δλ(S) が上がる（クレジット・クランチ。#190）。
Δλ(S) は流動性シャドー価格 g(S)（domain/yield_curve.shadow_price）に比例し、S が尽きる（S <= 0）と crunch_spread_per_day の上限に達する。
期待値は 通常債 104%、ジャンク債 (1-0.20)×1.20 = 96%（倒産の時期が満期でも途中でも変わらない。平時の λ0 のとき）。
"""

import math
from dataclasses import dataclass

from domain import yield_curve
from domain.ports import get_catalogs

_CFG = get_catalogs().bonds()
MIN_AMOUNT = _CFG.min_amount
SALE_FEE_RATE = _CFG.sale_fee_rate
CRUNCH_SPREAD_PER_DAY = _CFG.crunch_spread_per_day  # 超過準備が尽きたときの信用スプレッド上限（1日あたり。#190）
LOAN_LGD = _CFG.loan_lgd  # 地下融資焦げ付き時の損失率 LGD（#286）
CREDIT_KAPPA_BASE = _CFG.credit_kappa_base  # 実測度→リスク中立測度変換の基準倍率 κ_J（#286）
PROTECTION_FEE_RATE = _CFG.protection_fee_rate  # プロテクション買い発行時のスプレッド手数料（#286）


@dataclass(frozen=True)
class Kind:
    key: str
    name: str
    emoji: str
    hours: int  # 満期までの時間
    rate: float  # 利息（元本に対する％）
    default_pct: int  # 倒産する確率（％）
    sellable: bool  # 満期の前に、市場価格で売れるか
    side: str = "bond"  # "bond"（社債・CLN）または "protection"（外部クレジット保護買い。#286）

    @property
    def is_protection(self) -> bool:
        return self.side == "protection"

    @property
    def is_credit_risky(self) -> bool:
        return self.default_pct > 0


KINDS = {k.key: Kind(k.key, k.name, k.emoji, k.hours, k.rate, k.default_pct, k.sellable, k.side) for k in _CFG.kinds}
NORMAL = KINDS["normal"]
JUNK = KINDS["junk"]
JUNK_PROT = KINDS["junk_prot"]


def interest(kind: Kind, principal: int, rate_pct: float | None = None) -> int:
    """満期の利息。rate_pct は買ったときに決まった利率（％。#18）。None なら種類の基準の利率。"""
    rate = kind.rate if rate_pct is None else rate_pct
    return int(principal * rate / 100)


def maturity_payout(kind: Kind, principal: int, rate_pct: float | None = None) -> int:
    return principal + interest(kind, principal, rate_pct)


SALE_DISCOUNT_PER_HOUR = (
    _CFG.sale_discount_per_hour
)  # 満期前に売るときの割引率（1時間あたり。連続複利）。市場で売る手間賃で、満期まで待つよりは必ず少し安い


def hazard_per_hour(kind: Kind) -> float:
    """ジャンク債の平時の倒産の強さ λ0（1時間あたり）。満期までの倒産確率が default_pct になる値。倒産しない債券は 0。"""
    if kind.default_pct <= 0:
        return 0.0
    return -math.log(1 - kind.default_pct / 100) / kind.hours


def default_probability(kind: Kind, hours: float) -> float:
    """hours 時間のあいだに倒産する確率 1-exp(-λ0×hours)。平時（超過準備が潤沢な）ベースライン。"""
    return 1 - math.exp(-hazard_per_hour(kind) * max(0.0, hours))


def hazard_per_hour_at(kind: Kind, surplus: float, liq: yield_curve.LiquidityParams) -> float:
    """いまの銀行の超過準備 S を織り込んだ倒産の強さ λ(t)（1時間あたり）= 平時ベースライン λ0 + Δλ(S)（#190）。

    Δλ(S) = CRUNCH_SPREAD_PER_DAY × g(S)/c ÷ 24。g(S) は流動性の限界シャドー価格（domain/yield_curve.shadow_price）で、
    超過準備 S が潤沢なほど 0 に近づき、S <= 0 で上限の 1 になる。よって λ(t) は S に対して単調減少で、
    S → ∞ で λ0、S <= 0 で λ0 + CRUNCH_SPREAD_PER_DAY ÷ 24 になる。倒産しない債券は 0。
    """
    if kind.default_pct <= 0:
        return 0.0
    tightness = yield_curve.shadow_price(surplus, liq) / liq.distress_cost
    return hazard_per_hour(kind) + CRUNCH_SPREAD_PER_DAY * tightness / 24.0


def credit_spread_per_day(kind: Kind, surplus: float, liq: yield_curve.LiquidityParams) -> float:
    """いまの信用スプレッド（ハザード率）λ(t)（1日あたり）= hazard_per_hour_at × 24。#190。"""
    return hazard_per_hour_at(kind, surplus, liq) * 24.0


def default_probability_at(kind: Kind, hours: float, surplus: float, liq: yield_curve.LiquidityParams) -> float:
    """いまの銀行状態での、hours 時間のあいだに倒産する確率 1-exp(-λ(t)×hours)。#190。"""
    return 1 - math.exp(-hazard_per_hour_at(kind, surplus, liq) * max(0.0, hours))


def survival_probability(kind: Kind, days: float, surplus: float, liq: yield_curve.LiquidityParams) -> float:
    """いまの銀行状態で、days 日後まで生き残る実測度確率 exp(-λ^P(t)×days)。#190。"""
    return math.exp(-credit_spread_per_day(kind, surplus, liq) * max(0.0, days))


def risk_neutral_hazard_per_day(
    kind: Kind,
    surplus: float,
    liq: yield_curve.LiquidityParams,
    *,
    credit_exposure: float = 0.0,
) -> float:
    """リスク中立測度 Q 下のクレジット強度 λ^Q(t) = κ_J(S, X_credit) * λ^P(t)（1日あたり。#286）。"""
    lam_p = credit_spread_per_day(kind, surplus, liq)
    if lam_p <= 0.0:
        return 0.0
    kappa_j = yield_curve.credit_risk_multiplier(surplus, credit_exposure, LOAN_LGD, CREDIT_KAPPA_BASE, liq)
    return lam_p * kappa_j


def credit_payoff_and_reserve_weights(
    kind: Kind,
    days: float,
    surplus: float,
    liq: yield_curve.LiquidityParams,
    *,
    credit_exposure: float = 0.0,
) -> tuple[float, float]:
    """(Q 測度でのペイオフ確率 π, 必要準備重み w) を返す（#286）。

    - ジャンク債（CLN）: 生存確率 q = exp(-λ^Q τ)、必要準備重み θ(τ) * q。
    - プロテクション買い: 倒産確率 1 - q、途中発火しうるため必要準備重み 1.0 * (1 - q)。
    """
    tau = max(0.0, days)
    if not kind.is_credit_risky:
        return 1.0, yield_curve.maturity_weight(liq, tau)
    lam_q = risk_neutral_hazard_per_day(kind, surplus, liq, credit_exposure=credit_exposure)
    surv_q = math.exp(-lam_q * tau)
    if kind.is_protection:
        def_q = 1.0 - surv_q
        return def_q, def_q
    return surv_q, yield_curve.maturity_weight(liq, tau) * surv_q


def sale_value(
    kind: Kind,
    principal: int,
    now: float,
    due: float,
    rate_pct: float | None = None,
    discount_per_hour: float = SALE_DISCOUNT_PER_HOUR,
) -> int:
    """満期前に売ったときの手取り（DCF）。満期の受取額を、残り時間 τ だけ割り引く: payout × exp(-割引率 × τ)。切り捨て。

    割引率は、いまの無リスク金利 + 売却スプレッド（#18。domain/rates.sale_discount_per_hour）。金利が上がると値段が下がる。
    満期に近づくほど満期の受取額に近づく。同じ金利のままなら、満期まで待つほうが必ず多い。
    """
    remaining = max(0.0, (due - now) / 3600)
    return int(maturity_payout(kind, principal, rate_pct) * math.exp(-discount_per_hour * remaining))
