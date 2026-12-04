from domain.living_cost import calculate


def test_living_cost_only_applies_above_exemption():
    assert calculate(100_000, 0, 0, True, 100_000, 0.002) == 0
    assert calculate(150_000, 0, 0, True, 100_000, 0.002) == 100


def test_living_cost_exempts_inactive_users_and_teiai_debt():
    assert calculate(500_000, 0, 0, False, 100_000, 0.002) == 0
    assert calculate(500_000, 0, 1, True, 100_000, 0.002) == 0


def test_living_cost_uses_net_liquid_assets():
    assert calculate(300_000, 250_000, 0, True, 100_000, 0.002) == 0
    assert calculate(300_000, 100_000, 0, True, 100_000, 0.002) == 200
