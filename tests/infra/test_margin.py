"""信用取引: 信用買い・クロスマージン（担保余裕度・代用有価証券・連鎖ロスカット）。"""

import asyncio
import itertools
import math
import time
from types import SimpleNamespace

import pytest

from cogs.market.cog import MarketCog
from domain import market
from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories
from tests.fakes import invoke

pytestmark = pytest.mark.real_scope

G, U = 10, 1
START = {s.key: s.start for s in market.SYMBOLS}


@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db"), strict=True)
    for key, price in START.items():
        e.market.market_set(time.time(), price, 0, key)
    return e


_PRICE_TICKS = itertools.count(1)  # 価格を置くたびに、1秒ずつ後ろにずらす


def set_price(eco, key, price):
    eco.market.market_set(time.time() + next(_PRICE_TICKS), price, 0, key)


OLD_NUMA_RISK_K = 20.0 * 0.012 / market.NUMA.sigma  # NUMA の σ が 0.012 だった頃と、同じ大きさの必要証拠金になる倍率


# ----------------------------- 必要証拠金の計算 ----------------------------- #
def test_required_margin_of_one_symbol_is_risk_k_times_sigma_times_notional():
    got = market.required_margin({"cs": 1000.0})
    assert got == pytest.approx(market.RISK_K * market.CS.sigma * 1000.0)
    assert market.required_margin({"cs": -1000.0}) == pytest.approx(got)  # 売りでも買いでも同じ
    assert market.required_margin({}) == 0.0


def test_hedged_positions_need_less_margin_than_the_sum_of_each():
    single = market.required_margin({"cs": 1000.0}) + market.required_margin({"teio": 1000.0})
    hedged = market.required_margin({"cs": 1000.0, "teio": -1000.0})  # 相関0.6: 値動きが打ち消し合う
    same_side = market.required_margin({"cs": 1000.0, "teio": 1000.0})
    assert hedged < 0.6 * single and same_side < single and hedged < same_side


# ----------------------------- 信用買い ----------------------------- #
def test_long_profits_when_price_rises_and_returns_margin(eco):
    a = eco.for_guild(G)
    set_price(eco, "cs", 100.0)
    res = a.margin.long_open(U, 10_000, 100.0, 2)  # 10枚 = 1,000ペリカ分、2倍 → 担保500
    assert res.ok and res.money == 500 and a.wallet.balance(U) == INITIAL_BALANCE - 500
    close = a.margin.long_close(U, None, 120.0)  # 20%上がった: 利益 200
    assert close.ok and close.profit == 200 and close.money == 700
    assert a.wallet.balance(U) == INITIAL_BALANCE + 200 and a.margin.long_position(U) == (0, 0.0, 0)


def test_long_loses_when_price_falls_and_partial_close_is_proportional(eco):
    a = eco.for_guild(G)
    assert a.margin.long_open(U, 10_000, 100.0, 1).ok  # 担保1000
    half = a.margin.long_close(U, 5_000, 90.0)  # 半分を10%下がったところで: 損失50
    assert half.profit == -50 and a.margin.long_position(U)[0] == 5_000 and a.margin.long_position(U)[2] == 500
    assert a.wallet.balance(U) == INITIAL_BALANCE - 1000 + 450


def test_long_and_short_of_the_same_symbol_cannot_coexist_but_other_symbols_can(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 2_000, "テスト")  # 担保 1,000 + 500 を出せるよう、旧初期残高（3,000）相当に揃える
    assert a.margin.long_open(U, 2_000, 1000.0, 2, "cs").ok
    refused = a.margin.short_open(U, 2_000, 1000.0, 2, "cs")
    assert not refused.ok and refused.reason.code == "margin_opposite_open"
    assert a.margin.short_open(U, 1_000, 1000.0, 2, "gold").ok
    assert sorted((side, sym) for side, sym, *_ in a.margin.margin_positions(U)) == [("long", "cs"), ("short", "gold")]


def test_margin_equity_counts_longs_in_the_ranking(eco):
    a = eco.for_guild(G)
    set_price(eco, "cs", 100.0)
    a.margin.long_open(U, 10_000, 100.0, 2)
    assert {u: v for _, u, v in a.wallet.top(5)}[U] == INITIAL_BALANCE  # 担保 + 含み損益（0）
    set_price(eco, "cs", 110.0)
    assert {u: v for _, u, v in a.wallet.top(5)}[U] == INITIAL_BALANCE + 100


