"""資産の回収の計算（domain/recall.py）。"""

import pytest

from domain import recall


def test_compress_keeps_small_amounts_and_shrinks_large_ones():
    assert recall.compress(0) == 0
    assert recall.compress(100) == pytest.approx(100, rel=1e-3)  # K より十分小さい額はほぼそのまま
    assert recall.compress(1_000_000) < 0.05 * 1_000_000  # 大きい額は強く縮む
    xs = [10, 1_000, 6_000, 50_000, 1_000_000]
    ys = [recall.compress(x) for x in xs]
    assert ys == sorted(ys) and all(y <= x for x, y in zip(xs, ys, strict=True))  # 単調増加で、元の額を超えない


def test_ratio_takes_the_smaller_of_net_and_gross_side():
    net, gross = 40_000, 480_000  # 固定資産が多い人は、総資産側で強く縮む
    assert recall.ratio(net, gross) == pytest.approx(recall.compress(gross) / gross)
    assert recall.ratio(-50_000, 10_000) == pytest.approx(recall.compress(50_000) / 50_000)  # 純資産は絶対値
    assert recall.ratio(0, 0) == 1.0  # 0 除算は 1.0
    assert 0 < recall.ratio(10**9, 10**9) <= 1


def test_scale_floors_and_keeps_at_least_one():
    assert recall.scale(1_000, 0.0745) == 74
    assert recall.scale(5, 0.01) == 1  # 1 以上だった額は最低 1
    assert recall.scale(0, 0.5) == 0
