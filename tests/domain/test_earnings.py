"""定期決算イベント（毎週火曜13:30）と、デイリーの裏情報メモ。"""

import asyncio
import datetime
import math
import random
import time
from types import SimpleNamespace

import pytest

from domain import earnings as ea
from domain import market
from infra.db.repositories import open_repositories
from tests.fakes import as_interaction
from tests.support import make_market_cog, make_shop_cog, make_test_bot

pytestmark = pytest.mark.real_scope

TZ = 9.0
JST = datetime.timezone(datetime.timedelta(hours=TZ))


def ts(y, m, d, hh, mm=0):
    return datetime.datetime(y, m, d, hh, mm, tzinfo=JST).timestamp()


# 2026-11-10 は火曜日
TUE_BEFORE = ts(2026, 11, 10, 12, 0)
TUE_AFTER = ts(2026, 11, 10, 14, 0)


# ----------------------------- 純粋なロジック ----------------------------- #
def test_next_release_is_the_coming_tuesday_1330_and_announce_is_the_monday_9am_before():
    assert ea.next_release(TUE_BEFORE, TZ) == ts(2026, 11, 10, 13, 30)
    assert ea.next_release(TUE_AFTER, TZ) == ts(2026, 11, 17, 13, 30)  # 発表のあとは、来週
    assert ea.next_release(ts(2026, 11, 13, 9), TZ) == ts(2026, 11, 17, 13, 30)  # 金曜からでも、次の火曜
    assert ea.announce_time(ts(2026, 11, 10, 13, 30), TZ) == ts(2026, 11, 9, 9, 0)


def test_plan_picks_a_target_and_size_and_sometimes_a_surprise():
    rng = random.Random(1)
    plans = [ea.plan(TUE_BEFORE, TZ, rng) for _ in range(400)]
    assert {p["symbol"] for p in plans} == set(ea.SYMBOLS) and {p["direction"] for p in plans} == {1, -1}
    sizes = [p["size"] for p in plans]
    assert min(sizes) >= ea.SIZE_RANGE[0] and max(sizes) <= ea.SURPRISE_RANGE[1]
    surprise = sum(s >= ea.SURPRISE_RANGE[0] for s in sizes) / len(sizes)
    assert 0.08 < surprise < 0.25  # 大サプライズは、ときどき
    assert all(
        s >= ea.SURPRISE_RANGE[0] > market.DAILY_LIMIT for s in sizes if s > ea.SIZE_RANGE[1]
    )  # 値幅制限を突き抜ける


def test_factor_is_a_martingale_exactly():
    # #155: exp(±s)/cosh(s) なので、上下50/50の算術期待値は厳密に E[Z] = 1（Jensen バイアスなし）
    for size in (0.08, 0.22, 0.35, 0.6):
        up, down = ea.factor(1, size), ea.factor(-1, size)
        assert (up + down) / 2 == pytest.approx(1.0, abs=1e-12)
        assert up * down == pytest.approx(1 / math.cosh(math.log1p(size)) ** 2)


def test_memo_direction_is_true_about_sixtyfive_percent_of_the_time():
    rng = random.Random(3)
    hits = sum(ea.memo_direction(1, rng) == 1 for _ in range(4000)) / 4000
    assert 0.61 < hits < 0.69  # #155: 確度は 60〜65% 帯へ適正化


# ----------------------------- 記録と発表 ----------------------------- #
@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db"), strict=True)
    for s in market.SYMBOLS:
        e.market.market_set(time.time(), s.start, 0, s.key)
    return e


def test_ensure_creates_one_pending_earnings_and_it_is_public_only_after_the_monday_announce(eco):
    rng = random.Random(5)
    ev = eco.earnings.earnings_ensure(ts(2026, 11, 8, 12), TZ, rng)  # 日曜
    assert ev is not None and eco.earnings.earnings_ensure(ts(2026, 11, 8, 13), TZ, rng) is None  # 発表前は、1つだけ
    assert eco.earnings.earnings_upcoming(ts(2026, 11, 8, 12)) is None  # 月曜9:00までは、公開しない
    pub = eco.earnings.earnings_upcoming(ts(2026, 11, 9, 9, 1))
    assert pub["symbol"] == ev["symbol"] and "direction" not in pub and "size" not in pub  # 方向と大きさは、漏れない
    assert [(r["symbol"], r["release_at"]) for r in eco.earnings.earnings_to_announce(ts(2026, 11, 9, 9, 1))] == [
        (ev["symbol"], ev["release_at"])
    ]
    assert eco.earnings.earnings_to_announce(ts(2026, 11, 9, 10)) == []  # 告知は、1回だけ


