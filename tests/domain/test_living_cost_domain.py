from domain.living_cost import adjusted_wealth, calculate


def test_living_cost_is_smoothly_progressive_and_zero_for_non_positive():
    k, r_max = 30_000, 0.005
    assert calculate(0.0, True, k, r_max) == 0
    assert calculate(-10_000.0, True, k, r_max) == 0
    assert calculate(1_000.0, True, k, r_max) == 0
    assert calculate(5_000.0, True, k, r_max) == 3
    assert calculate(10_000.0, True, k, r_max) == 12
    assert calculate(50_000.0, True, k, r_max) == 156
    assert calculate(200_000.0, True, k, r_max) == 869
    # 実効税率 c(W)/W は単調増加する（累進性）
    assert calculate(10_000.0, True, k, r_max) / 10_000.0 < calculate(50_000.0, True, k, r_max) / 50_000.0
    assert calculate(50_000.0, True, k, r_max) / 50_000.0 < calculate(200_000.0, True, k, r_max) / 200_000.0


def test_living_cost_exempts_inactive_users():
    assert calculate(500_000.0, False, 30_000, 0.005) == 0


def test_adjusted_wealth_subtracts_debt_smoothly_and_weights_fixed_assets():
    # 種銭 1P 借入でも 0 に落ちず 1P 減るだけ（崖がない）
    w0 = adjusted_wealth({"cash": 200_000, "debt": 0})
    w1 = adjusted_wealth({"cash": 200_000, "debt": -1})
    assert w0 == 200_000.0 and w1 == 199_999.0

    # 収益固定資産は 0.50、装飾 items は 0.20 で算入
    w_fixed = adjusted_wealth(
        {"cash": 10_000, "tools": 20_000, "relics": 10_000, "items": 50_000, "debt": -5_000},
        productive_fixed_weight=0.50,
        items_weight=0.20,
    )
    assert w_fixed == 10_000 - 5_000 + 30_000 * 0.50 + 50_000 * 0.20