# ----------------------------- 担保余裕度と建玉の受付 ----------------------------- #
def test_a_position_that_leaves_the_ratio_below_the_open_limit_is_refused(eco, monkeypatch):
    monkeypatch.setattr(market, "RISK_K", OLD_NUMA_RISK_K)  # σ を下げる前の、NUMA の必要証拠金の大きさに合わせる
    a = eco.for_guild(G)
    a.wallet.credit(U, 20_000, "テスト")
    price = START["numa"]  # σ 1.2%: 必要証拠金が大きい
    refused = a.margin.long_open(U, 10_000, price, 5, "numa")  # 担保20% < 必要24%
    assert (
        not refused.ok and refused.reason.code == "margin_ratio_too_low" and a.margin.long_position(U, "numa")[0] == 0
    )
    assert a.margin.long_open(U, 10_000, price, 3, "numa").ok  # 3倍なら 139% で通る
    assert a.margin.margin_status(U)["ratio"] >= market.OPEN_RATIO


def test_spot_and_bonds_count_as_collateral_with_haircuts(eco, monkeypatch):
    monkeypatch.setattr(market, "RISK_K", OLD_NUMA_RISK_K)
    a = eco.for_guild(G)
    a.wallet.credit(U, 20_000, "テスト")
    price = START["numa"]
    assert not a.margin.long_open(U, 10_000, price, 5, "numa").ok  # 担保だけでは足りない
    assert a.crypto.crypto_buy(U, 1_000, START["cs"], "cs").ok  # 現物 1,000ペリカ分 → 担保評価 800
    for key in ("normal_1d", "normal", "normal_7d", "junk"):
        assert a.bonds.bond_buy(U, key, 1_000, time.time())[0]
    # 無リスク社債は3満期とも元本の95%、ジャンク債はいまの時価（売却手取り）の50%（#190）
    junk_row = next(r for r in a.bonds.bond_list(U)["active"] if r["kind"] == "junk")
    junk_value = a.bonds.bond_price(junk_row, time.time()) * market.COLLATERAL_HAIRCUT["junk"]
    assert junk_value < 500  # 倒産リスクを織り込んだ時価は元本の50%を下回る
    assert a.margin.margin_status(U)["collateral"] == pytest.approx(800 + 950 * 3 + junk_value, abs=2)
    assert a.margin.long_open(U, 10_000, price, 5, "numa").ok  # 代用有価証券が加わって通る


def test_collateral_cannot_be_sold_if_the_ratio_would_fall_below_the_open_limit(eco, monkeypatch):
    monkeypatch.setattr(market, "RISK_K", OLD_NUMA_RISK_K)
    a = eco.for_guild(G)
    a.wallet.credit(U, 20_000, "テスト")
    price = START["numa"]
    a.crypto.crypto_buy(U, 2_000, START["cs"], "cs")  # 担保評価 1,600
    a.bonds.bond_buy(U, "normal", 1_000, time.time())  # 担保評価 950
    assert a.margin.long_open(U, 40_000, price, 5, "numa").ok  # 16,000ペリカ分・担保3,200・必要3,840 → 担保余裕度 150%
    sold = a.crypto.crypto_sell(U, None, START["cs"], "cs")  # 売ると 108%
    assert not sold.ok and sold.reason.code == "crypto_collateral_locked" and a.crypto.crypto_holding(U, "cs")[0] > 0
    ok, why = a.bonds.bond_cancel(U, a.bonds.bond_list(U)["active"][0]["id"])  # 解約すると 125%
    assert not ok and why.code == "crypto_collateral_locked"
    assert a.margin.long_close(U, None, price, "numa").ok  # 建玉を閉じれば、売れる・解約できる
    assert a.crypto.crypto_sell(U, None, START["cs"], "cs").ok
    assert a.bonds.bond_cancel(U, a.bonds.bond_list(U)["active"][0]["id"])[0]


def test_selling_spot_is_free_when_there_are_no_margin_positions(eco):
    a = eco.for_guild(G)
    a.crypto.crypto_buy(U, 1_000, START["cs"], "cs")
    assert a.crypto.crypto_sell(U, None, START["cs"], "cs").ok