def test_release_marks_it_done_once_and_the_next_one_is_planned_for_next_week(eco):
    eco.earnings.earnings_ensure(ts(2026, 11, 8, 12), TZ, random.Random(5))
    assert eco.earnings.earnings_release_due(ts(2026, 11, 10, 13, 29)) == []
    due = eco.earnings.earnings_release_due(ts(2026, 11, 10, 13, 30))
    assert len(due) == 1 and eco.earnings.earnings_release_due(ts(2026, 11, 10, 14)) == []
    nxt = eco.earnings.earnings_ensure(ts(2026, 11, 10, 14), TZ, random.Random(6))
    assert nxt["release_at"] == ts(2026, 11, 17, 13, 30)


# ----------------------------- 価格への反映 ----------------------------- #
def make_cog(eco):
    bot = make_test_bot(repos=eco)
    return make_market_cog(bot)


def test_release_moves_the_fair_price_and_a_surprise_pins_the_displayed_price(eco, monkeypatch):
    cog = make_cog(eco)
    now = time.time()
    for s in market.SYMBOLS:
        eco.market.market_set(now - 86400 + 1, s.start, 0, s.key)
        eco.market.market_set(now - 10, s.start, 0, s.key)
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size) VALUES ('teio', ?, ?, 1, 0.5)",
            (now - 3 * 86400, now - 1),
        )
    monkeypatch.setattr(
        market, "next_prices", lambda prices, rng, vol=None, **_kw: (dict(prices), 0)
    )  # 地合いの揺れは無し
    shown, _ = cog.step_prices()
    start = market.BY_KEY["teio"].start
    # 理論価格は factor(1, 0.5)（#155: cosh 補正つきで E[Z]=1 の倍率）
    assert eco.market.market_fair_get("teio") == pytest.approx(round(start * ea.factor(1, 0.5), 2), abs=0.02)
    assert eco.market.market_fair_get("teio") > start * 1.3  # サプライズは値幅制限を突き抜ける
    assert shown["teio"] == pytest.approx(round(start * 1.3, 2), abs=0.02)  # 画面は +30% で止まる
    assert eco.market.market_pin("teio") == 1  # ストップ高に張り付く
    assert cog._earnings_results and cog._earnings_results[0]["symbol"] == "teio"
    assert eco.market.market_pin("cs") == 0


def test_ordinary_earnings_stay_inside_the_band_and_do_not_pin(eco, monkeypatch):
    cog = make_cog(eco)
    now = time.time()
    for s in market.SYMBOLS:
        eco.market.market_set(now - 86400 + 1, s.start, 0, s.key)
        eco.market.market_set(now - 10, s.start, 0, s.key)
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size) VALUES ('numa', ?, ?, -1, 0.15)",
            (now - 3 * 86400, now - 1),
        )
    monkeypatch.setattr(market, "next_prices", lambda prices, rng, vol=None, **_kw: (dict(prices), 0))
    shown, _ = cog.step_prices()
    start = market.BY_KEY["numa"].start
    assert shown["numa"] == pytest.approx(round(start * ea.factor(-1, 0.15), 2), abs=0.02)
    assert eco.market.market_pin("numa") == 0


# ----------------------------- 告知・表示・メモ ----------------------------- #
def test_board_shows_the_upcoming_earnings_only_after_the_announce(eco):
    make_cog(eco)
    with eco.db.tx():
        now = time.time()
        eco.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size) VALUES ('teio', ?, ?, 1, 0.1)",
            (now + 3600, now + 86400),
        )
    from cogs.market import embeds as market_embeds

    assert market_embeds.earnings_lines(eco.earnings.earnings_upcoming(time.time())) == ""  # まだ予告前
    with eco.db.tx():
        eco.db.conn.execute("UPDATE earnings SET announce_at=?", (now - 60,))
    text = market_embeds.earnings_lines(eco.earnings.earnings_upcoming(time.time()))
    assert market.BY_KEY["teio"].name in text and "決算発表" in text


