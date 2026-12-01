"""外生短期金利 r_t（CIR）と無差別イールドカーブの整合性テスト（#18・#131 Phase 2）。"""

import random

import pytest

from domain import bonds, rates, teiai, yield_curve
from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories

NOW = 1_000_000.0
DAY = 86400


def test_cir_step_is_exogenous_positive_and_mean_reverting():
    rng = random.Random(42)
    r_hi = rates.CIR_PARAMS.mu * 5.0
    stepped_hi = rates.cir_step(r_hi, 1.0, rng)
    assert 0.0 < stepped_hi < r_hi
    r_lo = rates.CIR_PARAMS.mu * 0.1
    stepped_lo = rates.cir_step(r_lo, 1.0, rng)
    assert stepped_lo > 0.0
    assert rates.cir_step(r_lo, 0.0, rng) == r_lo


def test_effective_short_rate_rises_when_surplus_falls():
    r_t = rates.BASE_RISK_FREE_PER_DAY
    flush = rates.effective_short_rate(r_t, 500_000.0)
    tight = rates.effective_short_rate(r_t, 0.0)
    distress = rates.effective_short_rate(r_t, -50_000.0)
    assert flush == pytest.approx(r_t)
    assert distress == pytest.approx(tight) and tight > flush


def test_bond_issue_quote_is_split_invariant_and_roundtrip_is_non_positive():
    r_t = rates.BASE_RISK_FREE_PER_DAY
    surplus = 100_000.0
    for kind in (bonds.KINDS["normal_1d"], bonds.NORMAL, bonds.KINDS["normal_7d"]):
        face_full, pct_full = rates.bond_issue_quote(kind, r_t, surplus, 10_000)
        face_half, _ = rates.bond_issue_quote(kind, r_t, surplus, 5_000)
        assert face_full > 10_000 and pct_full > 0.0
        # 線形領域（充足余剰下）では分割発行の額面が一致する
        assert abs(face_full - 2 * face_half) <= 1
        sale_now = rates.bond_buyback_payout(face_full, r_t, surplus, kind.hours / 24.0)
        assert sale_now < 10_000  # 売買手数料により即時往復裁定は不可


RISK_FREE_LINEUP = ("normal_1d", "normal", "normal_7d")


def _per_day_pct(kind_key: str, r_t: float, surplus: float, amount: int = 10_000) -> float:
    """見積もり利率（％）を満期の日数で割って、1日あたりの利率（％）に直す。"""
    kind = bonds.KINDS[kind_key]
    _, pct = rates.bond_issue_quote(kind, r_t, surplus, amount)
    return pct / (kind.hours / 24.0)


def test_lineup_slope_is_normal_in_calm_and_inverted_when_the_bank_is_tight():
    """#169: 平時は長期ほど高利回り（順イールド）、銀行逼迫時は短期ほど高利回り（逆イールド）になる。"""
    for r_t in (rates.BASE_RISK_FREE_PER_DAY * f for f in (0.5, 1.0, 1.5)):  # CIR 低位水準帯
        calm = [_per_day_pct(k, r_t, 100_000.0) for k in RISK_FREE_LINEUP]
        assert calm[0] < calm[1] < calm[2]  # 1日 < 3日 < 7日（1日あたり）
        for tight_surplus in (0.0, -50_000.0):
            tight = [_per_day_pct(k, r_t, tight_surplus) for k in RISK_FREE_LINEUP]
            assert tight[0] > tight[1] > tight[2]  # 逆イールドに反転
            assert all(t > c for t, c in zip(tight, calm, strict=True))  # 逼迫時は全満期で利率が上がる


def test_short_bond_yield_rises_with_bank_stress_above_the_trust_rate():
    """CIR 低位水準では、1日債の日利は潤沢時でも r_t を下回らず、逼迫すると信託の r_t+上乗せ を上回るまで上がる。"""
    r_t = rates.BASE_RISK_FREE_PER_DAY
    trust_pct = (r_t + teiai.TRUST_PREMIUM_PER_DAY) * 100.0  # 信託の日利は逼迫に連動しない
    calm = _per_day_pct("normal_1d", r_t, 100_000.0)
    tight = _per_day_pct("normal_1d", r_t, 0.0)
    assert calm >= r_t * 100.0 and calm >= trust_pct
    assert tight > calm and tight > trust_pct


def test_longer_maturity_eases_the_reserve_weight():
    """満期が長い社債ほど準備重み θ(τ) が軽く、同じ額面でも必要準備への負荷が小さい。"""
    liq = rates.LIQ_PARAMS
    weights = [yield_curve.maturity_weight(liq, tau) for tau in (1.0, 3.0, 7.0)]
    assert weights[0] > weights[1] > weights[2]
    assert all(liq.reserve_ratio <= w <= 1.0 for w in weights)
    short = yield_curve.required_reserve(0.0, 0.0, [(1000.0, 1.0)], liq)
    long = yield_curve.required_reserve(0.0, 0.0, [(1000.0, 7.0)], liq)
    assert long < short


def test_junk_rate_keeps_credit_spread_and_scales_with_maturity():
    r_hi = rates.BASE_RISK_FREE_PER_DAY * 3.0
    payout_base, rate_base = rates.bond_issue_quote(bonds.JUNK, rates.BASE_RISK_FREE_PER_DAY, 100_000.0, 10_000)
    payout_hi, rate_hi = rates.bond_issue_quote(bonds.JUNK, r_hi, 100_000.0, 10_000)
    assert rate_base == pytest.approx(bonds.JUNK.rate, abs=0.5)
    assert payout_hi > payout_base and rate_hi > rate_base


