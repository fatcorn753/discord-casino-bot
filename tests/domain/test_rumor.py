"""平時の噂イベントと情報漏洩度 PIN（#155）のテスト。純粋ロジック + リポジトリ + スナイプ防衛の結合。"""

import random
import time
from types import SimpleNamespace

import pytest

from domain import earnings as ea
from domain import market, rumor
from domain import options as opt
from infra.db.repositories import open_repositories

pytestmark = pytest.mark.real_scope

SYMBOLS = [s.key for s in market.SYMBOLS]


# ----------------------------- 純粋なロジック ----------------------------- #
def test_plan_rumor_hides_the_trigger_time_and_mixes_real_and_dud():
    rng = random.Random(7)
    plans = [rumor.plan_rumor(1000.0, rng, SYMBOLS) for _ in range(500)]
    waits = [(p["jump_at"] - p["leak_ts"]) / 3600 for p in plans]
    assert min(waits) >= rumor.LEAK_HOURS_MIN and max(waits) <= rumor.LEAK_HOURS_MAX  # 発動は 2〜8時間先（非公開）
    assert 3.5 < sum(waits) / len(waits) < rumor.MEAN_LEAK_HOURS + 0.5  # 平均は mean_leak_hours 付近（クリップ込み）
    sizes = [p["size"] for p in plans]
    assert min(sizes) >= rumor.SIZE_RANGE[0] and max(sizes) <= rumor.SIZE_RANGE[1]
    real = sum(p["real"] for p in plans) / len(plans)
    assert 0.6 < real < 0.8  # 空騒ぎ（ガセ騒動）が 3 割ほど混ざる
    assert {p["symbol"] for p in plans} <= set(SYMBOLS)
    assert all(p["hint"] in (-1, 1) and p["direction"] in (-1, 1) for p in plans)


def test_rumor_jump_factor_is_a_martingale_even_with_duds():
    rng = random.Random(11)
    n = 20000
    total = 0.0
    for _ in range(n):
        p = rumor.plan_rumor(0.0, rng, ["cs"])
        z = rumor.jump_factor(p["direction"], p["size"]) if p["real"] else 1.0  # 空騒ぎは倍率 1（変動ゼロ）
        total += z
    assert total / n == pytest.approx(1.0, abs=0.01)  # 算術期待値は厳密に E[Z] = 1


def test_pin_of_is_x_over_1_plus_x_and_peacetime_is_about_one_percent():
    assert rumor.pin_of(0.0) == 0.0
    assert rumor.pin_of(rumor.BASE_X_MEAN) == pytest.approx(0.01, abs=0.001)  # 平時 π0 ≈ 0.01
    assert rumor.pin_of(rumor.LEAK_X) == pytest.approx(0.259, abs=0.01)  # 噂リーク中
    assert rumor.pin_of(1.0) == 0.5
    assert rumor.pin_of(10.0) > 0.9


def test_base_x_step_reverts_to_mean_and_stays_non_negative():
    assert rumor.base_x_step(5.0, 0.0, 0.0) == 5.0
    stepped = rumor.base_x_step(5.0, 100.0, 0.0)  # 十分時間が経てば平均へ
    assert rumor.BASE_X_MEAN - 0.001 < stepped < rumor.BASE_X_MEAN + 0.001
    assert rumor.base_x_step(0.0, 1.0, -50.0) >= 0.0  # 大きな負の揺れでも 0 未満にならない


def test_trade_spread_is_nearly_zero_in_peacetime_and_wide_when_leaking():
    calm = rumor.trade_spread_rate(rumor.pin_of(rumor.BASE_X_MEAN))
    leaking = rumor.trade_spread_rate(rumor.pin_of(rumor.BASE_X_MEAN + rumor.LEAK_X))
    assert calm < 0.001  # 平時はほぼ 0%（η·π0·I）
    assert 0.005 < leaking < 0.02  # 噂リーク中は片道 1% 前後（往復 1〜2% 程度・#155）


