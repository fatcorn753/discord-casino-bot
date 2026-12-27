"""証券（4銘柄）: 価格の動き・売買の計算・チャート・コマンド。"""

import asyncio
import itertools
import math
import random
import time
from types import SimpleNamespace

import discord
import pytest

from cogs.market import feed, orders
from cogs.market.cog import MarketCog
from domain import market
from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories
from tests.fakes import as_interaction, fake_response, invoke
from tests.support import make_market_cog, make_test_bot, set_test_debt

pytestmark = pytest.mark.real_scope

G, U = 10, 1


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"), strict=True)


# ----------------------------- 価格の動き ----------------------------- #
def start_prices(**override):
    prices = {s.key: s.start for s in market.SYMBOLS}
    prices.update(override)
    return prices


def test_prices_stay_in_range_and_move():
    rng, prices, seen = random.Random(3), start_prices(), {k: set() for k in market.BY_KEY}
    for _ in range(20_000):
        prices, ev = market.next_prices(prices, rng)
        assert ev in (-1, 0, 1)
        for k, p in prices.items():
            assert market.MIN_PRICE <= p <= market.MAX_PRICE
            seen[k].add(p)
    assert all(len(v) > 100 for v in seen.values())


@pytest.mark.parametrize("key", [s.key for s in market.SYMBOLS])
def test_one_step_expectation_is_unbiased_for_every_symbol(key):
    """どの銘柄でも、1分後の価格の平均が変わらない（偏りがあると、持つだけ・安く買うだけで儲かってしまう）。"""
    rng, n, sym = random.Random(11), 300_000, market.BY_KEY[key]
    start = start_prices()
    total = sum(market.next_prices(start, rng)[0][key] for _ in range(n))
    assert abs(total / n / sym.start - 1) < 5 * (sym.sigma + 0.002) / n**0.5


@pytest.mark.parametrize("start", [25.0, 100.0, 1000.0, 5000.0])
def test_one_step_expectation_is_unbiased_at_every_price_level(start):
    rng, n = random.Random(11), 300_000
    base = start_prices(cs=start)
    mean = sum(market.next_prices(base, rng)[0]["cs"] for _ in range(n)) / n
    assert abs(mean / start - 1) < 5e-5 * (1 + 25 / start)  # 小さい価格は丸め（小数2桁）のぶん、許容を少し広げる


def test_event_part_is_exactly_symmetric():
    """急騰と急落は ×(1+x) / ×(1-x) を同じ確率で。期待値はちょうど1。"""
    lo, hi = market.EVENT_RANGE
    up = sum(1 + (lo + (hi - lo) * (i + 0.5) / 1000) for i in range(1000)) / 1000
    down = sum(1 - (lo + (hi - lo) * (i + 0.5) / 1000) for i in range(1000)) / 1000
    assert abs((up + down) / 2 - 1) < 1e-12


def test_low_prices_keep_moving():
    """低い価格で、丸めのせいで動きが止まらない。"""
    rng, same = random.Random(2), 0
    for _ in range(20_000):
        new, _ = market.next_prices(start_prices(cs=25.0), rng)
        same += new["cs"] == 25.0
    assert same / 20_000 < 0.2


def test_events_happen_sometimes():
    rng, p, events = random.Random(5), start_prices(), 0
    for _ in range(6_000):
        p, ev = market.next_prices(p, rng)
        events += bool(ev)
    assert 3 <= events <= 30