def test_junk_issue_quote_reflects_the_realtime_credit_spread_lambda_t():
    """#190: 超過準備 S が尽きて λ(t) が上がると、同じ購入額でも満期受取額（提示利率）が上がる。平時は従来どおり。"""
    r_t = rates.BASE_RISK_FREE_PER_DAY
    calm = rates.bond_issue_quote(bonds.JUNK, r_t, 100_000.0, 10_000)
    tight = rates.bond_issue_quote(bonds.JUNK, r_t, 0.0, 10_000)
    distress = rates.bond_issue_quote(bonds.JUNK, r_t, -50_000.0, 10_000)
    assert calm[1] == pytest.approx(bonds.JUNK.rate, abs=0.5)  # 平時は約 +20% のまま
    assert tight[0] > calm[0] and tight[1] > calm[1]  # 逼迫で信用スプレッド分だけ額面が上乗せされる
    # S <= 0 では λ(t) が上限でほぼ頭打ち（無差別価格の Ψ 曲率の分だけごくわずかに差が出る）
    assert distress[0] == pytest.approx(tight[0], rel=0.01) and distress[1] == pytest.approx(tight[1], rel=0.01)


def test_junk_sale_payout_integrates_hjb_buyback_and_survival_discount():
    """#190: ジャンク債の売却手取り = HJB 無差別買戻価格 × 生存確率 exp(-λ(t)τ)。逼迫で下がり、満期額は超えない。"""
    r_t = rates.BASE_RISK_FREE_PER_DAY
    face, _ = rates.bond_issue_quote(bonds.JUNK, r_t, 100_000.0, 10_000)
    calm = rates.bond_sale_payout(bonds.JUNK, float(face), r_t, 100_000.0, 1.0)
    tight = rates.bond_sale_payout(bonds.JUNK, float(face), r_t, 0.0, 1.0)
    assert 0 < tight < calm < face
    assert rates.bond_sale_payout(bonds.JUNK, float(face), r_t, 0.0, 0.0) == face  # 満期の瞬間は額面そのもの
    assert rates.bond_sale_payout(bonds.NORMAL, float(face), r_t, 0.0, 1.0) == rates.bond_buyback_payout(
        face, r_t, 0.0, 1.0
    )  # 無リスク社債は従来どおり無差別買戻価格そのもの


def test_indifference_buyback_reflects_yield_curve_and_liquidity():
    r_t = rates.BASE_RISK_FREE_PER_DAY
    payout, _ = rates.bond_issue_quote(bonds.NORMAL, r_t, 100_000.0, 10_000)
    sale_flush = rates.bond_buyback_payout(payout, r_t, 100_000.0, 2.0)
    sale_tight = rates.bond_buyback_payout(payout, r_t, 0.0, 2.0)
    assert sale_flush > sale_tight
    assert rates.bond_buyback_payout(payout, r_t, 0.0, 0.0) == payout


@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db")).for_guild(0)
    e.bank.bank_sync_for(0, NOW)
    e.bank.bank_set_for(0, 10_000, 0)
    return e


def set_rf(eco, rf):
    eco.db.conn.execute("UPDATE teiai_trust SET rf=?, rf_ts=? WHERE guild_id=0", (rf, NOW))


def test_bank_rf_tick_is_exogenous_and_immune_to_deposit_manipulation(eco):
    assert eco.bank.bank_rf_tick(NOW, random.Random(10)) == rates.BASE_RISK_FREE_PER_DAY
    r1 = eco.bank.bank_rf_tick(NOW + DAY, random.Random(10))
    # 別サーバー側で大量預金して準備率を変えても外生 r_t の期待遷移は変わらない
    eco.wallet.credit(1, 500_000, "テスト")
    eco.bank.bank_deposit(1, 500_000, NOW)
    set_rf(eco, rates.BASE_RISK_FREE_PER_DAY)
    r2 = eco.bank.bank_rf_tick(NOW + DAY, random.Random(10))
    assert r1 == pytest.approx(r2)
    s = eco.bank.bank_status(NOW + DAY)
    assert s["risk_free"] == pytest.approx(r2)
    assert s["trust_rate"] == pytest.approx(r2 + teiai.TRUST_PREMIUM_PER_DAY)
    assert isinstance(yield_curve.cir_bond_price(rates.CIR_PARAMS, r2, 3.0), float)


def test_the_bond_rate_is_locked_at_purchase(eco):
    eco.wallet.credit(1, 10_000, "テスト")
    rf_high = 0.015
    set_rf(eco, rf_high)
    quote = eco.bonds.bond_quote("normal", 10_000, NOW)
    assert eco.bonds.bond_buy(1, "normal", 10_000, NOW) == (True, "")
    set_rf(eco, 0.0005)  # あとで金利が下がっても、買ったときの受取額 face_value は変わらない
    done = eco.bonds.bond_settle(NOW + 3 * DAY)
    assert [(d["status"], d["paid"]) for d in done] == [("paid", quote["payout"])]
    assert eco.wallet.balance(1) == INITIAL_BALANCE + quote["payout"]


def test_a_bond_bought_at_a_high_rate_sells_for_more_after_rates_fall(eco):
    eco.wallet.credit(1, 10_000, "テスト")
    set_rf(eco, 0.02)
    eco.bonds.bond_buy(1, "normal", 10_000, NOW)
    row = eco.bonds.bond_list(1)["active"][0]
    later = NOW + DAY
    at_high = eco.bonds.bond_price(row, later)
    set_rf(eco, 0.0005)
    at_low = eco.bonds.bond_price(row, later)
    assert at_low > at_high and at_low > 10_000  # 金利が下がると、満期前でも値上がり益が出る
    ok, got = eco.bonds.bond_cancel(1, row["id"], later)
    assert ok and got == at_low