def test_memo_arrives_by_chance_once_per_earnings_and_is_sometimes_wrong(eco):
    a = eco.for_guild(10)
    assert a.earnings.earnings_memo(1, ts(2026, 11, 9, 10), random.Random(1)) is None  # 決算が登録されていない
    ev = eco.earnings.earnings_ensure(ts(2026, 11, 8, 12), TZ, random.Random(5))
    always = SimpleNamespace(random=lambda: 0.0)
    memo = a.earnings.earnings_memo(1, ts(2026, 11, 9, 10), always)
    assert memo and memo.symbol_name == market.BY_KEY[ev["symbol"]].name and memo.truth == ea.MEMO_TRUTH
    assert a.earnings.earnings_memo(1, ts(2026, 11, 9, 11), always) is None  # 同じ決算では、1人1回
    assert a.earnings.earnings_memo(2, ts(2026, 11, 9, 11), always)  # 別の人には届く
    never = SimpleNamespace(random=lambda: 0.99)
    assert eco.for_guild(10).earnings.earnings_memo(3, ts(2026, 11, 9, 11), never) is None  # 抽選に外れる
    assert a.earnings.earnings_memo(4, ts(2026, 11, 10, 14), always) is None  # 発表後（次の決算は未登録）は届かない


def test_daily_memo_only_within_the_lead_time_before_the_release(eco):
    """#70: 発表まで MEMO_LEAD_HOURS(48時間)より先のデイリーでは、当たりでもメモは届かない。"""
    a = eco.for_guild(10)
    always = SimpleNamespace(random=lambda: 0.0)
    now = ts(2026, 11, 9, 10)
    release = now + (ea.MEMO_LEAD_HOURS + 1) * 3600
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size) VALUES ('teio', ?, ?, 1, 0.1)",
            (now - 60, release),
        )
    assert ea.MEMO_LEAD_HOURS == 48
    assert a.earnings.earnings_memo(1, now, always) is None  # 49時間前: 届かない
    assert a.earnings.earnings_memo(1, release - ea.MEMO_LEAD_HOURS * 3600, always)  # ちょうど48時間前: 届く
    assert a.earnings.earnings_memo(1, release - 3600, always) is None  # 同じ決算では1人1回のまま


def test_post_announces_and_reports_results_to_each_allowed_guild(eco, monkeypatch):
    from cogs.market import cog as market_cog

    sent = []

    class Chan:
        async def send(self, **kw):
            sent.append(kw["embed"])

    guild = SimpleNamespace(id=7)
    cog = make_cog(eco)
    monkeypatch.setattr(cog.bot, "guilds", [guild])
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    monkeypatch.setattr(market_cog, "announce_channel", lambda g, e: Chan())
    now = time.time()
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size) VALUES ('teio', ?, ?, 1, 0.1)",
            (now - 60, now + 86400),
        )
    cog._earnings_results = [{"symbol": "numa", "direction": -1, "size": 0.4}]
    asyncio.run(cog._earnings_posts())
    titles = [e.title for e in sent]
    assert any("今週の決算発表" in t for t in titles) and any("悪決算" in t for t in titles)
    asyncio.run(cog._earnings_posts())
    assert len(sent) == 2  # 告知は1回だけ・結果は出し切った


# ----------------------------- 帝愛市（ショップ） ----------------------------- #
def _event(eco, now, direction=1):
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size) VALUES ('teio', ?, ?, ?, 0.1)",
            (now - 60, now + 86400, direction),
        )