# ----------------------------- ロスカット ----------------------------- #
def test_long_is_cut_when_price_falls_and_the_loss_beyond_margin_becomes_debt(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 2_000, "テスト")  # 全財産が 3,000 になるよう、旧初期残高相当に揃える
    assert a.margin.long_open(U, 150_000, 100.0, 5).ok  # 15,000ペリカ分・担保3,000（全財産）。必要 1,200
    assert a.wallet.balance(U) == 0
    assert eco.margin.margin_losscut({"cs": 95.0}) == []  # 損失750 → 有効2,250 ÷ 必要1,140 ≒ 197%
    done = eco.margin.margin_losscut({"cs": 50.0})  # 半値: 損失7,500。担保3,000を超えた4,500が借金に
    assert done == [(G, U, "cs", "long", 7_500)] and a.margin.long_position(U)[0] == 0
    assert a.debt.debt(U) >= 4_500


def test_chain_losscut_stops_as_soon_as_the_ratio_recovers(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 20_000, "テスト")
    assert a.margin.long_open(U, 100_000, 100.0, 5, "cs").ok  # 10,000ペリカ分・担保2,000
    assert a.margin.long_open(U, 2_000, 1000.0, 5, "teio").ok  # 2,000ペリカ分・担保400
    done = eco.margin.margin_losscut({"cs": 70.0, "teio": 1000.0})  # csだけ30%下落: 損失3,000で、口座全体は債務超過
    assert [(s, side) for _, _, s, side, _ in done] == [("cs", "long")]  # 損の大きい cs を切れば、担保余裕度が戻る
    assert a.margin.long_position(U, "teio")[0] > 0  # teio は切らない


def test_forced_execution_closes_longs_too(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 20_000, "テスト")
    assert a.margin.long_open(U, 10_000, START["cs"], 2).ok
    with a.db.tx():
        covered = a.debt._seize_assets_for(G, U, 100_000, "テスト")
    assert covered > 0 and a.margin.long_positions(U) == [] and a.wallet.balance(U) == 0


# ----------------------------- コマンド ----------------------------- #
def make_cog(eco):
    from tests.infra.test_symbols import make_cog as _make

    return _make(eco)


def choice(value):
    return SimpleNamespace(value=value)


def test_order_long_then_holdings_show_the_ratio_and_settle_closes_it(eco):
    from tests.domain.test_market import It

    cog = make_cog(eco)
    eco.for_guild(G).wallet.credit(U, 20_000, "テスト")
    it = It()
    asyncio.run(invoke(MarketCog.order_stock, cog, it, choice("cs"), choice("long"), 2_000, choice(2)))
    assert "信用買い" in it.sent[-1]["embed"].title and "担保余裕度" in it.sent[-1]["embed"].description
    assert eco.for_guild(G).margin.long_position(U, "cs")[0] > 0
    it = It()
    asyncio.run(invoke(MarketCog.holdings, cog, it))
    desc = it.sent[-1]["embed"].description
    assert "信用買い" in desc and "担保余裕度" in desc
    assert ("long:cs", "🪙 CSトークン 信用買い") in cog.positions(U, G)
    it = It()
    asyncio.run(invoke(MarketCog.settle, cog, it, "long:cs", None))
    assert "売り戻しました" in it.sent[-1]["embed"].title and eco.for_guild(G).margin.long_positions(U) == []


def test_order_long_is_refused_when_ratio_is_too_low(eco, monkeypatch):
    monkeypatch.setattr(market, "RISK_K", OLD_NUMA_RISK_K)
    from tests.domain.test_market import It

    cog = make_cog(eco)
    eco.for_guild(G).wallet.credit(U, 20_000, "テスト")
    it = It()
    asyncio.run(invoke(MarketCog.order_stock, cog, it, choice("numa"), choice("long"), 800, choice(5)))
    assert it.sent[-1]["ephemeral"] and "担保余裕度" in it.sent[-1]["embed"].description
    assert eco.for_guild(G).margin.long_positions(U) == []


# ----------------------------- 信用金利（借入金利・貸株料） ----------------------------- #
T0 = 1_800_000_000.0
DAY_S = 86_400.0


def test_margin_interest_base_and_rates():
    assert market.margin_interest_base("long", 40_000.0, 8_000) == 32_000  # 借りている額
    assert market.margin_interest_base("long", 5_000.0, 6_000) == 0  # 担保のほうが多ければ、借入なし
    assert market.margin_interest_base("short", 40_000.0, 8_000) == 40_000  # 空売りは、建てた総額
    assert market.BORROW_RATE_PER_DAY["long"] > market.BORROW_RATE_PER_DAY["short"] > 0