# ----------------------------- 売買の計算 ----------------------------- #
@pytest.mark.parametrize("amount,price", [(100, 1000), (5_000, 1000), (10, 20), (99_999, 777), (3_000, 50_000)])
def test_buy_quote_never_exceeds_the_amount_and_is_maximal(amount, price):
    units, total, fee = market.buy_quote(amount, price)
    assert total <= amount and fee >= 0
    if units:
        gross = -(-(units + 1) * price // market.UNIT)
        assert gross + -(-int(gross * market.FEE_RATE * 1000) // 1000) > amount  # もう1口は買えない


def test_buy_then_sell_immediately_never_gains():
    for amount in (100, 1_234, 50_000):
        units, total, _ = market.buy_quote(amount, 1000)
        proceeds, _ = market.sell_quote(units, 1000)
        assert proceeds <= total  # 手数料なしでも、端数の切り捨てで得はしない


def test_too_small_amount_buys_nothing():
    assert market.buy_quote(10, 50_000) == (0, 0, 0)


# ----------------------------- 売買と記録 ----------------------------- #
def ledger_sum(eco, guild, user):
    return eco.db.conn.execute(
        "SELECT COALESCE(SUM(delta), 0) FROM ledger WHERE guild_id=? AND user_id=?", (guild, user)
    ).fetchone()[0]


def test_buy_and_sell_move_balance_and_ledger_consistently(eco):
    a = eco.for_guild(G)
    a.wallet.balance(U)
    a.wallet.credit(U, 2_000, "テスト")  # 初期残高だけでは 3,000 買えないため足す
    start = INITIAL_BALANCE + 2_000
    r = a.crypto.crypto_buy(U, 3_000, 1000)
    assert r.ok and a.wallet.balance(U) == start - r.money and a.crypto.crypto_holding(U) == (r.units, r.money)
    s = a.crypto.crypto_sell(U, None, 1100)
    assert s.ok and a.crypto.crypto_holding(U) == (0, 0) and s.profit == s.money - r.money
    assert a.wallet.balance(U) == start - r.money + s.money
    assert ledger_sum(eco, G, U) == a.wallet.balance(U)  # 履歴の合計と残高が一致する


def test_partial_sell_keeps_cost_basis_proportional(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 2_000, "テスト")
    r = a.crypto.crypto_buy(U, 2_000, 1000)
    half = r.units // 2
    s = a.crypto.crypto_sell(U, half, 1000)
    units, cost = a.crypto.crypto_holding(U)
    assert s.ok and units == r.units - half and cost == r.money - r.money * half // r.units


def test_cannot_oversell_or_buy_beyond_balance(eco):
    a = eco.for_guild(G)
    assert not a.crypto.crypto_sell(U, 1, 1000).ok  # 持っていない
    assert not a.crypto.crypto_buy(U, INITIAL_BALANCE + 1, 1000).ok
    r = a.crypto.crypto_buy(U, 1_000, 1000)
    assert not a.crypto.crypto_sell(U, r.units + 1, 1000).ok
    assert a.crypto.crypto_holding(U)[0] == r.units and a.wallet.balance(U) == INITIAL_BALANCE - r.money


def test_holdings_are_per_server_but_price_is_shared(eco):
    a, b = eco.for_guild(G), eco.for_guild(20)
    a.crypto.crypto_buy(U, 1_000, 1000)
    assert b.crypto.crypto_holding(U) == (0, 0) and b.wallet.balance(U) == INITIAL_BALANCE
    eco.market.market_set(100.0, 1234, 0)
    assert a.market.market_latest()[1] == b.market.market_latest()[1] == 1234


def test_market_history_and_prune(eco):
    for i in range(5):
        eco.market.market_set(float(i), 1000 + i, 0)
    assert [p for _, p, _ in eco.market.market_history(2.0)] == [1002, 1003, 1004]
    eco.market.market_prune(3.0)
    assert [p for _, p, _ in eco.market.market_history(0.0)] == [1003, 1004]


# ----------------------------- チャート ----------------------------- #
def test_chart_shape_labels_and_flat_market():
    text = market.render_chart([1000, 1100, 1200, 1300, 1400], width=32, height=6)
    lines = text.split("\n")
    assert len(lines) == 7 and lines[0].lstrip().startswith("1,400") and "1,000" in lines[5]
    assert "1,000" in market.render_chart([1000] * 10, width=32, height=4)
    assert market.render_chart([]) == "（まだデータがありません）"


def test_chart_downsamples_to_width():
    text = market.render_chart(list(range(1, 500)), width=32, height=4)
    assert max(len(line) for line in text.split("\n")) <= 6 + 2 + 32


# ----------------------------- コマンド ----------------------------- #
_MESSAGE_IDS = itertools.count(1001)  # メッセージIDは、どの発言でも重ならない


class FakeChannel:
    """メッセージの削除を記録するだけのチャンネル。"""

    shared = {}

    def __init__(self, cid):
        self.id = cid
        self.deleted = FakeChannel.shared.setdefault(cid, [])
        self.fail = False

    def get_partial_message(self, mid):
        channel = self

        class P:
            async def delete(self):
                if channel.fail:
                    raise discord.NotFound(fake_response(404), "gone")
                channel.deleted.append(mid)

        return P()


class It:
    def __init__(self, uid=U, gid=G):
        self.user = SimpleNamespace(id=uid, display_name="テスト")
        self.guild = SimpleNamespace(id=gid)
        self.guild_id = gid
        self.sent = []
        self.channel = FakeChannel(5)
        self.response = SimpleNamespace(send_message=self._send, defer=self._defer)
        self.followup = SimpleNamespace(send=self._send)

    async def _send(self, *a, **kw):
        self.sent.append(kw)
        self._next_id = next(_MESSAGE_IDS)

    async def original_response(self):
        return SimpleNamespace(id=self._next_id, channel=self.channel)

    async def _defer(self, **kw):
        return None


@pytest.fixture
def cog(eco):
    bot = make_test_bot(repos=eco)
    c = make_market_cog(bot)
    c._market_svc.latest_price()
    return c


def test_buy_sell_holdings_commands(cog):
    it = It()
    run(orders.buy_spot(cog, as_interaction(it), "cs", 1_000))
    assert "買いました" in it.sent[-1]["embed"].title
    it = It()
    run(invoke(cog.holdings, cog, it))
    assert "保有" in it.sent[-1]["embed"].description
    it = It()
    run(orders.sell_spot(cog, as_interaction(it), "cs"))
    assert "売りました" in it.sent[-1]["embed"].title
    assert cog.bot.sessions.try_start(U) is None  # 取引のあと、プレイ中のままにならない


def test_trading_is_refused_during_a_game(cog):
    assert cog.bot.sessions.try_start(U) is None
    it = It()
    run(orders.buy_spot(cog, as_interaction(it), "cs", 1_000))
    assert "取引できません" in it.sent[-1]["embed"].title
    assert cog.bot.repos.for_guild(G).crypto.crypto_holding(U) == (0, 0)


def test_price_chart_and_step(cog):
    it = It()
    cog.step_prices()
    run(invoke(MarketCog.board, cog, it, None, None))
    assert "1枚" in it.sent[-1]["embed"].description and "TEIO重工" in it.sent[-1]["embed"].description
    it = It()
    run(invoke(MarketCog.board, cog, it, SimpleNamespace(value="cs"), None))
    assert (
        "現在" in it.sent[-1]["embed"].description and "24時間" in it.sent[-1]["embed"].title
    )  # チャートは画像で添える


# ----------------------------- 保有者の表示 ----------------------------- #
def test_avg_price_and_percent():
    units, total, _ = market.buy_quote(2_000, 1000)
    assert abs(market.avg_price(units, total) - 1000) <= 1
    assert market.pnl_percent(1100, units, total) == pytest.approx(10.0, abs=0.2)
    assert market.pnl_percent(900, units, total) == pytest.approx(-10.0, abs=0.2)
    assert market.avg_price(0, 0) == 0 and market.pnl_percent(1000, 0, 0) == 0.0


def test_holders_are_per_server_sorted_and_limited(eco):
    a, b = eco.for_guild(G), eco.for_guild(20)
    a.wallet.credit(2, 2_000, "テスト")  # 初期残高だけでは 2,000 買えないため足す
    a.crypto.crypto_buy(1, 500, 1000)
    a.crypto.crypto_buy(2, 2_000, 1000)
    a.crypto.crypto_buy(3, 1_000, 1000)
    b.crypto.crypto_buy(9, 1_000, 1000)
    assert [u for u, _, _ in a.crypto.crypto_holders()] == [2, 3, 1] and [
        u for u, _, _ in a.crypto.crypto_holders(2)
    ] == [2, 3]
    assert [u for u, _, _ in b.crypto.crypto_holders()] == [9]


def test_chart_lists_holders_with_cost_price_and_percent(cog):
    cog.bot.repos.for_guild(G).crypto.crypto_buy(U, 1_000, cog._market_svc.latest_price())
    cog.bot.repos.market.market_set(time_now() + 1, int(cog._market_svc.latest_price() * 1.1), 0)
    e = cog.chart_embed("24h", guild_id=G)
    field = next(f for f in e.fields if "保有者" in f.name)
    assert "保有者" in field.name and f"<@{U}>" in field.value and "+" in field.value and "取得" in field.value
    assert not any(
        "保有者" in f.name for f in cog.chart_embed("24h", guild_id=20).fields
    )  # 別サーバーの保有者は載らない
    assert not any("保有者" in f.name for f in cog.chart_embed("24h").fields)


def time_now():
    import time

    return time.time()


def test_sell_shows_position_change_and_remaining(cog):
    cog.bot.repos.for_guild(G).wallet.credit(U, 2_000, "テスト")
    run(orders.buy_spot(cog, as_interaction(It()), "cs", 2_000))
    have, _ = cog.bot.repos.for_guild(G).crypto.crypto_holding(U)
    cog.bot.repos.market.market_set(time_now() + 1, int(cog._market_svc.latest_price() * 1.2), 0)
    it = It()
    run(orders.sell_spot(cog, as_interaction(it), "cs", 50))  # 半分売る
    text = it.sent[-1]["embed"].description
    assert "+" in text and "%" in text and "取得" in text and "残りの持ち分" in text and "評価損益" in text
    it = It()
    run(orders.sell_spot(cog, as_interaction(it), "cs"))
    assert "全部売りました" in it.sent[-1]["embed"].description


# ----------------------------- 順序・端数 ----------------------------- #
def test_latest_price_is_the_last_recorded_even_if_the_clock_went_back(eco):
    eco.market.market_set(5_000.0, 500, 0)
    eco.market.market_set(100.0, 900, 0)  # 時計が戻って、あとの行のほうが ts が小さい
    assert eco.market.market_latest()[1] == 900


def test_selling_one_unit_at_a_time_keeps_cost_basis_sane(eco):
    a = eco.for_guild(G)
    r = a.crypto.crypto_buy(U, 1_000, 1001.0)
    for _ in range(r.units - 1):
        a.crypto.crypto_sell(U, 1, 1001.0)
    units, cost = a.crypto.crypto_holding(U)
    assert units == 1 and cost <= 2  # 取得額が不自然に residual 残らない
    assert abs(market.pnl_percent(1001.0, 1, cost)) < 100 or cost == 1


def test_dust_can_be_sold_out(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 1, "テスト")
    with eco.db.tx():
        eco.db.conn.execute("INSERT INTO crypto (guild_id, user_id, units, cost) VALUES (?, ?, 9, 10)", (G, U))
    assert not a.crypto.crypto_sell(U, 5, 100.0).ok  # 一部だけでは、受け取りが1ペリカ未満で断られる
    assert a.crypto.crypto_sell(U, None, 100.0).ok and a.crypto.crypto_holding(U) == (
        0,
        0,
    )  # 全部なら、端数を片付けられる


def test_fractional_prices_round_trip_never_gains(eco):
    rng = random.Random(8)
    for _ in range(2_000):
        price = round(rng.uniform(20, 3_000), 2)
        amount = rng.randint(10, 100_000)
        units, total, _ = market.buy_quote(amount, price)
        if units:
            assert total <= amount and market.sell_quote(units, price)[0] <= total


def test_price_format_switches_to_decimals_below_100():
    assert market.fmt(1234.5) == "1,234" or market.fmt(1234.5) == "1,235"
    assert market.fmt(45.678) == "45.68" and market.pel(45.678) == "45.68ペリカ"


# ----------------------------- チャートは1チャンネルに1つ ----------------------------- #
def test_new_chart_replaces_the_previous_one_in_the_same_channel_only(cog):
    FakeChannel.shared.clear()
    a1, a2, b1 = It(), It(), It()
    b1.channel = FakeChannel(6)
    run(invoke(MarketCog.board, cog, a1, SimpleNamespace(value="cs"), None))
    assert FakeChannel.shared[5] == []  # 最初のチャートは、何も消さない
    run(invoke(MarketCog.board, cog, b1, SimpleNamespace(value="cs"), None))  # 別のチャンネルのチャートは、触らない
    assert FakeChannel.shared[5] == [] and FakeChannel.shared[6] == []
    run(invoke(MarketCog.board, cog, a2, SimpleNamespace(value="cs"), None))  # 同じチャンネルで、もう一度
    assert FakeChannel.shared[5] == [a1._next_id]  # 前のチャートだけが消える（別チャンネルのは残る）


def test_chart_command_still_works_when_the_old_chart_is_already_gone(cog):
    FakeChannel.shared.clear()
    it1, it2 = It(), It()
    run(invoke(MarketCog.board, cog, it1, SimpleNamespace(value="cs"), None))
    it2.channel.fail = True  # 前のチャートはすでに消えている
    run(invoke(MarketCog.board, cog, it2, SimpleNamespace(value="cs"), None))
    assert "現在" in it2.sent[-1]["embed"].description  # 失敗しても、チャート自体は出る


# ----------------------------- チャートの自動更新（出して RANDOM から60分だけ） ----------------------------- #
class EditChan:
    def __init__(self, cid=5):
        self.id, self.edits, self.deleted = cid, [], []
        self.error: discord.HTTPException | None = None

    def get_partial_message(self, mid):
        chan = self

        class P:
            async def edit(self, **kw):
                if chan.error:
                    raise chan.error
                chan.edits.append((mid, kw["embed"]))

            async def delete(self):
                chan.deleted.append(mid)

        return P()


def live_env(cog, channel, guilds=(G,)):
    cog.bot.get_channel = lambda cid: channel if cid == channel.id else None
    cog.bot.get_guild = lambda gid: SimpleNamespace(id=gid) if gid in guilds else None


def test_chart_command_registers_a_live_chart_that_updates_then_ends(cog):
    from cogs.market import cog as market_cog

    ch = EditChan(5)
    live_env(cog, ch)
    it = It()
    run(invoke(MarketCog.board, cog, it, SimpleNamespace(value="cs"), None))
    first = it.sent[-1]["embed"]
    assert "自動で更新（あと" in first.footer.text
    post = cog.bot.repos.market.live_chart_posts()[0]
    assert post["channel_id"] == 5 and post["guild_id"] == G and post["period"] == "24h"
    now = post["ts"] + 120
    run(feed.refresh_post(cog.bot, cog._market_svc, cog, post, now, {}))  # 2分後: 更新される（まだ続く）
    assert (
        len(ch.edits) == 1
        and "自動で更新（あと" in ch.edits[0][1].footer.text
        and cog.bot.repos.market.live_chart_posts()
    )
    end = post["ts"] + market_cog.LIVE_MINUTES * 60
    run(feed.refresh_post(cog.bot, cog._market_svc, cog, post, end, {}))  # 60分後: 最後に1回書き換えて、終わる
    assert "更新は終了しました" in ch.edits[-1][1].footer.text and cog.bot.repos.market.live_chart_posts() == []
    assert len(ch.edits) == 2  # 終わったあとは、もう更新しない


def test_tick_updates_only_live_posts_and_shares_one_embed_per_view(cog, monkeypatch):
    chans = {5: EditChan(5), 6: EditChan(6), 7: EditChan(7)}
    cog.bot.get_channel = lambda cid: chans.get(cid)
    cog.bot.get_guild = lambda gid: SimpleNamespace(id=gid)
    now = time.time()
    for cid in (5, 6):
        cog.bot.repos.market.swap_chart_post(
            cid, 100 + cid, G, "24h", now - 60
        )  # 更新中の2つ（同じサーバー・同じ期間）
    cog.bot.repos.market.swap_chart_post(7, 107, G, "24h", now - 60)
    cog.bot.repos.market.end_chart_post(7)  # 終わったもの
    built = []
    orig = cog.chart_payload
    monkeypatch.setattr(cog, "chart_payload", lambda *a, **kw: built.append(1) or orig(*a, **kw))
    cache = {}
    for post in cog.bot.repos.market.live_chart_posts():
        run(feed.refresh_post(cog.bot, cog._market_svc, cog, post, now, cache))
    assert len(chans[5].edits) == 1 and len(chans[6].edits) == 1 and chans[7].edits == []
    assert len(built) == 1  # 同じ表示は、1回だけ作って使い回す


def test_deleted_chart_stops_being_updated_and_errors_do_not_stop_others(cog):
    ch = EditChan(5)
    live_env(cog, ch)
    cog.bot.repos.market.swap_chart_post(5, 105, G, "24h", time.time())
    post = cog.bot.repos.market.live_chart_posts()[0]
    ch.error = discord.NotFound(fake_response(404), "gone")  # 誰かがチャートを消した
    run(feed.refresh_post(cog.bot, cog._market_svc, cog, post, time.time(), {}))
    assert cog.bot.repos.market.live_chart_posts() == []
    cog.bot.repos.market.swap_chart_post(5, 106, G, "24h", time.time())
    ch.error = discord.Forbidden(fake_response(403), "no")  # 権限が無い: 例外にせず、次の周期で再試行
    run(feed.refresh_post(cog.bot, cog._market_svc, cog, cog.bot.repos.market.live_chart_posts()[0], time.time(), {}))
    assert cog.bot.repos.market.live_chart_posts()


def test_legacy_or_unknown_rows_end_without_crashing(cog):
    ch = EditChan(5)
    live_env(cog, ch)
    cog.bot.repos.market.swap_chart_post(5, 105, 0, "24h", 0)  # 古い版で作られた行（サーバーが分からない）
    run(feed.refresh_post(cog.bot, cog._market_svc, cog, cog.bot.repos.market.live_chart_posts()[0], time.time(), {}))
    assert ch.edits == [] and cog.bot.repos.market.live_chart_posts() == []


def test_new_chart_in_the_same_channel_replaces_the_live_one(cog):
    FakeChannel.shared.clear()
    live_env(cog, EditChan(5))
    a, b = It(), It()
    run(invoke(MarketCog.board, cog, a, SimpleNamespace(value="cs"), None))
    run(invoke(MarketCog.board, cog, b, SimpleNamespace(value="cs"), None))
    live = cog.bot.repos.market.live_chart_posts()
    assert len(live) == 1 and live[0]["message_id"] == b._next_id  # 更新の対象は、新しいチャートだけ
    assert FakeChannel.shared[5] == [a._next_id]  # 前のチャートは消える


def test_old_chart_board_is_removed_once(cog):
    ch = EditChan(5)
    live_env(cog, ch)
    with cog.bot.repos.db.tx():
        cog.bot.repos.db.conn.execute(
            "INSERT INTO chart_boards (guild_id, channel_id, message_id) VALUES (?, 5, 777)", (G,)
        )
    run(feed.retire_old_boards(cog.bot, cog._market_svc))
    assert (
        ch.deleted == [777] and cog.bot.repos.market.list_chart_boards() == []
    )  # 掲示のメッセージを消し、設定も捨てる
    run(feed.retire_old_boards(cog.bot, cog._market_svc))
    assert ch.deleted == [777]  # 2回目は何もしない


# ----------------------------- 空売り ----------------------------- #
_PRICE_TICKS = itertools.count(1)  # 価格を置くたびに、1秒ずつ後ろにずらす


def set_price(eco, price):
    eco.market.market_set(time.time() + next(_PRICE_TICKS), price, 0)


def test_short_profits_when_price_falls_and_returns_margin(eco):
    a = eco.for_guild(G)
    set_price(eco, 100.0)
    res = a.margin.short_open(U, 10_000, 100.0, 2)  # 10枚 = 1,000ペリカ分、2倍 → 担保500
    assert res.ok and res.money == 500 and a.wallet.balance(U) == INITIAL_BALANCE - 500
    close = a.margin.short_close(U, None, 80.0)  # 20%下がった: 利益 200
    assert close.ok and close.profit == 200 and close.money == 700
    assert a.wallet.balance(U) == INITIAL_BALANCE + 200 and a.margin.short_position(U) == (0, 0.0, 0)


def test_short_partial_close_is_proportional_and_loss_beyond_margin_is_collected(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 2_000, "テスト")  # 損失の取り立てまで確かめるため、旧初期残高（3,000）相当に揃える
    assert a.margin.short_open(U, 10_000, 100.0, 1).ok  # 担保1000
    half = a.margin.short_close(U, 5_000, 120.0)  # 半分を、20%上がったところで決済: 損失100
    assert half.profit == -100 and a.margin.short_position(U)[0] == 5_000 and a.margin.short_position(U)[2] == 500
    last = a.margin.short_close(
        U, None, 500.0
    )  # 急騰: 担保500に対して損失2,000。戻りは0で、超えた1,500は手元の現金から取り立てる
    assert last.money == 0 and last.profit == -2000
    assert a.wallet.balance(U) == INITIAL_BALANCE + 2_000 - 1000 + 400 - 1500 and a.debt.debt(U) == 0


def test_short_validation(eco):
    a = eco.for_guild(G)
    assert not a.margin.short_open(U, 10_000, 100.0, 4).ok  # 選べない倍率
    assert not a.margin.short_open(U, 1, 100.0, 1).ok  # 担保が少なすぎる
    assert not a.margin.short_open(U, 100_000, 100.0, 1).ok  # 担保が残高より多い（10,000ペリカ必要）
    assert not a.margin.short_close(U, None, 100.0).ok  # 建てていない
    a.wallet.balance(U)
    with a.db.tx():
        set_test_debt(a, U, 100, guild_id=G)
    assert a.margin.short_open(U, 10_000, 100.0, 1).reason.code == "margin_debt_blocks"  # 借金中は建てられない


def test_losscut_closes_accounts_whose_maintenance_ratio_falls_below_100_percent(eco, monkeypatch):
    monkeypatch.setattr(
        market, "RISK_K", 20.0 * 0.004 / market.CS.sigma
    )  # CS の σ が 0.004 だった頃と、同じ大きさの必要証拠金
    a = eco.for_guild(G)
    a.margin.short_open(U, 10_000, 100.0, 5)  # 担保200・必要証拠金 80。+12% を超えて有効証拠金が 80 を割るとロスカット
    a.margin.short_open(2, 10_000, 100.0, 1)  # 担保1000。ずっと余裕がある
    assert eco.margin.margin_losscut({"cs": 111.0}) == []  # 損失110 → 有効90 ÷ 必要89 ≒ 101%
    done = eco.margin.margin_losscut({"cs": 113.0})
    assert (
        done == [(G, U, "cs", "short", 130)]
        and a.margin.short_position(U)[0] == 0
        and a.margin.short_position(2)[0] == 10_000
    )
    assert a.wallet.balance(U) == INITIAL_BALANCE - 200 + 70  # 担保の残り70が戻る


def test_short_counts_in_ranking_and_payout_repays_debt(eco):
    a = eco.for_guild(G)
    set_price(eco, 100.0)
    a.margin.short_open(U, 10_000, 100.0, 2)
    assert {u: v for _, u, v in a.wallet.top(5)}[U] == INITIAL_BALANCE  # 担保 + 含み損益（0）で、総資産は変わらない
    set_price(eco, 90.0)
    assert {u: v for _, u, v in a.wallet.top(5)}[U] == INITIAL_BALANCE + 100
    with a.db.tx():
        set_test_debt(a, U, 300, guild_id=G)  # 建てたあとに借金ができても
    a.margin.short_close(U, None, 90.0)  # 決済で戻るのは、もともと自分のお金なので、天引きされない
    assert a.debt.debt(U) == 300
    assert a.debt.repay_debt(U)[0] and a.debt.debt(U) == 0


def test_short_commands(cog):
    it = It()
    price = cog._market_svc.latest_price()
    run(orders.margin_order(cog, as_interaction(it), "short", "cs", 1_000, 2))
    assert "空売りしました" in it.sent[-1]["embed"].title
    assert cog.bot.repos.for_guild(G).margin.short_position(U)[0] == int(1_000 * 2 * 1_000 // price)
    it = It()
    run(invoke(MarketCog.holdings, cog, it))
    assert "空売り" in it.sent[-1]["embed"].description and "担保余裕度" in it.sent[-1]["embed"].description
    it = It()
    run(orders.margin_close(cog, as_interaction(it), "short", "cs"))
    assert (
        "買い戻しました" in it.sent[-1]["embed"].title and cog.bot.repos.for_guild(G).margin.short_position(U)[0] == 0
    )
    it = It()
    run(orders.margin_close(cog, as_interaction(it), "short", "cs"))
    assert "買い戻せません" in it.sent[-1]["embed"].title  # 建てていない


def test_chart_lists_short_sellers_with_profit_when_price_falls(cog):
    price = cog._market_svc.latest_price()
    cog.bot.repos.for_guild(G).margin.short_open(U, 2_000, price, 2)
    cog.bot.repos.market.market_set(time_now() + 1, round(price * 0.9, 2), 0)  # 10%下がった: 空売りは利益
    e = cog.chart_embed("24h", guild_id=G)
    field = next(f for f in e.fields if "空売り" in f.name)
    assert f"<@{U}>" in field.value and "2.000枚" in field.value and "+10.0%" in field.value and "建値" in field.value
    assert not any("空売り" in f.name for f in cog.chart_embed("24h", guild_id=20).fields)  # 別サーバーは載らない


def test_margin_order_takes_the_collateral_and_builds_collateral_times_leverage(cog):
    """金額は預ける証拠金。建玉総額は 証拠金 × レバレッジ で、引かれる担保は証拠金を超えない(#78)。"""
    price = cog._market_svc.latest_price()
    before = cog._economy_svc.balance_of(G, U)
    it = It()
    run(orders.margin_order(cog, as_interaction(it), "short", "cs", 1_000, 2))
    units = cog.bot.repos.for_guild(G).margin.short_position(U)[0]
    assert "空売りしました" in it.sent[-1]["embed"].title and units == int(1_000 * 2 * 1_000 // price)
    assert 0 < before - cog._economy_svc.balance_of(G, U) <= 1_000


def test_margin_quote_never_takes_more_than_the_collateral():
    rng = random.Random(78)
    for _ in range(20_000):
        collateral = rng.randint(10, 100_000)
        leverage = rng.choice(market.SHORT_LEVERAGES)
        price = round(rng.uniform(market.MIN_PRICE, market.MAX_PRICE), 2)
        spread = rng.choice((0.0, 0.005, 0.01, 0.02, 0.05))
        units, notional, margin, fee = orders.margin_quote(collateral, leverage, price, spread)
        assert margin <= collateral and notional <= collateral * leverage
        assert fee <= margin  # スプレッドは預かり額から差し引かれるので、預かり額を超えない
        if spread == 0.0:
            assert fee == 0
        # 1口増やすと予算（collateral）を超えること（最大口数であること）
        next_notional = (units + 1) * price / market.UNIT
        next_margin = math.ceil(round(next_notional / leverage, 6))
        assert next_margin > collateral


def _refusal(cog, collateral, leverage, price):
    cog.bot.repos.market.market_set(time_now() + 1, price, 0)
    it = It()
    run(orders.margin_order(cog, as_interaction(it), "short", "cs", collateral, leverage))
    assert cog.bot.repos.for_guild(G).margin.short_position(U)[0] == 0
    return it.sent[-1]


def test_margin_order_refuses_in_collateral_words_at_the_edges(cog):
    sent = _refusal(cog, 10, 1, 1111.13)  # 切り捨てで8口・担保9 < 10
    assert sent["ephemeral"] and "証拠金を増やしてください" in sent["embed"].description
    sent = _refusal(cog, 10, 1, 20_000.0)  # 10 × 1 では 0.001枚にもならない
    assert "0.001枚も建てられません" in sent["embed"].description and "レバレッジを上げて" in sent["embed"].description


def test_margin_order_confirms_by_the_total_and_shows_collateral_times_leverage(cog, monkeypatch):
    asked = []

    async def agree(interaction, needed, title, text, label):
        asked.append((needed, text))
        return interaction.response.send_message

    monkeypatch.setattr(orders, "default_confirmed_reply", agree)
    cog.bot.repos.for_guild(G).wallet.credit(U, 20_000, "テスト")
    run(orders.margin_order(cog, as_interaction(It()), "long", "cs", 1_000, 5))  # 総額5,000: 確認あり
    run(orders.margin_order(cog, as_interaction(It()), "long", "cs", 1_000, 1))  # 総額1,000: 確認なし
    assert [n for n, _ in asked] == [True, False]
    assert "証拠金 1,000ペリカ × レバレッジ **5倍**" in asked[0][1] and "建玉総額" in asked[0][1]


def test_margin_order_full_balance_succeeds_under_dynamic_spread(cog, monkeypatch):
    """#278: 動的スプレッド発生中に残高満額（100%）で信用取引を建てても、スプレッド込みで予算内に収まり約定する。"""
    monkeypatch.setattr(cog.bot.repos.market_events, "pin_map", lambda now: {"cs": 0.5})
    assert cog._market_svc.trade_spread_rate("cs") > 0

    asked = []

    async def agree(interaction, needed, title, text, label):
        asked.append((needed, text))
        return interaction.followup.send if needed else interaction.response.send_message

    monkeypatch.setattr(orders, "default_confirmed_reply", agree)

    for side, expected_title in (("long", "信用買いしました"), ("short", "空売りしました")):
        uid = 901 if side == "long" else 902
        bal = cog._economy_svc.balance_of(G, uid)
        it = It(uid=uid)
        run(orders.margin_order(cog, as_interaction(it), side, "cs", bal, 2))
        assert expected_title in it.sent[-1]["embed"].title, it.sent[-1]["embed"].description
        units, _entry, margin = cog.bot.repos.for_guild(G).margin.margin_position(uid, "cs", side)
        assert units > 0 and 0 < margin < bal
        assert cog._economy_svc.balance_of(G, uid) >= 0

    assert any("売買スプレッド" in text for _, text in asked)


# ----------------------------- 値動きの大きさと値幅制限 ----------------------------- #
def test_daily_volatility_is_realistic_and_a_halving_in_a_day_does_not_happen():
    rng = random.Random(5)
    days = {k: [] for k in ("cs", "teio", "numa", "gold")}
    for _ in range(150):  # 1日（1,440分）を、150回
        prices = {s.key: s.start for s in market.SYMBOLS}
        start = dict(prices)
        for _ in range(1440):
            prices, _ = market.next_prices(prices, rng)
        for k in days:
            days[k].append(math.log(prices[k] / start[k]))
    for k, want in (("gold", 0.015), ("teio", 0.027), ("cs", 0.046), ("numa", 0.083)):
        sd = (sum(x * x for x in days[k]) / len(days[k])) ** 0.5
        assert want * 0.6 < sd < want * 1.7, (k, sd)  # 有事ぶんの上振れを見込んだ幅
    assert min(min(v) for v in days.values()) > math.log(0.5)  # 1日で半値になった試行はない


def test_limit_to_day_clamps_each_symbol_to_plus_minus_the_limit_of_the_reference():
    ref = {"cs": 1000.0, "numa": 400.0}
    out = market.limit_to_day({"cs": 600.0, "numa": 600.0, "gold": 5.0}, ref, 0.30)
    assert out["cs"] == pytest.approx(700.0) and out["numa"] == pytest.approx(520.0)  # 下は −30%、上は +30%
    assert out["gold"] == 5.0  # 基準のない銘柄は、そのまま
    inside = market.limit_to_day({"cs": 1100.0}, ref, 0.30)
    assert inside["cs"] == 1100.0


def test_step_prices_never_drops_below_the_limit_from_24_hours_ago(eco):
    cog = make_market_cog(make_test_bot(repos=eco))
    now = time.time()
    for sym in market.SYMBOLS:
        eco.market.market_set(now - 86_000, sym.start, 0, sym.key)  # 約24時間前
        eco.market.market_set(now - 5, sym.start * 0.71, 0, sym.key)  # すでに −29% まで下がっている
    cog.step_prices()
    for sym in market.SYMBOLS:
        assert eco.market.market_latest(sym.key)[1] >= sym.start * 0.70 - 0.01


# ----------------------------- 期待成長率（r_t + 超過リターン。#310） ----------------------------- #
def test_drift_is_small_positive_and_below_the_normal_bond_yield():
    bond_per_day = 0.04 / 3  # 通常債: 72時間で +4%
    for sym in market.SYMBOLS:
        assert 0 < sym.drift < market.drift_per_day(sym) < bond_per_day
    expected = (market.BASE_RISK_FREE_PER_DAY + market.CS.drift) / 1440
    assert market.drift_per_minute(market.CS, market.CS.start) == pytest.approx(expected)
    assert market.drift_per_minute(market.CS, market.CS.start / 2) == pytest.approx(expected)


def test_drift_stays_constant_regardless_of_price_level():
    cs = market.CS
    expected = market.drift_per_day(cs) / 1440.0
    for mult in (0.5, 1.0, 2.0, 8.0, 24.0):
        assert market.drift_per_minute(cs, cs.start * mult) == pytest.approx(expected)
    # 無リスク金利 r_t が上がれば総ドリフトも同じ幅だけ上がる（#310）
    high_rf = 0.015
    assert market.drift_per_day(cs, high_rf) == pytest.approx(high_rf + cs.drift)
    assert market.drift_per_minute(cs, cs.start, high_rf) == pytest.approx((high_rf + cs.drift) / 1440.0)


def test_a_step_without_any_shock_moves_the_price_by_exactly_the_drift(monkeypatch):
    class Calm(random.Random):
        def gauss(self, mu=0.0, sigma=1.0):
            return 0.0

        def random(self):
            return 1.0  # 有事なし

    prices = {s.key: s.start for s in market.SYMBOLS}
    rf = 0.010
    with_drift, _ = market.next_prices(prices, Calm(), risk_free_per_day=rf)
    monkeypatch.setattr(market, "drift_per_minute", lambda sym, price, risk_free_per_day=0.0: 0.0)
    without, _ = market.next_prices(prices, Calm(), risk_free_per_day=rf)
    for sym in market.SYMBOLS:
        assert with_drift[sym.key] / without[sym.key] == pytest.approx(math.exp((rf + sym.drift) / 1440), rel=1e-4)


# ----------------------------- 利益への税（キャピタルゲイン税） ----------------------------- #
def test_capital_gains_tax_is_progressive_and_zero_for_small_profits():
    tax = market.capital_gains_tax
    assert tax(0) == tax(-500) == tax(10_000) == 0  # 損失と、1万までは非課税
    assert tax(20_000) == 300  # 1万超の 10,000 に 3%
    assert tax(100_000) == int(90_000 * 0.03)  # 2,700
    assert tax(200_000) == 2_700 + int(100_000 * 0.07)  # 7,000のぶん
    assert tax(1_000_000) == 2_700 + int(900_000 * 0.07)
    assert tax(3_000_000) == 2_700 + 63_000 + int(2_000_000 * 0.12)  # 最高税率12%
    assert tax(50_000) < tax(60_000) < tax(500_000)  # 利益が増えれば、税も増える


def test_a_big_spot_gain_is_taxed_and_the_tax_goes_to_the_bank(eco):
    from domain import weekly

    a = eco.for_guild(G)
    a.wallet.credit(U, 500_000, "テスト")
    a.wallet.credit(2, 20_000, "テスト")
    a.bank.bank_deposit(2, 20_000, 1.0)  # 預金者
    r = a.crypto.crypto_buy(U, 200_000, 1000)
    before_deposit = a.bank.deposit_of(2)
    cash0 = a.bank.bank_status(time.time())["cash"]  # 税の入金は、いまの時刻で地下融資の回収を数える
    s = a.crypto.crypto_sell(U, None, 1300)  # 約 +30%
    assert s.ok and s.profit > 50_000 and s.tax == 0  # 都度源泉徴収はなく、週次確定でまとめて徴収
    assert a.wallet.balance(U) == INITIAL_BALANCE + 500_000 - r.money + s.money

    week = weekly.week_id(eco.db.clock.today())
    expected_tax = market.capital_gains_tax(s.profit)
    settled = a.bank.settle_weekly_gains_tax(week, time.time())
    assert settled == {"total_tax": expected_tax, "taxpayers": 1}
    assert a.bank.settle_weekly_gains_tax(week, time.time()) is None  # べき等（二重徴収しない）
    assert a.wallet.balance(U) == INITIAL_BALANCE + 500_000 - r.money + s.money - expected_tax
    assert a.bank.deposit_of(2) == before_deposit  # 税は信託に配らない（#33）
    st = a.bank.bank_status(time.time())
    assert st["cash"] == pytest.approx(cash0 + expected_tax - st["thermostat"]["burned"], abs=1.0)
    assert st["cash"] > cash0  # 税はサーモスタット経由で帝愛銀行の手元へ
    assert any(
        "キャピタルゲイン税" in x["reason"]
        for x in eco.db.conn.execute("SELECT reason FROM ledger WHERE user_id=?", (U,))
    )


def test_small_gains_and_losses_are_not_taxed_on_spot_and_margin(eco):
    a = eco.for_guild(G)
    a.wallet.credit(U, 100_000, "テスト")
    a.crypto.crypto_buy(U, 10_000, 1000)
    win = a.crypto.crypto_sell(U, None, 1100)  # 利益 約1,000
    assert win.ok and 0 < win.profit <= 10_000 and win.tax == 0  # 1万ペリカまでの利益は、非課税
    a.crypto.crypto_buy(U, 10_000, 1000)
    lose = a.crypto.crypto_sell(U, None, 900)
    assert lose.profit < 0 and lose.tax == 0


def test_a_big_margin_gain_is_taxed_when_closed_by_the_player(eco):
    from domain import weekly

    a = eco.for_guild(G)
    a.wallet.credit(U, 600_000, "テスト")
    assert a.margin.long_open(U, 400_000, 1000, 5, "cs").ok  # 40万ペリカぶんの信用買い（担保8万）
    margin = a.margin.margin_position(U, "cs", "long")[2]
    before = a.wallet.balance(U)
    res = a.margin.long_close(U, None, 1300, "cs")  # 価格 +30%: 利益 約12万
    assert res.ok and res.profit > 100_000 and res.tax == 0
    week = weekly.week_id(eco.db.clock.today())
    expected_tax = market.capital_gains_tax(res.profit)
    assert a.bank.settle_weekly_gains_tax(week, time.time()) == {"total_tax": expected_tax, "taxpayers": 1}
    assert a.wallet.balance(U) == before + margin + res.profit - expected_tax  # 担保 + 利益 - 週次税


def test_forced_sales_do_not_pay_the_gains_tax(eco):
    from domain import weekly

    a = eco.for_guild(G)
    a.wallet.credit(U, 500_000, "テスト")
    a.crypto.crypto_buy(U, 200_000, 1000)
    with a.db.tx():  # 強制執行などが使う売却（taxable を付けない）
        forced = a.crypto.crypto_sell_locked_for(a.crypto.guild_id, U, None, 1300, "cs")
    assert forced.ok and forced.profit > 50_000 and forced.tax == 0
    week = weekly.week_id(eco.db.clock.today())
    assert a.bank.settle_weekly_gains_tax(week, time.time()) == {"total_tax": 0, "taxpayers": 0}


def test_gains_tax_targets_cover_options_bonds_and_kyosai_and_respect_config(eco, monkeypatch):
    """#279 / #280: オプション・債券の損益が週次期間課税へ合算され、catalogs の ON/OFF に従う。"""
    import random

    from domain import options as opt
    from domain import weekly

    a = eco.for_guild(G)
    now = time_now()
    a.wallet.credit(U, 2_000_000, "テスト")
    a.wallet.credit(2, 2_000_000, "テスト")
    a.bank.bank_deposit(2, 1_500_000, now)

    class _NoDefault(random.Random):
        def random(self) -> float:
            return 0.99

    ok_bond, reason_bond = a.bonds.bond_buy(U, "junk", 100_000, now)
    assert ok_bond, reason_bond
    row = a.bonds.bond_list(U)["active"][0]
    settled = a.bonds.bond_settle(row["due"] + 1, _NoDefault())
    assert len(settled) == 1
    interest = settled[0]["paid"] - row["principal"]
    assert interest > 10_000

    eco.market.market_set(now, 1000.0, 0, "cs")
    ok_opt, bought = a.options.option_buy(U, opt.CALL, "cs", 2_000, now)
    assert ok_opt and isinstance(bought, dict), bought
    eco.market.market_set(bought["expiry"] - 10, bought["strike"] * 2, 0, "cs")
    done = a.options.option_settle(bought["expiry"] + 1)
    assert len(done) == 1 and done[0]["paid"] > bought["cost"] + 10_000
    opt_profit = done[0]["paid"] - bought["cost"]

    week = weekly.week_id(eco.db.clock.today())
    bal_before = a.wallet.balance(U)
    expected_tax = market.capital_gains_tax(interest + opt_profit)
    assert a.bank.settle_weekly_gains_tax(week, now + 10) == {"total_tax": expected_tax, "taxpayers": 1}
    assert a.wallet.balance(U) == bal_before - expected_tax

    monkeypatch.setitem(market.GAINS_TAX_TARGETS, "bonds", False)
    assert market.capital_gains_tax(50_000, "bonds") == 0
    assert market.is_taxable_category("bonds") is False


def test_periodic_tax_loss_offset_carryover_expiry_and_shortfall_debt(eco):
    """#280: 同週の損益通算・最大4週の損失繰越（FIFO）・期限切れ失効・残高不足の借金化を検証する。"""
    from domain import weekly

    # 1. 純粋関数: 繰越控除（FIFO）と4週超失効
    r1 = market.settle_period_tax(-50_000, [], "2026-10-05", carryover_weeks=4)
    assert r1.tax == 0 and r1.remaining_carries == (("2026-10-05", 50_000),)

    r2 = market.settle_period_tax(70_000, r1.remaining_carries, "2026-10-19", carryover_weeks=4)
    assert r2.carry_used == 50_000 and r2.taxable_income == 20_000 and r2.tax == market.capital_gains_tax(20_000)
    assert r2.remaining_carries == ()

    r_exp = market.settle_period_tax(70_000, r1.remaining_carries, "2026-11-09", carryover_weeks=4)
    assert r_exp.carry_used == 0 and r_exp.taxable_income == 70_000

    # 2. DB 統合: 同週の損益通算（+60,000 と -55,000 → 純利益 +5,000 <= 1万なので非課税）
    a = eco.for_guild(G)
    now = time_now()
    a.wallet.credit(U, 500_000, "テスト")
    with a.db.tx():
        a.bank.charge_gains_tax_for(G, U, 60_000, True, "利益")
        a.bank.charge_gains_tax_for(G, U, -55_000, True, "損失")
    w0 = weekly.week_id(eco.db.clock.today())
    assert a.bank.settle_weekly_gains_tax(w0, now) == {"total_tax": 0, "taxpayers": 0}

    # 3. 残高不足時の借金化（手元を 100 ペリカにして税 1,500 → 100 徴収 + 1,400 借金）
    a.wallet.debit_up_to(U, a.wallet.balance(U) - 100, "テスト")
    next_week = "2027-01-04"
    eco.db.conn.execute(
        "INSERT INTO realized_pnl_entries (guild_id, user_id, ts, week, kind, amount, taxable) "
        "VALUES (?, ?, ?, ?, 'crypto_sell_pnl', ?, 1)",
        (G, U, now, next_week, 60_000),
    )
    eco.db.conn.commit()
    res = a.bank.settle_weekly_gains_tax(next_week, now + 1)
    want_tax = market.capital_gains_tax(60_000)
    assert res == {"total_tax": want_tax, "taxpayers": 1}
    # 残高 100 から徴収し、不足 1,400 が借金化（owe_for による種銭貸付があっても純資産は厳密に 100 - want_tax）
    assert a.debt.debt(U) - a.wallet.balance(U) == want_tax - 100


def test_holdings_without_buttons_does_not_pass_view_none(cog):
    """保有が無くてもボタンも無いとき、view=None を渡さない（本物の discord.py は None で落ちる）。"""
    it = It()
    run(invoke(MarketCog.holdings, cog, it))
    assert it.sent[-1].get("view", 0) is not None


async def always_confirm(interaction, needed, title, text, label, **kw):
    async def reply(**k):
        await interaction.response.send_message(**k)

    return reply


def _start_earnings(cog, symbol="cs"):
    """決算の発表前（イベント時の擬似板が動く時間）にする。約定価格が、市況の価格からずれる。"""
    db, now = cog.bot.repos.db, time_now()
    with db.tx():
        db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size, announced, released, leak_hint) "
            "VALUES (?, ?, ?, 1, 0.15, 1, 0, 1)",
            (symbol, now - 60.0, now + 3600.0),
        )


@pytest.mark.parametrize("side", ["long", "short"])
def test_margin_order_during_earnings_never_takes_more_than_the_asked_collateral(cog, side):
    """決算の間は約定価格がずれる。ずれたあとの価格で口数を決め、指定した証拠金を超えて預からない。"""
    _start_earnings(cog)
    cog.bot.repos.for_guild(G).wallet.credit(U, 100_000, "テスト")
    before = cog._economy_svc.balance_of(G, U)
    spot = cog._market_svc.latest_price()
    it = It()
    run(orders.margin_order(cog, as_interaction(it), side, "cs", 20_000, 1, confirm_fn=always_confirm))
    paid = before - cog._economy_svc.balance_of(G, U)
    assert 19_000 < paid <= 20_000
    text = it.sent[-1]["embed"].description
    units, entry, _margin = cog.bot.repos.for_guild(G).margin.margin_position(U, "cs", side)
    filled = entry * market.UNIT / units
    assert abs(filled - spot) > 0.5  # 市況の価格とは違う値段で約定している
    assert market.pel(filled) in text  # 結果に出るのは、実際に約定した価格


def test_sell_confirmation_and_holdings_show_the_price_you_would_get(cog):
    """決算の間の「売りますか？」と保有画面の評価額は、実際に受け取る額と同じになる。"""
    g = cog.bot.repos.for_guild(G)
    g.wallet.credit(U, 100_000, "テスト")
    price = cog._market_svc.latest_price()
    assert g.crypto.crypto_buy(U, 50_000, price, "cs").ok
    _start_earnings(cog)
    snap = cog._market_svc.holdings_snapshot(G, U, random.Random(1))
    units = snap["spots"]["cs"][0]
    value, _fee = market.sell_quote(units, snap["exec_prices"][("spot", "cs")], snap["spreads"]["cs"])
    assert f"{value:,}" in cog.holdings_embed(U, G).description
    it = It()
    seen: list[str] = []

    async def confirm(interaction, needed, title, text, label, **kw):
        seen.append(text)
        return await always_confirm(interaction, needed, title, text, label, **kw)

    before = cog._economy_svc.balance_of(G, U)
    run(orders.sell_spot(cog, as_interaction(it), "cs", confirm_fn=confirm))
    assert cog._economy_svc.balance_of(G, U) - before == value
    assert f"手取り {value:,}" in seen[0]
