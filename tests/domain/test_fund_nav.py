"""基準価額（NAV）の真値計算に関するテスト（issue #461: NAV 下限クランプによるペリカ生成の防止）。"""

import pytest

from domain import fund as fund_mod


def test_nav_per_unit_returns_true_nav_below_one():
    """aum < total_units でも 1.0 へクランプせず、真の NAV を返す。"""
    assert fund_mod.nav_per_unit(500.0, 1000.0) == pytest.approx(0.5)
    assert fund_mod.nav_per_unit(999.0, 1000.0) == pytest.approx(0.999)
    assert fund_mod.nav_per_unit(2000.0, 1000.0) == pytest.approx(2.0)


def test_nav_per_unit_handles_zero_and_negative_aum():
    """aum が 0 以下でも 0.0 を返し、例外にならない。"""
    assert fund_mod.nav_per_unit(0.0, 1000.0) == 0.0
    assert fund_mod.nav_per_unit(-10.0, 1000.0) == 0.0


def test_nav_per_unit_zero_units_falls_back_to_initial_nav():
    assert fund_mod.nav_per_unit(500.0, 0.0) == fund_mod.INITIAL_NAV
    assert fund_mod.nav_per_unit(0.0, 1e-12) == fund_mod.INITIAL_NAV


def test_fee_mint_units_with_nav_below_one_is_safe():
    """NAV < 1.0・NAV = 0 でも報酬計算がクラッシュしない。"""
    minted, new_hwm, fee_val = fund_mod.fee_mint_units(500.0, 1000.0, 1000.0, 0.001, 0.10, 1.0)
    assert minted >= 0.0 and fee_val >= 0.0 and new_hwm >= 1000.0

    minted0, hwm0, fee0 = fund_mod.fee_mint_units(0.0, 1000.0, 1000.0, 0.001, 0.10, 1.0)
    assert minted0 == 0.0 and fee0 == 0.0 and hwm0 == 1000.0