def test_long_interest_is_taken_from_the_margin_after_a_day_and_goes_to_the_bank(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 100_000, "テスト")
    a.wallet.credit(2, 200_000, "テスト")
    a.bank.bank_deposit(2, 20_000, 1.0)
    assert a.margin.long_open(U, 40_000, 1000, 5, "cs").ok
    margin0 = a.margin.margin_position(U, "cs", "long")[2]
    assert eco.margin.margin_interest(T0) == []  # 数え始め
    deposit0 = a.bank.deposit_of(2)
    cash0 = a.bank.bank_status(T0 + DAY_S)["cash"]
    r_long = a.margin.margin_rates_info(T0 + DAY_S)["long_rate"]
    done = eco.margin.margin_interest(T0 + DAY_S)
    borrowed = 40_000 - margin0
    expected = int(borrowed * r_long)
    assert [(d[0], d[1], d[3], d[4]) for d in done] == [(G, U, "long", expected)]
    assert a.margin.margin_position(U, "cs", "long")[2] == margin0 - expected
    assert a.bank.deposit_of(2) == deposit0  # 信託には配らない（#33）
    s = a.bank.bank_status(T0 + DAY_S)
    assert s["cash"] == pytest.approx(
        cash0 + expected - s["thermostat"]["burned"]
    )  # サーモスタット経由で帝愛銀行の手元へ
    assert any(
        "信用金利" in x["reason"] for x in eco.db.conn.execute("SELECT reason FROM ledger WHERE user_id=?", (U,))
    )


def test_short_pays_a_borrow_fee_on_the_whole_position_and_small_amounts_wait(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 100_000, "テスト")
    assert a.margin.short_open(U, 10_000, 1000, 1, "cs").ok  # 建玉 10,000・担保 10,000
    eco.margin.margin_interest(T0)
    assert eco.margin.margin_interest(T0 + 300) == []  # 5分: 10未満は貯まるまで引かない
    m = a.margin.margin_position(U, "cs", "short")[2]
    rates_q = a.margin.margin_rates_info(T0 + 40 * DAY_S)
    net_day = market.short_net_fee_per_day(rates_q["r_t"], rates_q["short_borrow_fee"]["cs"], m, 10_000.0)
    expected = int(net_day * 40)
    done = eco.margin.margin_interest(T0 + 40 * DAY_S)
    assert done and done[0][4] == pytest.approx(expected, abs=1)
    assert a.margin.margin_position(U, "cs", "short")[2] == m - done[0][4]


def test_interest_never_takes_more_than_the_margin_and_no_double_charge(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 100_000, "テスト")
    assert a.margin.short_open(U, 10_000, 1000, 1, "cs").ok
    eco.margin.margin_interest(T0)
    eco.margin.margin_interest(T0 + 10_000 * DAY_S)  # 非常に長い間
    assert a.margin.margin_position(U, "cs", "short")[2] >= 0
    again = eco.margin.margin_interest(T0 + 10_000 * DAY_S)  # 同じ時刻に、もう一度: 追加で引かれない
    assert again == []


# ----------------------------- 最低担保の案内(#69・#75・#78) ----------------------------- #
def test_min_collateral_message_asks_for_more_collateral(eco):
    from cogs.shared.messages import format_failure

    a = eco.for_guild(G)
    set_price(eco, "cs", 1.0)
    res = a.margin.long_open(U, 18 * market.UNIT, 1.0, 2)  # 総額18ペリカ・2倍 → 担保9
    assert not res.ok
    text = format_failure(res.reason)
    assert "担保が 10ペリカ 未満" in text and "証拠金を増やしてください" in text and "枚数" not in text
    assert a.margin.long_open(U, 19 * market.UNIT, 1.0, 2).ok  # 担保 ceil(9.5)=10 なら建てられる


def test_min_collateral_message_says_the_balance_is_not_enough(eco):
    from cogs.shared.messages import format_failure

    a = eco.for_guild(G)
    a.wallet.set_balance(U, 5, "テスト")  # 残高5ペリカ: 最低担保10に届かない
    set_price(eco, "cs", 1.0)
    res = a.margin.long_open(U, 15 * market.UNIT, 1.0, 2)  # 担保 ceil(7.5)=8
    text = format_failure(res.reason)
    assert not res.ok and "残高 5ペリカ では足りません" in text


