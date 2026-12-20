"""サーバー全体 CDX トランチの純粋数理テスト（#287: Merton 構造型 × ガウス・コピュラ × HJB）。"""

import math

import pytest

from domain import cdx, rates, teiai


def test_tranche_payoff_rate_piecewise_linear():
    assert cdx.tranche_payoff_rate(0, 30_000, 120_000) == 0.0
    assert cdx.tranche_payoff_rate(30_000, 30_000, 120_000) == 0.0
    assert cdx.tranche_payoff_rate(75_000, 30_000, 120_000) == pytest.approx(0.5)
    assert cdx.tranche_payoff_rate(120_000, 30_000, 120_000) == 1.0
    assert cdx.tranche_payoff_rate(200_000, 30_000, 120_000) == 1.0


def test_norm_cdf_and_ppf_are_inverses():
    for p in (0.001, 0.01, 0.1, 0.25, 0.5, 0.75, 0.9, 0.99, 0.999):
        assert cdx.norm_cdf(cdx.norm_ppf(p)) == pytest.approx(p, abs=1e-7)


def test_merton_default_prob_monotonicity_and_boundaries():
    assert cdx.merton_default_prob(-50_000, 50_000, 5_000, 14.0) == 1.0  # すでに境界以下
    assert cdx.merton_default_prob(10_000, 20_000, 5_000, 0.0) == 0.0  # 残存期間ゼロ
    p_safe = cdx.merton_default_prob(50_000, 10_000, 3_000, 14.0)
    p_risky = cdx.merton_default_prob(0.0, 30_000, 3_000, 14.0)
    p_high_vol = cdx.merton_default_prob(0.0, 30_000, 15_000, 14.0)
    assert 0.0 < p_safe < p_risky < p_high_vol <= 1.0


def test_merton_reflection_term_is_continuous_and_monotonic_across_the_old_cutoff():
    """expo = 500 で反射項を 0 に打ち切っていた頃は、負債増加で破産確率が約 1.2% 不連続に下がった（#467）。"""
    sigma, tau = 5_000.0, 14.0
    x = 316_500.0  # 破産境界までの距離（liquid_net - barrier）
    liquid_net = x - teiai.GRACE_DEBT
    # expo = 2 * debt * DEBT_RATE_PER_DAY * x / sigma^2 = 500 となる負債
    debt_edge = 500.0 * sigma * sigma / (2.0 * teiai.DEBT_RATE_PER_DAY * x)
    debts = [debt_edge + d for d in range(-5_000, 5_001, 10)]
    probs = [cdx.merton_default_prob(liquid_net, d, sigma, tau) for d in debts]
    # 境界をまたいでも連続（旧コードはここで約 1.2e-3 の段差があった）
    assert max(abs(b - a) for a, b in zip(probs, probs[1:], strict=False)) < 1e-4
    # 負債が増えるほど破産確率は単調非減少
    assert all(b >= a - 1e-12 for a, b in zip(probs, probs[1:], strict=False))
    # expo < 500 の領域では、従来の閉形式 exp(expo) * Φ(z2) と一致する
    for d in (debt_edge - 4_000.0, debt_edge - 2_000.0):
        mu = -d * teiai.DEBT_RATE_PER_DAY
        s = sigma * math.sqrt(tau)
        expo = -2.0 * mu * x / (sigma * sigma)
        assert expo < 500.0
        reference = cdx.norm_cdf((-x - mu * tau) / s) + math.exp(expo) * cdx.norm_cdf((-x + mu * tau) / s)
        assert cdx.merton_default_prob(liquid_net, d, sigma, tau) == pytest.approx(reference, rel=1e-9, abs=1e-15)
    # expo が 500 を大きく超えても、例外なく [0, 1] に収まり単調性も保つ
    p_far = cdx.merton_default_prob(liquid_net, debt_edge * 100, sigma, tau)
    assert 0.0 <= p_far <= 1.0 and p_far >= probs[-1] - 1e-12


def test_portfolio_daily_sigma_uses_covariance_and_negative_correlation_hedges():
    sig_base = cdx.portfolio_daily_sigma({})
    sig_cs = cdx.portfolio_daily_sigma({"cs": 100_000.0})
    sig_hedged = cdx.portfolio_daily_sigma({"cs": 100_000.0, "gold": 100_000.0})
    sig_unhedged = cdx.portfolio_daily_sigma({"cs": 100_000.0, "gold": -100_000.0})
    assert sig_base == pytest.approx(cdx.BASE_SIGMA_PER_DAY)
    assert sig_cs > sig_base
    # cs と gold は負の相関 (-0.60) なので、両方ロングの方が逆方向より分散が小さい
    assert sig_hedged < sig_unhedged


def test_gaussian_copula_absorbs_small_single_debtor_and_prices_correlated_tail():
    attach, detach = 30_000.0, 120_000.0
    small = [cdx.DebtorRisk(1, liquid_net=-35_000.0, debt=25_000.0, loss_given_default=15_000.0, sigma_per_day=5_000.0)]
    # 1人最大損失 15,000 <= 免責点 30,000 → ペイオフは厳密に 0（小口自爆吸収）
    assert cdx.expected_tranche_payoff(small, 0.0, attach, detach, 14.0) == 0.0

    # 複数債務者がいると相関 ρ が高いほど同時破産テールが厚くなり期待トランチ損失が上がる
    many = [
        cdx.DebtorRisk(i, liquid_net=10_000.0, debt=35_000.0, loss_given_default=25_000.0, sigma_per_day=8_000.0)
        for i in range(1, 5)
    ]
    e_low_rho = cdx.expected_tranche_payoff(many, 0.0, attach, detach, 14.0, rho=0.05)
    e_hi_rho = cdx.expected_tranche_payoff(many, 0.0, attach, detach, 14.0, rho=0.60)
    assert 0.0 < e_low_rho < e_hi_rho < 1.0


def test_cdx_hjb_pricing_roundtrip_is_negative_and_rises_with_expected_payoff():
    r_t = rates.BASE_RISK_FREE_PER_DAY
    for surplus in (1e12, 50_000.0, 0.0, -30_000.0):
        notional = cdx.solve_cdx_notional(r_t, surplus, 10_000, 14.0, 0.15)
        sale = cdx.cdx_buyback_payout(float(notional), r_t, surplus, 14.0, 0.15)
        assert notional > 10_000 and 0 < sale < 10_000
    # 期待ペイオフ率が上がると途中売却時価が上昇する
    n = cdx.solve_cdx_notional(r_t, 50_000.0, 10_000, 14.0, 0.10)
    v_low = cdx.cdx_buyback_payout(float(n), r_t, 50_000.0, 10.0, 0.10)
    v_hi = cdx.cdx_buyback_payout(float(n), r_t, 50_000.0, 10.0, 0.50)
    assert v_hi > v_low