def test_borrow_rate_keeps_short_below_long_at_any_pin():
    r_t = r_eff = market.BASE_RISK_FREE_PER_DAY
    for pin in (0.0, 0.01, 0.27, 0.5, 0.9):
        add = rumor.borrow_pin_rate_per_day(pin)
        short = market.short_borrow_fee_per_day("cs", r_t, r_eff) + add
        long_ = market.long_borrow_rate_per_day(r_eff) + add
        assert 0 < short < long_  # 無裁定の並び（全項非負の上乗せ）は全域で保存
        assert short >= market.BORROW_RATE_PER_DAY["short"]  # 基底の貸株料は維持
    assert (
        market.short_borrow_fee_per_day("cs", r_t, r_eff) + rumor.borrow_pin_rate_per_day(0.4)
        > market.BORROW_RATE_PER_DAY["short"] + 0.03
    )  # 逆日歩が立つ


def test_buy_and_sell_quote_charge_the_dynamic_spread():
    units0, total0, fee0 = market.buy_quote(10_000, 100.0)
    units1, total1, fee1 = market.buy_quote(10_000, 100.0, spread=0.01)
    assert fee0 == 0 and fee1 > 0 and total1 <= 10_000 and units1 <= units0
    proceeds0, fee0 = market.sell_quote(100_000, 100.0)
    proceeds1, fee1 = market.sell_quote(100_000, 100.0, spread=0.01)
    assert fee0 == 0 and fee1 == pytest.approx(100, abs=1) and proceeds1 < proceeds0


def test_required_margin_adds_the_earnings_jump_to_the_target_symbol_only():
    jump = ea.margin_jump_variance()
    base = market.required_margin({"numa": 100_000.0})
    with_jump = market.required_margin({"numa": 100_000.0}, {"numa": jump})
    assert with_jump == pytest.approx(market.RISK_K * 100_000 * (market.BY_KEY["numa"].sigma ** 2 + jump) ** 0.5)
    assert with_jump / 100_000 > 0.5  # #155: 必要証拠金率が約 52% へ引き上がる（5倍の20%担保では建てられない）
    assert market.required_margin({"cs": 100_000.0}, {"numa": jump}) == pytest.approx(
        market.required_margin({"cs": 100_000.0})
    )  # 対象外の銘柄には効かない
    assert base < with_jump


def test_option_variance_and_spread_rise_with_pin():
    base = opt.total_variance("cs", 6 * 3600, 0.0, [])
    pinned = opt.total_variance("cs", 6 * 3600, 0.0, [{"symbol": "cs", "pin": 0.4}])
    ticks = 6 * 3600 / opt.TICK_SECONDS
    assert pinned > base
    assert pinned - base == pytest.approx(0.4 * rumor.pin_variance_per_tick(len(market.SYMBOLS)) * ticks)
    ask0 = opt.ask_per_unit("call", "cs", 1000.0, 1030.0, 3600, 0.0, [])
    ask1 = opt.ask_per_unit("call", "cs", 1000.0, 1030.0, 3600, 0.0, [{"symbol": "cs", "pin": 0.4}])
    bid0 = opt.bid_per_unit("call", "cs", 1000.0, 1030.0, 3600, 0.0, [])
    bid1 = opt.bid_per_unit("call", "cs", 1000.0, 1030.0, 3600, 0.0, [{"symbol": "cs", "pin": 0.4}])
    assert ask1 > ask0  # IV も上がる（逆日歩が高い銘柄ほどプレミアムが高い）
    assert (ask1 - bid1) > (ask0 - bid0)  # かつスプレッド（買値−売値）が広がる
    # 逆日歩（PIN）が高い銘柄ほど IV も上がるので、方向不明のままの両建て（ストラドル）は封鎖される
    assert opt.effective_spread(0.4) > opt.effective_spread(0.0) == opt.SPREAD


def test_memo_prices_escalate_with_sold_slots():
    assert rumor.earnings_memo_price(5000, 0, ea.SHOP_STEP_PCT, ea.SHOP_PRICE_CAP) == 5000
    assert rumor.earnings_memo_price(5000, 1, ea.SHOP_STEP_PCT, ea.SHOP_PRICE_CAP) == 7500
    assert rumor.earnings_memo_price(5000, 100, ea.SHOP_STEP_PCT, ea.SHOP_PRICE_CAP) == ea.SHOP_PRICE_CAP  # 頭打ち
    assert rumor.rumor_memo_price(1000.0, rumor.SHOP_STOCK, rumor.SHOP_STOCK) == 1000  # 残り最大で基準額
    assert rumor.rumor_memo_price(1000.0, 1, rumor.SHOP_STOCK) > 1000  # 残りが減ると逓増