# ------------------------------------------------------------------ #
# Stage 3 (#129 分離CF_short・逆日歩・未払い金利回収)
# ------------------------------------------------------------------ #
def test_short_rebate_pays_only_on_cash_margin_and_not_substitute_collateral(eco):
    """平時余剰下では現金証拠金1倍空売りはリベート受取(+)、代用有価証券担保の高レバ空売りは逆日歩支払(-)。"""
    a = eco.for_guild(G)
    # 銀行に十分な超過準備（余剰）を確保する（S >= E）
    a.bank.bank_sync_for(G, T0)
    with eco.db.tx():
        a.bank.bank_set_for(G, 1_000_000.0, 0.0)
    set_price(eco, "cs", 1000.0)
    # User 1: 現金証拠金 10,000 (1倍・M=N)
    a.wallet.credit(1, 50_000, "テスト")
    assert a.margin.short_open(1, 10_000, 1000.0, 1, "cs").ok
    # User 2: 現物 50,000 を代用担保にしつつ 5倍空売り (M=2,000, N=10,000)
    a.wallet.credit(2, 100_000, "テスト")
    assert a.crypto.crypto_buy(2, 50_000, 1000.0, "gold").ok
    assert a.margin.short_open(2, 10_000, 1000.0, 5, "cs").ok

    m1_0 = a.margin.margin_position(1, "cs", "short")[2]
    m2_0 = a.margin.margin_position(2, "cs", "short")[2]
    eco.margin.margin_interest(T0)
    eco.margin.margin_interest(T0 + 2 * DAY_S)
    # User 1 は現金証拠金 r_t*M > f_borrow*N のためリベートを受取り担保が増える
    assert a.margin.margin_position(1, "cs", "short")[2] > m1_0
    # User 2 は代用株にリベートが付かないため f_borrow*N > r_t*M となり担保が引かれる
    assert a.margin.margin_position(2, "cs", "short")[2] == m2_0  # 2日ではまだ<10（2*(5-6)=? いや5-0.6*2）
    eco.margin.margin_interest(T0 + 10 * DAY_S)
    assert a.margin.margin_position(2, "cs", "short")[2] < m2_0


def test_short_borrow_fee_tight_bank_and_pin_gap_fee_uncapped():
    """銀行逼迫時は銘柄ボラ順に貸株料が上がり、ストップ高張り付き時は上限キャップなしでギャップ保険料が加算される。"""
    r_t, r_eff_tight = 0.003, 0.05
    fees = [market.short_borrow_fee_per_day(k, r_t, r_eff_tight, pin=0) for k in ("numa", "cs", "teio", "gold")]
    assert fees[0] > fees[1] > fees[2] > fees[3]
    fee_pin = market.short_borrow_fee_per_day("numa", r_t, r_eff_tight, pin=1)
    assert fee_pin == pytest.approx(fees[0] + market.SHORT_PIN_GAP_FEE)
    assert fee_pin > 0.02
    fee_pin_normal = market.short_borrow_fee_per_day("gold", r_t, r_t, pin=1)
    assert fee_pin_normal == pytest.approx(market.BORROW_RATE_PER_DAY["short"] + market.SHORT_PIN_GAP_FEE)


def test_unpaid_interest_persists_reduces_equity_and_settles_to_bank_claim(eco):
    """未払い信用金利は切り捨て消滅せず、unpaid_fee として有効証拠金を押し下げ決済時に owe_for 回収される。"""
    a = eco.for_guild(G)
    set_price(eco, "cs", 1000.0)
    a.wallet.credit(U, 50_000, "テスト")
    assert a.margin.long_open(U, 10_000, 1000.0, 5, "cs").ok  # 担保 2,000・借入 8,000
    eco.margin.margin_interest(T0)
    # 極端な流動性逼迫で多額の金利を発生させ、担保 2,000 を枯渇＋未払いにする
    a.wallet.credit(2, 20_000, "テスト")
    a.bank.bank_deposit(2, 10_000, T0)
    with eco.db.tx():
        a.bank.bank_set_for(G, 0.0, 0.0)  # S = -req_reserve << 0
    eco.margin.margin_interest(T0 + 30 * DAY_S)
    assert a.margin.margin_position(U, "cs", "long")[2] == 0
    unpaid = a.margin.margin_unpaid_fees(U)[("long", "cs")]
    assert unpaid > 0
    status = a.margin.margin_status(U, START)
    assert status["equity"] < 0
    # 決済すると損益・金利未払いが owe_for(..., bank_claim=unpaid) 経由で借金・銀行回収債権に計上される
    a.wallet.set_balance(U, 0, "回収確認用")
    res = a.margin.margin_close(U, "long", None, 1000.0, "cs")
    assert res.ok and a.margin.margin_unpaid_fees(U) == {}
    assert a.debt.debt(U) >= int(unpaid)
    row = eco.db.conn.execute("SELECT bank_claim FROM teiai_debts WHERE guild_id=? AND user_id=?", (G, U)).fetchone()
    assert row["bank_claim"] >= int(unpaid)