def test_insider_memo_is_sold_at_the_teiai_market_with_a_stock_limit_and_one_per_person(eco):
    from domain import rumor as rumor_mod
    from domain import shop

    a = eco.for_guild(10)
    now = time.time()
    assert a.earnings.insider_stock(now) is None and not a.earnings.insider_buy(1, now)[0]  # 売る情報がない
    _event(eco, now)
    base = shop.BY_ID[shop.INSIDER_MEMO].price
    for i, uid in enumerate(range(1, ea.SHOP_STOCK + 1)):
        price = rumor_mod.earnings_memo_price(base, i, ea.SHOP_STEP_PCT, ea.SHOP_PRICE_CAP)  # #155: オークションで逓増
        a.wallet.credit(uid, price + 100, "テスト")
        before = a.wallet.balance(uid)
        ok, memo = a.earnings.insider_buy(uid, now, SimpleNamespace(random=lambda: 0.0))
        assert ok and memo.truth == ea.SHOP_TRUTH and a.wallet.balance(uid) == before - price
        assert a.earnings.insider_price(now) == rumor_mod.earnings_memo_price(
            base, i + 1, ea.SHOP_STEP_PCT, ea.SHOP_PRICE_CAP
        )
    assert a.earnings.insider_stock(now)["left"] == 0
    a.wallet.credit(99, base + 100, "テスト")
    paid_before = a.wallet.balance(99)
    ok, why = a.earnings.insider_buy(99, now)
    assert not ok and why.code == "insider_sold_out" and a.wallet.balance(99) == paid_before  # 払っていない
    a.wallet.credit(1, base, "テスト")
    ok, why = a.earnings.insider_buy(1, now)
    assert not ok and why.code == "insider_already_bought"


def test_insider_memo_cannot_be_bought_before_the_monday_announce(eco):
    """#155: 告知（月曜9:00）より前の先取り購入はできない。"""
    a = eco.for_guild(10)
    now = time.time()
    with eco.db.tx():  # announce_at は未来にしておく
        eco.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size) VALUES ('teio', ?, ?, 1, 0.1)",
            (now + 86400, now + 2 * 86400),
        )
    a.wallet.credit(1, 100_000, "テスト")
    before = a.wallet.balance(1)
    ok, why = a.earnings.insider_buy(1, now)
    assert not ok and why.code == "insider_not_announced" and a.wallet.balance(1) == before  # 払っていない


def test_insider_memo_is_right_about_sixtyfive_percent_when_bought_and_all_buyers_see_the_same_hint(eco):
    """#155: 確度は 60〜65% 帯。同じ決算のメモは全員同じ向き（共通シグナル）で、突き合わせても確度は上がらない。"""
    a = eco.for_guild(10)
    rng = random.Random(9)
    now = time.time()
    hits = 0
    for i in range(300):
        _event(eco, now)
        a.wallet.credit(1000 + i, 50_000, "テスト")
        ok, memo = a.earnings.insider_buy(1000 + i, now, rng)
        assert ok
        hits += memo.hint > 0
        with eco.db.tx():
            eco.db.conn.execute("DELETE FROM earnings")
            eco.db.conn.execute("DELETE FROM earnings_shop")
    assert 0.59 < hits / 300 < 0.71  # 本当の方向（好決算＝上）を言う確率は、約65%
    # 同じ決算を2人が買うと、メモの向きは一致する（独立抽選ではない）
    _event(eco, now)
    a.wallet.credit(2001, 50_000, "テスト")
    a.wallet.credit(2002, 50_000, "テスト")
    _, m1 = a.earnings.insider_buy(2001, now, rng)
    _, m2 = a.earnings.insider_buy(2002, now, rng)
    assert m1.hint == m2.hint


def test_insider_buy_refuses_debtors_and_the_broke_without_charging(eco):
    a = eco.for_guild(10)
    now = time.time()
    _event(eco, now)
    a.wallet.balance(7)
    a.wallet.debit_up_to(7, a.wallet.balance(7) - 50, "テスト")
    ok, why = a.earnings.insider_buy(7, now)
    assert not ok and why.code == "insufficient_balance_need" and a.wallet.balance(7) == 50


def test_shop_panel_has_a_market_tab_and_buying_shows_the_memo_privately(eco, monkeypatch):
    from cogs.shop import actions as shop_actions
    from cogs.shop import cog as shop_cog

    bot = make_test_bot(repos=eco)
    cog = make_shop_cog(bot)
    now = time.time()
    _event(eco, now)
    eco.for_guild(10).wallet.credit(1, 100_000, "テスト")

    async def yes(*a, **k):
        return True

    monkeypatch.setattr(shop_actions, "confirm_action", yes)
    sent = []

    class It:
        user = SimpleNamespace(id=1, display_name="テスト")
        guild = SimpleNamespace(id=10)
        guild_id = 10

        def __init__(self):
            async def send(*a, **kw):
                sent.append(kw)

            self.response = SimpleNamespace(send_message=send)
            self.followup = SimpleNamespace(send=send)

    names = [i.name for i in shop_cog.tab_items("market")]
    assert "market" in shop_cog.TABS and "裏情報メモ（決算）" in names and "噂メモ（平時）" in names  # #155: 2階層
    asyncio.run(shop_actions.buy_item(cog, as_interaction(It()), "insider_memo", 1))
    assert sent and sent[-1]["ephemeral"] is True and "極秘メモ" in sent[-1]["embed"].description
    assert "insider_memo" not in eco.for_guild(10).shop.inventory(1)  # 持ち物には増えない
    assert not bot.sessions.is_active(1)