# ----------------------------- リポジトリ結合 ----------------------------- #
@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db"), strict=True)
    now = time.time()
    for s in market.SYMBOLS:
        e.market.market_set(now, s.start, 0, s.key)
    return e


def _force_rumor(eco, now, rng):
    """噂を1つ発生させ、時刻を「実いま」に正規化して返す（leak は1分前、発動は7時間後）。"""
    for i in range(3000):
        r = eco.market_events.rumor_step(now + i * 60, rng)
        if r is not None:
            break
    else:
        raise AssertionError("rumor never started")
    with eco.db.tx():
        eco.db.conn.execute(
            "UPDATE market_rumors SET leak_ts=?, jump_at=? WHERE symbol=? AND leak_ts=?",
            (now - 60, now + 7 * 3600, r["symbol"], r["leak_ts"]),
        )
    return {**r, "leak_ts": now - 60, "jump_at": now + 7 * 3600}


def test_rumor_step_initializes_pin_and_leak_raises_it_only_for_the_target(eco):
    now = time.time()
    rng = random.Random(42)
    r = _force_rumor(eco, now, rng)
    t = r["leak_ts"] + 60  # 漏れ始めてすぐ
    pins = eco.market_events.pin_map(t)
    assert pins[r["symbol"]] == pytest.approx(rumor.pin_of(rumor.BASE_X_MEAN + rumor.LEAK_X), abs=0.05)
    for k in SYMBOLS:
        if k != r["symbol"]:
            assert pins[k] < 0.05  # ほかの銘柄は平時のまま
    assert eco.market_events.active_rumor(t)["symbol"] == r["symbol"]
    assert eco.market_events.rumor_jumps_due(t) == []  # まだ発動していない
    due = eco.market_events.rumor_jumps_due(r["jump_at"] + 1)
    assert [x["symbol"] for x in due] == [r["symbol"]] and eco.market_events.rumor_jumps_due(r["jump_at"] + 2) == []


def test_leaking_symbol_is_charged_a_spread_and_calm_one_is_not(eco):
    now = time.time()
    rng = random.Random(43)
    r = _force_rumor(eco, now, rng)
    g = eco.for_guild(10)
    g.wallet.credit(1, 1_000_000, "テスト")
    hot = g.crypto.crypto_buy(1, 10_000, market.BY_KEY[r["symbol"]].start, r["symbol"])
    calm_key = "cs" if r["symbol"] != "cs" else "gold"
    calm = g.crypto.crypto_buy(1, 10_000, market.BY_KEY[calm_key].start, calm_key)
    assert hot.ok and calm.ok
    # 噂が漏れている銘柄は大きく、平時の銘柄はほぼ0（π0 の分だけ）の動的スプレッド
    assert hot.fee > 10 * max(1, calm.fee)


def test_announced_earnings_target_cannot_be_sniped_with_5x_leverage(eco):
    """#155: 告知後の決算対象銘柄は必要証拠金が上がり、発表直前の 5倍スナイプは受け付けられない。"""
    now = time.time()
    ev = eco.earnings.earnings_ensure(now, 9.0, random.Random(5))
    assert ev is not None
    sym = ev["symbol"]
    assert eco.earnings.earnings_margin_jump(ev["announce_at"] - 60) == {}  # 告知前はまだ上がらない
    # 実時計（リポジトリの _now）が「告知後・発表前」に入るよう、曜日に依らず日時を動かす
    with eco.db.tx():
        eco.db.conn.execute(
            "UPDATE earnings SET announce_at=?, release_at=? WHERE symbol=? AND release_at=?",
            (now - 60, now + 3600, sym, ev["release_at"]),
        )
    assert eco.earnings.earnings_margin_jump(now) == {sym: ea.margin_jump_variance()}
    g = eco.for_guild(10)
    g.wallet.credit(1, 5_000_000, "テスト")
    price = market.BY_KEY[sym].start
    res = g.margin.short_open(1, 1000, price, 5, sym)  # 建玉 5000×price。5倍なら担保 20% だが…
    assert not res.ok and res.reason.code == "margin_ratio_too_low"  # ジャンプ分散の織り込みで却下
    other = "cs" if sym != "cs" else "teio"
    assert g.margin.short_open(1, 1000, market.BY_KEY[other].start, 5, other).ok  # 対象外なら通る