def test_margin_close_taxes_net_profit_after_unpaid_interest_and_spread(eco, monkeypatch):
    """決済の課税対象と profit は、未払い金利と売買スプレッドを控除した純利益（#467）。"""
    a = eco.for_guild(G)
    set_price(eco, "cs", 1000.0)
    a.wallet.credit(U, 50_000, "テスト")
    assert a.margin.long_open(U, 10_000, 1000.0, 2, "cs").ok  # 建玉 10,000・担保 5,000
    with eco.db.tx():
        eco.db.conn.execute(
            "UPDATE margin_positions SET unpaid_fee = 300 "
            "WHERE guild_id = ? AND user_id = ? AND symbol = 'cs' AND side = 'long'",
            (G, U),
        )
    monkeypatch.setattr(a.margin, "_spread_for", lambda symbol: 0.01)  # 売買スプレッド 1%
    res = a.margin.long_close(U, None, 1100.0, "cs")
    assert res.ok
    fee = math.ceil(round(10_000 * 1100.0 / market.UNIT * 0.01, 6))  # 決済額 11,000 の 1% = 110
    expected_net = 1_000 - 300 - fee  # 含み益 1,000 − 未払い金利 300 − スプレッド 110
    assert res.profit == expected_net  # owe=True でも fee を控除する
    row = eco.db.conn.execute(
        "SELECT SUM(amount) AS pnl FROM realized_pnl_entries WHERE guild_id = ? AND user_id = ? AND taxable = 1",
        (G, U),
    ).fetchone()
    assert row["pnl"] == expected_net  # 課税対象もグロス pnl（1,000）ではなく純利益


def test_stage3_embeds_have_zero_math_jargon_and_show_intuitive_numbers(eco):
    """#156: Discord の画面には CIR/HJB/VaR/PIN/シャドー価格 等の専門用語を出さない。"""
    from cogs.market.cog import MarketCog
    from cogs.teiai.panel import panel_embed
    from tests.fakes import must
    from tests.support import make_market_cog, make_test_bot

    a = eco.for_guild(G)
    a.wallet.credit(U, 50_000, "テスト")
    a.bank.bank_deposit(U, 10_000, T0)
    set_price(eco, "cs", 1000.0)
    a.margin.short_open(U, 10_000, 1000.0, 1, "cs")

    bot = make_test_bot(repos=eco)
    mcog: MarketCog = make_market_cog(bot)
    mcog._market_svc.latest_prices()
    teiai_em = panel_embed(bot.services.teiai, G, U)
    summary_em = mcog.summary_embed(G)
    holdings_em = mcog.holdings_embed(U, G)

    for em in (teiai_em, summary_em, holdings_em):
        text = "\n".join(
            [must(em.title), em.description or "", em.footer.text or ""] + [f"{f.name} {f.value}" for f in em.fields]
        )
        for jargon in ("CIR", "HJB", "VaR", "PIN", "シャドー価格", "ポテンシャル", "無差別"):
            assert jargon not in text
    assert "定着待ち" in "\n".join(f"{f.value}" for f in teiai_em.fields)
    assert "信用の日利" in (summary_em.description or "")


