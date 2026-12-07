"""景気連動の入口: 倍率 g と額への掛け方の純粋計算。"""

import pytest

from domain.economy_throttle import money_target, multiplier, throttled

T = 10_000
FLOOR = 0.1


def test_target_scales_with_active_users_and_has_a_minimum_of_one():
    assert money_target(10_000, 9) == 90_000
    assert money_target(10_000, 0) == 10_000


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        (0, 1.0),
        (T, 1.0),  # M = T は絞らない
        (T + 1, pytest.approx(1.0 - 1 / T)),
        (int(1.5 * T), pytest.approx(0.5)),
        (int(1.9 * T), pytest.approx(0.1)),  # 1.9T で下限に届く
        (2 * T, FLOOR),
        (50 * T, FLOOR),  # 2T 以上は下限
    ],
)
def test_multiplier_boundaries(total, expected):
    assert multiplier(total, T, FLOOR) == expected


def test_multiplier_with_zero_active_users_uses_minimum_target():
    target = money_target(10_000, 0)
    assert multiplier(10_000, target, FLOOR) == 1.0
    assert multiplier(15_000, target, FLOOR) == pytest.approx(0.5)


def test_throttled_floors_and_keeps_at_least_one():
    assert throttled(100, 1.0) == 100
    assert throttled(100, 0.6) == 60
    assert throttled(10, 0.29) == 2  # 切り捨て
    assert throttled(1, 0.1) == 1  # もとが 1 以上なら最低 1
    assert throttled(5, 0.1) == 1
    assert throttled(0, 0.1) == 0  # もとが 0 のまま
    assert throttled(100, 0.29) == 29  # 0.29 * 100 = 28.999… でも 29


def test_throttled_never_exceeds_original():
    for amount in (1, 7, 100, 12_345):
        for g in (0.1, 0.33, 0.5, 0.99, 1.0):
            assert 1 <= throttled(amount, g) <= amount