# ----------------------------- オプションの値付けと、メモの価値 ----------------------------- #
def test_options_across_an_earnings_release_cost_much_more_so_a_blind_straddle_is_not_free_money():
    from domain import options as opt

    base = opt.total_variance("teio", 6 * 3600, 0.0, [])
    jump = {"symbol": "teio", "jump_at": 3600.0, "jump_var": ea.jump_variance()}
    with_jump = opt.total_variance("teio", 6 * 3600, 0.0, [jump])
    assert with_jump == pytest.approx(base + ea.jump_variance()) and with_jump > 20 * base
    late = {**jump, "jump_at": 7 * 3600.0}  # 満期のあとの発表は、入らない
    assert opt.total_variance("teio", 6 * 3600, 0.0, [late]) == pytest.approx(base)
    other = {**jump, "symbol": "numa"}
    assert opt.total_variance("teio", 6 * 3600, 0.0, [other]) == pytest.approx(base)  # 別の銘柄の決算は入らない
    rng = random.Random(1)
    total = 0.0
    n = 6000
    for _ in range(n):
        p = ea.plan(1.7e9, TZ, rng)
        st = min(130.0, max(70.0, 100 * ea.factor(p["direction"], p["size"])))
        pc = opt.fair_price("call", 100.0, 102.0, with_jump) * (1 + opt.SPREAD)
        pp = opt.fair_price("put", 100.0, 98.0, with_jump) * (1 + opt.SPREAD)
        pay = min(max(0.0, st - 102.0), pc * opt.PAYOUT_CAP_MULT) + min(max(0.0, 98.0 - st), pp * opt.PAYOUT_CAP_MULT)
        total += pay / (pc + pp) - 1
    assert total / n < 0.05  # 情報なしで、コールとプットを両方買っても、平均では増えない（スプレッドの分、むしろ減る）


def test_following_the_memo_profits_most_of_the_time_and_on_average():
    rng = random.Random(2)
    rets = []
    for truth in (ea.SHOP_TRUTH,) * 6000:
        p = ea.plan(1.7e9, TZ, rng)
        hint = ea.memo_direction(p["direction"], rng, truth)
        shown = min(1.3, max(0.7, ea.factor(p["direction"], p["size"])))  # 画面の価格は ±30% まで
        rets.append((shown - 1) * hint)
    win = sum(r > 0 for r in rets) / len(rets)
    # #155: 確度 60〜65% 帯。勝率は約65%・平均でもプラス（期待値検証）
    assert 0.60 < win < 0.70 and sum(rets) / len(rets) > 0.03


def test_memo_history_lists_own_purchases_newest_first(eco):
    from domain import shop

    a = eco.for_guild(10)
    now = time.time()
    _event(eco, now)
    assert a.earnings.memo_history(1) == []
    a.wallet.credit(1, shop.BY_ID[shop.INSIDER_MEMO].price + 100, "テスト")
    a.wallet.credit(2, shop.BY_ID[shop.INSIDER_MEMO].price + 100, "テスト")
    ok, memo = a.earnings.insider_buy(1, now, SimpleNamespace(random=lambda: 0.0))
    assert ok
    before = a.wallet.balance(1)
    hist = a.earnings.memo_history(1)
    assert len(hist) == 1 and hist[0].info == memo and hist[0].price > 0  # 買ったときと同じ文面を復元できる
    assert a.earnings.memo_history(1) == hist and a.wallet.balance(1) == before  # 何度見ても残高は変わらない
    assert a.earnings.memo_history(2) == []  # 他人のメモは見えない