def test_margin_rates_info_reflects_rumor_pin_surcharge_and_ui_shows_it(eco):
    """#315: 噂・決算リークによる情報漏洩度 π の上乗せが margin_rates_info と市況表示に反映される。"""
    from cogs.market.embeds import _margin_rates_line
    from domain import rumor

    a = eco.for_guild(G)
    base = a.margin.margin_rates_info(T0)
    assert base["leak_add"]["cs"] == 0.0
    assert base["long_rates"]["cs"] == pytest.approx(base["long_rate"])

    # cs にリーク（market_rumors）を発生させる
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO market_rumors (symbol, leak_ts, jump_at, direction, size, real, hint, resolved) "
            "VALUES ('cs', ?, ?, 1, 0.20, 1, 1, 0)",
            (T0 - 60, T0 + 3600),
        )
    after = a.margin.margin_rates_info(T0)
    pi = eco.market_events.pin_map(T0)["cs"]
    expected_add = rumor.borrow_pin_rate_per_day(pi)
    assert expected_add > 0
    assert after["leak_add"]["cs"] == pytest.approx(expected_add)
    assert after["leak_add"]["teio"] == 0.0
    assert after["long_rates"]["cs"] == pytest.approx(base["long_rate"] + expected_add)
    assert after["short_borrow_fee"]["cs"] == pytest.approx(base["short_borrow_fee"]["cs"] + expected_add)
    assert after["short_rebate_1x"]["cs"] == pytest.approx(base["short_rebate_1x"]["cs"] - expected_add)

    line = _margin_rates_line(after)
    assert "上乗せ中" in line and "逆日歩" in line and "噂・決算リーク" in line


def test_margin_open_full_balance_succeeds_with_spread_deducted_from_collateral(eco, monkeypatch):
    """残高満額（100%）の建玉でも、スプレッドは預かり額から差し引かれるので約定する。

    以前は「担保 + スプレッド ≤残高」が必要で、100%注文はスプレッド分だけ不足して弾かれた。
    現在は「預かり額 ≤残高」でよく、スプレッドは預かり額から差し引かれて実質担保になる。
    """
    a = eco.for_guild(G)
    set_price(eco, "cs", 1000.0)
    monkeypatch.setattr(a.margin, "_spread_for", lambda symbol: 0.02)  # 売買スプレッド 2%

    bal = a.wallet.balance(U)
    assert bal > 0

    # 残高ちょうどを預かり額にする最大口数を二分探索で求める
    lev = 2
    lo, hi = 1, bal * lev * market.UNIT // 1000 + 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        notional = mid * 1000.0 / market.UNIT
        if math.ceil(round(notional / lev, 6)) <= bal:
            lo = mid
        else:
            hi = mid - 1
    units = lo
    notional = units * 1000.0 / market.UNIT
    expected_margin = math.ceil(round(notional / lev, 6))
    expected_fee = math.ceil(round(notional * 0.02, 6))
    assert expected_margin <= bal  # 預かり額は残高内
    assert expected_fee > 0  # スプレッドが発生している

    bank_cash_before = eco.db.conn.execute("SELECT cash FROM teiai_bank WHERE guild_id = ?", (G,)).fetchone()
    bank_cash_before = bank_cash_before["cash"] if bank_cash_before else 0.0

    res = a.margin.long_open(U, units, 1000.0, lev, "cs")
    assert res.ok, res.reason
    assert res.money == expected_margin  # 預かり総額（スプレッド込み）

    # ポジションに記録される担保は「預かり額 − スプレッド」
    _units, _entry, recorded_margin = a.margin.margin_position(U, "cs", "long")
    assert recorded_margin == expected_margin - expected_fee

    # 残高は預かり額ちょうど引かれる（スプレッドの二重取りはない）
    assert a.wallet.balance(U) == bal - expected_margin

    # スプレッド分は帝愛銀行の手元現金に増えている
    bank_cash_after = eco.db.conn.execute("SELECT cash FROM teiai_bank WHERE guild_id = ?", (G,)).fetchone()
    bank_cash_after = bank_cash_after["cash"] if bank_cash_after else 0.0
    assert bank_cash_after > bank_cash_before

    # 台帳は担保とスプレッドの 2 行に分かれる（資金フロー集計の「売買スプレッド」に残す）
    rows = eco.db.conn.execute(
        "SELECT kind, delta FROM ledger WHERE guild_id = ? AND user_id = ? AND kind IN ('margin_deposit','margin_spread')",
        (G, U),
    ).fetchall()
    assert {r["kind"]: r["delta"] for r in rows} == {
        "margin_deposit": -(expected_margin - expected_fee),
        "margin_spread": -expected_fee,
    }