def test_rumor_jump_moves_the_fair_price_martingale_preserving(eco, monkeypatch):
    from tests.support import make_market_cog, make_test_bot

    now = time.time()
    for s in market.SYMBOLS:
        eco.market.market_set(now - 86400 + 1, s.start, 0, s.key)
        eco.market.market_set(now - 10, s.start, 0, s.key)
    rng = random.Random(42)
    r = _force_rumor(eco, now, rng)
    with eco.db.tx():  # 発動時刻を「もう過ぎた」ことにする
        eco.db.conn.execute(
            "UPDATE market_rumors SET jump_at=? WHERE symbol=? AND leak_ts=?", (now - 1, r["symbol"], r["leak_ts"])
        )
    bot = make_test_bot(repos=eco)
    cog = make_market_cog(bot)
    monkeypatch.setattr(market, "next_prices", lambda prices, rng_, vol=None, **_kw: (dict(prices), 0))
    before = eco.market.market_fair_get(r["symbol"]) or market.BY_KEY[r["symbol"]].start
    cog.step_prices()
    after = eco.market.market_fair_get(r["symbol"])
    if r["real"]:
        assert after == pytest.approx(round(before * rumor.jump_factor(r["direction"], r["size"]), 2), abs=0.02)
    else:
        assert after == pytest.approx(before, abs=0.02)  # 空騒ぎは動かない


def test_daily_memo_uses_the_common_signal_and_can_be_a_rumor_memo(eco):
    a = eco.for_guild(10)
    now = time.time()
    ev = eco.earnings.earnings_ensure(now, 9.0, random.Random(5))
    always = SimpleNamespace(random=lambda: 0.0)
    memo = a.earnings.earnings_memo(1, ev["release_at"] - 3600, always)
    assert memo is not None and memo.kind == "earnings" and memo.hint == ev["leak_hint"]  # 共通シグナル
    # 噂が漏れている間は、決算メモの抽選に外れると噂メモが届くことがある（#155）
    rng = random.Random(42)
    r = _force_rumor(eco, now, rng)
    t = r["leak_ts"] + 60
    got = None
    for i in range(50):
        got = a.earnings.earnings_memo(100 + i, t, random.Random(1000 + i))
        if got is not None:
            break
    assert got is not None and got.kind == "rumor" and got.hint == r["hint"]  # 噂の共通シグナルと同じ
    assert got.truth == pytest.approx(rumor.MEMO_TRUTH)


def test_rumor_memo_shop_scales_with_capacity_and_sells_out(eco):
    now = time.time()
    rng = random.Random(44)
    r = _force_rumor(eco, now, rng)
    t = r["leak_ts"] + 60
    g = eco.for_guild(10)
    stock = g.earnings.rumor_stock(t)
    assert stock == {"left": rumor.SHOP_STOCK, "total": rumor.SHOP_STOCK}
    p1 = g.earnings.rumor_price(t, 1_000_000)
    assert p1 == max(1, round(1_000_000 * rumor.SHOP_BASE_PCT))  # 基準額 = E × 割合
    for uid in range(1, rumor.SHOP_STOCK + 1):
        g.wallet.credit(uid, 1_000_000, "テスト")
        price = g.earnings.rumor_price(t, 1_000_000)
        ok, memo = g.earnings.rumor_buy(uid, t, price, random.Random(uid))
        assert ok and memo.kind == "rumor" and memo.hint == r["hint"]
    assert g.earnings.rumor_stock(t)["left"] == 0
    assert g.earnings.rumor_price(t, 1_000_000) > p1  # 残りが減って逓増
    g.wallet.credit(99, 1_000_000, "テスト")
    ok, why = g.earnings.rumor_buy(99, t, 10**9, random.Random(99))
    assert not ok and why.code == "rumor_sold_out"
    assert g.earnings.rumor_stock(now - 10**9) is None  # 噂がなければ売っていない
