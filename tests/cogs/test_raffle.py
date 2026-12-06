"""抽選: 参加費の預かり、当選者への支払い、返金、再起動、持ち主だけが開催できること。"""

import asyncio
import random
import time
from types import SimpleNamespace
from typing import cast

import discord
import pytest

from cogs.raffle.cog import raffle_embed, result_embed
from domain.ports.contracts import RaffleResult
from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories
from tests.fakes import as_channel, as_guild, as_interaction, fake_response, must
from tests.support import make_raffle_cog, make_test_bot, set_test_balance, set_test_debt

NOW = 1_000_000.0


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"))


def open_raffle(eco, fee=1000, closes=NOW + 3600):
    return eco.raffle.raffle_open(99, fee, closes, 555)


def test_winner_gets_the_whole_pool_and_fees_are_taken_up_front(eco):
    assert open_raffle(eco) == (True, "")
    for uid in (1, 2, 3):
        assert eco.raffle.raffle_join(uid, NOW) == (True, "")
        assert eco.wallet.balance(uid) == INITIAL_BALANCE - 1000  # 参加費は先に引かれる
    done = eco.raffle.raffle_close(random.Random(1))
    assert done["winner"] in (1, 2, 3) and done["prize"] == 3000 and not done["refunded"]
    assert eco.wallet.balance(done["winner"]) == INITIAL_BALANCE - 1000 + 3000
    assert sum(eco.wallet.balance(u) for u in (1, 2, 3)) == 3 * INITIAL_BALANCE  # 手数料なし。ペリカの総量は変わらない
    assert eco.raffle.raffle_get() is None and eco.raffle.raffle_close() is None  # 二重には締められない


def test_fewer_than_two_entrants_get_a_full_refund(eco):
    open_raffle(eco)
    eco.raffle.raffle_join(1, NOW)
    done = eco.raffle.raffle_close()
    assert done["winner"] is None and done["refunded"] and eco.wallet.balance(1) == INITIAL_BALANCE


def test_cancel_refunds_everyone(eco):
    open_raffle(eco)
    for uid in (1, 2, 3):
        eco.raffle.raffle_join(uid, NOW)
    done = eco.raffle.raffle_close(cancel=True)
    assert done["refunded"] and all(eco.wallet.balance(u) == INITIAL_BALANCE for u in (1, 2, 3))


def test_join_guards(eco):
    assert eco.raffle.raffle_join(1, NOW)[0] is False  # 募集がない
    open_raffle(eco, fee=2000)
    eco.wallet.credit(1, 2_000, "テスト")  # 初期残高だけでは参加費 2,000 を払えないため足す
    assert eco.raffle.raffle_join(1, NOW) == (True, "")
    assert not eco.raffle.raffle_join(1, NOW)[0]  # 二重参加
    assert not eco.raffle.raffle_join(2, NOW + 3601)[0]  # 締切後
    eco.wallet.stats(3)
    with eco.db.tx():
        set_test_debt(eco, 3, 500)
    assert not eco.raffle.raffle_join(3, NOW)[0]  # 借金中
    eco.wallet.stats(4)
    with eco.db.tx():
        set_test_balance(eco, 4, 1999)
    assert not eco.raffle.raffle_join(4, NOW)[0]  # 残高不足
    assert eco.raffle.raffle_get()["entries"] == [1]
    assert not open_raffle(eco)[0]  # 募集中は1つだけ


def test_open_raffle_survives_a_restart(tmp_path):
    path = str(tmp_path / "t.db")
    first = open_repositories(path)
    open_raffle(first)
    first.raffle.raffle_join(1, NOW)
    first.raffle.raffle_set_message(must(first.raffle.raffle_get())["id"], 4242)
    second = open_repositories(path)
    r = second.raffle.raffle_get()
    assert (must(r)["fee"], must(r)["entries"], must(r)["message_id"]) == (1000, [1], 4242)
    assert second.wallet.balance(1) == INITIAL_BALANCE - 1000


def test_raffle_does_not_touch_stats(eco):
    open_raffle(eco)
    eco.raffle.raffle_join(1, NOW)
    eco.raffle.raffle_join(2, NOW)
    eco.raffle.raffle_close(random.Random(0))
    s = eco.wallet.stats(1)
    assert s["games_played"] == 0 and s["total_wagered"] == 0
    assert eco.db.conn.execute("SELECT COUNT(*) FROM weekly_stats").fetchone()[0] == 0


def test_embeds_show_entrants_and_prize(eco):
    open_raffle(eco)
    eco.raffle.raffle_join(1, NOW)
    eco.raffle.raffle_join(2, NOW)
    assert "2人" in must(raffle_embed(eco.raffle.raffle_get()).description) and "2,000" in must(
        raffle_embed(eco.raffle.raffle_get()).description
    )
    done = eco.raffle.raffle_close(random.Random(2))
    assert f"<@{done['winner']}>" in must(result_embed(done).description)


class Msg:
    def __init__(self, mid=4242):
        self.id = mid
        self.edits = []
        self.pins = 0
        self.unpins = 0

    async def edit(self, **kw):
        self.edits.append(kw)

    async def pin(self):
        self.pins += 1

    async def unpin(self):
        self.unpins += 1


class Channel:
    def __init__(self):
        self.sent, self.msg = [], Msg()

    def get_partial_message(self, mid):
        return self.msg

    async def send(self, content=None, **kw):
        self.sent.append((content, kw["embed"].title))


def make_cog(eco, owners=(99,)):
    ch = Channel()
    guild = SimpleNamespace(id=1, get_channel=lambda cid: ch)
    bot = make_test_bot(repos=eco, config={"allowed_guild_ids": [1], "owner_ids": list(owners)})
    bot.guilds = [guild]
    cog = make_raffle_cog(bot)
    # 自動開催は時刻しだいなので、ここでは出さない（専用のテストで見る）
    setattr(cog._raffle, "scheduled_due", lambda *a: None)  # noqa: B010
    return cog, ch


def test_run_once_closes_only_overdue_raffles_and_announces(eco, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch = make_cog(eco)
    open_raffle(eco, closes=9e12)  # まだ先
    eco.raffle.raffle_set_message(eco.raffle.raffle_get()["id"], 4242)
    asyncio.run(cog.run_once())
    assert eco.raffle.raffle_get() is not None and not ch.sent
    with eco.db.tx():
        eco.db.conn.execute("UPDATE raffle SET closes=1")  # 締切を過ぎた（再起動のあとなど）
    eco.raffle.raffle_join(1, 0.5)
    eco.raffle.raffle_join(2, 0.5)
    asyncio.run(cog.run_once())
    assert eco.raffle.raffle_get() is None
    assert ch.sent[0][1] == "🎟️ 抽選 結果発表！" and ch.sent[0][0].startswith("🎉 <@")
    assert ch.msg.edits and ch.msg.edits[0]["view"] is None and ch.msg.unpins == 1  # ボタンとピン留めを外す


def make_host_cog(eco, monkeypatch, channel=True):
    cog, ch = make_cog(eco)
    sent = []

    class Chan:
        id = 888
        mention = "#告知"

        async def send(self, **kw):
            m = Msg(7777)
            sent.append((kw["embed"].title, len(kw["view"].children), m))
            return m

    chan = Chan() if channel else None
    monkeypatch.setattr("cogs.raffle.cog.announce_channel", lambda guild, e: chan)
    guild = SimpleNamespace(id=1, name="テスト鯖", get_channel=lambda cid: ch)
    return cog, guild, sent, ch


def test_host_posts_in_the_announce_channel_and_saves_the_message(eco, monkeypatch):
    cog, guild, sent, _ = make_host_cog(eco, monkeypatch)
    ok, text = asyncio.run(cog.host(as_guild(guild), 99, 1500, 30))
    r = eco.raffle.raffle_get()
    assert (
        ok
        and (r["fee"], r["message_id"], r["channel_id"]) == (1500, 7777, 888)
        and [(t, n) for t, n, _ in sent] == [("🎟️ 抽選 参加者募集中！", 1)]
        and sent[0][2].pins == 1
    )
    assert abs(r["closes"] - time.time() - 30 * 60) < 5
    ok, text = asyncio.run(cog.host(as_guild(guild), 99, 1500, 30))  # 募集中は1つだけ
    assert not ok and "すでに" in text and len(sent) == 1


def test_host_random_fee_is_in_range_and_needs_a_channel(eco, monkeypatch):
    cog, guild, sent, _ = make_host_cog(eco, monkeypatch)
    asyncio.run(cog.host(as_guild(guild), 99))
    assert 500 <= eco.raffle.raffle_get()["fee"] <= 3000 and eco.raffle.raffle_get()["fee"] % 100 == 0
    eco2 = eco
    cog2, guild2, sent2, _ = make_host_cog(eco2, monkeypatch, channel=False)
    eco2.raffle.raffle_close(cancel=True)
    ok, text = asyncio.run(cog2.host(as_guild(guild2), 99, 1000))
    assert not ok and "チャンネル" in text and eco2.raffle.raffle_get() is None


def test_host_random_fee_is_deterministic_with_injected_rng(eco, monkeypatch):
    cog, guild, sent, _ = make_host_cog(eco, monkeypatch)
    asyncio.run(cog.host(as_guild(guild), 99, rng=random.Random(42)))
    first = eco.raffle.raffle_get()["fee"]
    eco.raffle.raffle_close(cancel=True)
    asyncio.run(cog.host(as_guild(guild), 99, rng=random.Random(42)))
    second = eco.raffle.raffle_get()["fee"]
    assert first == second and 500 <= first <= 3000 and first % 100 == 0


def test_cancel_refunds_and_reports(eco, monkeypatch):
    cog, guild, sent, ch = make_host_cog(eco, monkeypatch)
    asyncio.run(cog.host(as_guild(guild), 99, 1000, 30))
    eco.raffle.raffle_join(1, time.time())
    eco.raffle.raffle_join(2, time.time())
    ok, text = asyncio.run(cog.cancel(as_guild(guild)))
    assert (
        ok
        and "2人に返金" in text
        and eco.raffle.raffle_get() is None
        and eco.wallet.balance(1) == INITIAL_BALANCE
        and ch.msg.unpins == 1
    )
    assert not asyncio.run(cog.cancel(as_guild(guild)))[0]


def test_join_button_charges_updates_the_post_and_rejects_repeats(eco, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, _ = make_cog(eco)
    open_raffle(eco, closes=9e12)
    eco.raffle.raffle_set_message(eco.raffle.raffle_get()["id"], 4242)
    log = []

    class Resp:
        async def edit_message(self, **kw):
            log.append(("edit", kw["embed"].description))

        async def send_message(self, **kw):
            log.append(("send", kw["embed"].title))

    class Follow:
        async def send(self, **kw):
            log.append(("follow", kw["embed"].title))

    def click(uid, mid=4242):
        return SimpleNamespace(
            user=SimpleNamespace(id=uid),
            guild_id=1,
            message=SimpleNamespace(id=mid),
            response=Resp(),
            followup=Follow(),
        )

    asyncio.run(cog.on_join(as_interaction(click(1))))
    assert (
        [k for k, _ in log] == ["edit", "follow"]
        and "1人" in log[0][1]
        and eco.wallet.balance(1) == INITIAL_BALANCE - 1000
    )
    log.clear()
    asyncio.run(cog.on_join(as_interaction(click(1))))  # 二重参加
    asyncio.run(cog.on_join(as_interaction(click(2, mid=1))))  # 別の投稿のボタン
    assert (
        log == [("send", "❌ 参加できません"), ("send", "❌ 募集は終わりました")]
        and eco.wallet.balance(2) == INITIAL_BALANCE
    )


def test_repost_moves_the_post_and_deletes_the_old_one(eco, monkeypatch):
    cog, guild, sent, ch = make_host_cog(eco, monkeypatch)
    open_raffle(eco, closes=9e12)
    eco.raffle.raffle_join(1, NOW)
    eco.raffle.raffle_set_message(eco.raffle.raffle_get()["id"], 4242)
    deleted = []

    class Old(Msg):
        async def delete(self):
            deleted.append(True)

    ch.msg = Old()
    ok, text = asyncio.run(cog.repost(as_guild(guild)))
    r = eco.raffle.raffle_get()
    assert ok and (r["message_id"], r["channel_id"], r["entries"]) == (7777, 888, [1]) and deleted == [True]
    assert [(t, n) for t, n, _ in sent] == [("🎟️ 抽選 参加者募集中！", 1)] and sent[0][2].pins == 1
    eco.raffle.raffle_close(cancel=True)
    assert not asyncio.run(cog.repost(as_guild(guild)))[0]  # 募集中がなければ出し直せない


# ------------------------------ ビンゴ・自動開催 ------------------------------ #
def open_bingo(eco, fee=1000, closes=NOW + 3600):
    return eco.raffle.raffle_open(99, fee, closes, 555, "bingo")


def test_bingo_deals_a_card_per_entrant_and_pays_the_first_line(eco):
    open_bingo(eco)
    for uid in (1, 2, 3):
        assert eco.raffle.raffle_join(uid, NOW, random.Random(uid))[0]
    view = eco.raffle.raffle_get()
    assert view["kind"] == "bingo" and sorted(view["cards"]) == [1, 2, 3]
    done = eco.raffle.raffle_close(random.Random(5))
    steps = done["steps"]
    assert steps and steps[-1].bingo and set(done["winners"]) == set(steps[-1].bingo)
    assert sum(done["payouts"].values()) == done["prize"] == 3000
    for uid in (1, 2, 3):
        expected = INITIAL_BALANCE - 1000 + done["payouts"].get(uid, 0)
        assert eco.wallet.balance(uid) == expected


def test_bingo_with_one_entrant_refunds_and_lottery_keeps_no_cards(eco):
    open_bingo(eco)
    eco.raffle.raffle_join(1, NOW)
    done = eco.raffle.raffle_close()
    assert done["refunded"] and done["steps"] == [] and eco.wallet.balance(1) == INITIAL_BALANCE
    open_raffle(eco)
    eco.raffle.raffle_join(1, NOW)
    assert eco.raffle.raffle_get()["cards"] == {}


class FixedClock:
    def __init__(self, ts):
        self.ts = ts

    def now(self):
        import datetime

        return datetime.datetime.fromtimestamp(self.ts, datetime.UTC)

    def now_ts(self):
        return self.ts

    def offset_hours(self):
        return 9


def test_schedule_opens_once_per_day_inside_the_window_even_after_a_cancel(eco):
    import datetime

    from services.raffle import RaffleService

    jst = datetime.timezone(datetime.timedelta(hours=9))
    clock = FixedClock(datetime.datetime(2026, 12, 2, 12, tzinfo=jst).timestamp())
    svc = RaffleService(eco.raffle, clock)  # type: ignore[arg-type]
    gid = eco.raffle._g()
    due = svc.scheduled_due(gid, 9, 21)
    assert due is not None and due[0] == datetime.datetime(2026, 12, 2, 21, tzinfo=jst).timestamp()
    assert svc.open(gid, 0, 1000, 0, 555, kind=due[1], closes=due[0])[0]
    assert svc.scheduled_due(gid, 9, 21) is None  # 募集中
    svc.cancel(gid)
    assert svc.scheduled_due(gid, 9, 21) is None  # 同じ日の分は、中止しても出し直さない
    clock.ts = datetime.datetime(2026, 12, 2, 22, tzinfo=jst).timestamp()
    assert svc.scheduled_due(gid, 9, 21) is None  # 募集時間の外
    clock.ts = datetime.datetime(2026, 12, 3, 9, tzinfo=jst).timestamp()
    nxt = svc.scheduled_due(gid, 9, 21)
    assert nxt is not None and nxt[1] != due[1]  # 翌日は別の形式


def test_run_once_opens_the_scheduled_raffle_unless_the_feature_is_off(eco, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, guild, sent, _ = make_host_cog(eco, monkeypatch)
    monkeypatch.setattr(cog.bot, "guilds", [guild])
    monkeypatch.setattr(cog._raffle, "scheduled_due", lambda *a: (9e12, "bingo"))
    monkeypatch.setattr("cogs.raffle.cog.approval_guard.feature_off", lambda repo, gid, key: True)
    asyncio.run(cog.run_once())
    assert eco.raffle.raffle_get() is None
    monkeypatch.setattr("cogs.raffle.cog.approval_guard.feature_off", lambda repo, gid, key: False)
    asyncio.run(cog.run_once())
    r = eco.raffle.raffle_get()
    assert (r["kind"], r["host_id"], r["closes"]) == ("bingo", 0, 9e12)
    assert sent[0][:2] == ("🎱 ビンゴ 参加者募集中！", 2)  # 参加と「自分のカード」


class LiveChannel:
    """ビンゴの実況を受けるチャンネル。送った投稿ごとに Msg を返し、本文・embed・通知の設定を記録する。"""

    def __init__(self, fail_edits=False):
        self.posts = []  # (content, embed, allowed_mentions, Msg)
        self.msg = Msg()
        self.fail_edits = fail_edits

    def get_partial_message(self, mid):
        return self.msg

    async def send(self, content=None, **kw):
        m = Msg(6000 + len(self.posts))
        if self.fail_edits:

            async def broken(**_):
                raise discord.HTTPException(fake_response(500), "boom")

            m.edit = broken  # type: ignore[method-assign]
        self.posts.append((content, kw.get("embed"), kw.get("allowed_mentions"), m))
        return m


def notifies(allowed):
    """その投稿で、メンションした人に通知が飛ぶか（users に人が入っているか）。"""
    return bool(allowed is not None and allowed.users)


def play_bingo(eco, monkeypatch, uids=(1, 2), fail_edits=False):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, _ = make_cog(eco)
    ch = LiveChannel(fail_edits)
    monkeypatch.setattr(cog.bot, "guilds", [SimpleNamespace(id=1, get_channel=lambda cid: ch)])
    waits = []

    async def no_wait(seconds):
        waits.append(seconds)

    monkeypatch.setattr(cog, "sleep", no_wait)
    open_bingo(eco, closes=1)
    eco.raffle.raffle_set_message(eco.raffle.raffle_get()["id"], 4242)
    for uid in uids:
        eco.raffle.raffle_join(uid, 0.5, random.Random(uid))
    cards = dict(eco.raffle.raffle_get()["cards"])
    closed = []
    real_close = cog._raffle.close_if_due

    def close(gid):
        done = real_close(gid)
        closed.append(done)
        return done

    monkeypatch.setattr(cog._raffle, "close_if_due", close)

    async def run():
        await cog.run_once()
        await asyncio.gather(*cog._live)

    asyncio.run(run())
    return ch, waits, cards, closed[0]


def test_bingo_starts_with_a_ping_then_posts_one_card_each_and_plays_ball_by_ball(eco, monkeypatch):
    ch, waits, cards, done = play_bingo(eco, monkeypatch, uids=(1, 2, 3))
    steps = done["steps"]
    start, card_posts, live, result = ch.posts[0], ch.posts[1:4], ch.posts[4], ch.posts[-1]
    assert len(ch.posts) == 6
    # 開始: 参加者全員をメンションして通知する
    assert start[0] == "🎱 ビンゴ開始！ <@1> <@2> <@3>" and start[1].title == "🎱 ビンゴ 開始！"
    assert [o.id for o in start[2].users] == [1, 2, 3]
    # カード: 1人1通。本文で持ち主をメンションするが、通知はしない
    assert [c for c, *_ in card_posts] == ["<@1>", "<@2>", "<@3>"]
    assert all(e.title == "🎫 ビンゴカード" and "FREE" in e.description for _, e, _, _ in card_posts)
    # 実況: 1つの投稿を、1球ずつ書き換える
    assert live[1].title == "🎱 ビンゴ 抽選中…" and len(live[3].edits) == len(steps)
    assert live[3].edits[-1]["embed"].title == "🎱 ビンゴ！"
    # 結果: 当選者を通知つきでメンションする
    assert result[1].title == "🎱 ビンゴ 結果発表！" and result[0].startswith("🎉 <@")
    assert [o.id for o in result[2].users] == done["winners"]
    # 通知が飛ぶのは開始と結果の2回だけ
    assert [notifies(a) for _, _, a, _ in ch.posts] == [True, False, False, False, False, True]
    # 球は1つずつ、5秒ごと（最初の1球の前と、最後の1球のあとにも1拍おく）
    assert waits == [5] * (len(steps) + 1)
    assert ch.msg.edits[0]["view"] is None and ch.msg.unpins == 1


def test_bingo_edits_only_the_cards_that_have_the_ball_and_marks_reach_and_bingo(eco, monkeypatch):
    ch, _, cards, done = play_bingo(eco, monkeypatch, uids=(1, 2, 3))
    steps = done["steps"]
    for (_, _, _, msg), uid in zip(ch.posts[1:4], (1, 2, 3), strict=True):
        hits = [s.ball for s in steps if s.ball in cards[uid]]
        assert len(msg.edits) == len(hits)  # 数字を持たないカードは書き換えない
        if hits:
            last = msg.edits[-1]["embed"]
            assert f"[{hits[-1]}]" in last.description
            if uid in steps[-1].bingo:
                assert "🎉" in last.title
            elif any(uid in s.reach for s in steps):
                assert "🔥" in last.title
    assert any("🎉" in m.edits[-1]["embed"].title for *_, m in ch.posts[1:4] if m.edits)


def test_bingo_keeps_going_when_edits_fail(eco, monkeypatch):
    ch, waits, _, done = play_bingo(eco, monkeypatch, fail_edits=True)
    assert ch.posts[-1][1].title == "🎱 ビンゴ 結果発表！" and len(waits) == len(done["steps"]) + 1
    assert eco.wallet.balance(done["winners"][0]) > INITIAL_BALANCE - 1000  # 支払いは済んでいる


def test_bingo_start_ping_is_split_to_fit_one_message(eco, monkeypatch):
    cog, _ = make_cog(eco)
    ch = LiveChannel()
    raffle = cast("RaffleResult", {"entries": list(range(1, 121)), "prize": 120_000})
    asyncio.run(cog._announce_bingo_start(as_guild(SimpleNamespace(id=1)), as_channel(ch), raffle))
    assert [len(a.users) for _, _, a, _ in ch.posts] == [50, 50, 20]
    for content, _, allowed, _ in ch.posts:
        assert content.count("<@") == len(allowed.users) and len(content) < 2000
        assert all(f"<@{o.id}>" in content for o in allowed.users)
    assert ch.posts[0][1] is not None and ch.posts[1][1] is None and ch.posts[2][1] is None


def test_commentary_changes_with_the_scene():
    from cogs.raffle.embeds import bingo_scene, commentary
    from domain.bingo import BingoStep

    steps = [
        BingoStep(1, (), ()),
        BingoStep(16, (7,), ()),
        BingoStep(31, (7, 8, 9), ()),
        BingoStep(46, (7, 8, 9), ()),
        BingoStep(61, (8, 9), (7,)),
    ]
    assert [bingo_scene(steps, i) for i in range(1, 6)] == ["normal", "reach", "multi_reach", "near", "bingo"]
    assert "B-1" in commentary(steps, 1) and "<@" not in commentary(steps, 1)
    assert "<@7>" in commentary(steps, 2) and "リーチ" in commentary(steps, 2)
    third = commentary(steps, 3)
    assert "<@8>" in third and "<@9>" in third and "<@7>" not in third  # 新しくリーチした人だけ
    assert "3人" in commentary(steps, 4)
    assert "<@7>" in commentary(steps, 5) and "ビンゴ" in commentary(steps, 5)
    assert commentary(steps, 3) == commentary(steps, 3)  # 乱数を使わない
    same_scene = [BingoStep(b, (), ()) for b in (1, 2, 3)]
    assert len({commentary(same_scene, i).replace(f"B-{i}", "") for i in (1, 2, 3)}) == 3  # 同じ場面でも文が変わる


def test_frame_shows_reach_and_near_players_without_leaking_the_future():
    from cogs.raffle.embeds import bingo_frame_embed
    from domain.bingo import play

    card_a = list(CARD)
    card_b = [6, 21, 36, 51, 66, 7, 22, 37, 52, 67, 8, 23, 0, 53, 68, 9, 24, 39, 54, 69, 10, 25, 40, 55, 70]
    steps = play({1: card_a, 2: card_b}, [3, 18, 8, 48, 63])
    frame = must(bingo_frame_embed(steps, 2, {1: card_a, 2: card_b}).description)
    assert "あと2つ: <@1>" in frame and "I-18" in frame and "G-48" not in frame
    assert bingo_frame_embed(steps, 2, {1: card_a, 2: card_b}).title == "🎱 ビンゴ 抽選中…"
    frame = must(bingo_frame_embed(steps, 4, {1: card_a, 2: card_b}).description)
    assert "🔥 リーチ: <@1>" in frame
    assert bingo_frame_embed(steps, 5, {1: card_a, 2: card_b}).title == "🎱 ビンゴ！"


def test_result_shows_every_winners_card():
    from domain.bingo import play

    steps = play({7: CARD, 8: list(CARD)}, [3, 18, 48, 63])
    raffle = cast(
        "RaffleResult",
        {
            "kind": "bingo",
            "entries": [7, 8, 9],
            "fee": 1000,
            "prize": 3000,
            "winners": [7, 8],
            "payouts": {7: 1500, 8: 1500},
            "cards": {7: CARD, 8: list(CARD), 9: list(CARD)},
            "steps": steps,
        },
    )
    text = must(result_embed(raffle).description)
    assert "<@7> のカード" in text and "<@8> のカード" in text and "<@9> のカード" not in text
    assert text.count("|[18]|") == 2
    many = cast("RaffleResult", {**raffle, "winners": list(range(20)), "cards": dict.fromkeys(range(20), CARD)})
    text = must(result_embed(many).description)
    assert len(text) <= 4096 and "のカードは省略しました" in text


def test_card_button_shows_only_your_own_card(eco, monkeypatch):
    cog, _ = make_cog(eco)
    open_bingo(eco, closes=9e12)
    eco.raffle.raffle_set_message(eco.raffle.raffle_get()["id"], 4242)
    eco.raffle.raffle_join(1, NOW, random.Random(1))
    shown = []

    class Resp:
        async def send_message(self, **kw):
            shown.append((kw["embed"].title, kw["embed"].description, kw.get("ephemeral")))

    def click(uid):
        return SimpleNamespace(
            user=SimpleNamespace(id=uid), guild_id=1, message=SimpleNamespace(id=4242), response=Resp()
        )

    asyncio.run(cog.on_card(as_interaction(click(1))))
    asyncio.run(cog.on_card(as_interaction(click(2))))
    assert shown[0][0] == "🎫 あなたのビンゴカード" and "FREE" in shown[0][1] and shown[0][2] is True
    assert shown[1][0] == "❌ カードがありません"


# ------------------------------ ビンゴのカードの枠 ------------------------------ #
CARD = [1, 16, 31, 46, 61, 2, 17, 32, 47, 62, 3, 18, 0, 48, 63, 4, 19, 34, 49, 64, 5, 20, 35, 50, 65]


def test_card_text_frames_every_cell_including_the_header_and_free():
    from cogs.raffle.embeds import card_text

    text = card_text(CARD)
    assert text.startswith("```\n") and text.endswith("\n```")
    rows = text.strip("`").strip("\n").split("\n")
    assert len(rows) == 13  # 罫線 7 本と、ヘッダ 1 行・数字 5 行
    assert len({len(r) for r in rows}) == 1 and len(rows[0]) == 26  # 幅が揃う
    assert all(r.isascii() for r in rows)  # 全角・絵文字を使わない
    borders, cells = rows[0::2], rows[1::2]
    assert all(set(b) <= {"+", "-", "="} and b.count("+") == 6 for b in borders)
    assert all(r.startswith("|") and r.endswith("|") and r.count("|") == 6 for r in cells)
    assert cells[0] == "|  B |  I |  N |  G |  O |" and rows[2].count("=") == 20  # ヘッダの下は二重線
    assert cells[3] == "|  3 | 18 |FREE| 48 | 63 |"


def test_card_text_marks_only_the_drawn_numbers():
    from cogs.raffle.embeds import card_text

    rows = card_text(CARD, {5, 17, 75}).strip("`").strip("\n").split("\n")
    assert rows[5] == "|  2 |[17]| 32 | 47 | 62 |"
    assert rows[11] == "| [5]| 20 | 35 | 50 | 65 |"  # 1桁も右に寄せて幅を保つ
    assert len({len(r) for r in rows}) == 1 and "[75]" not in "".join(rows)  # カードに無い球は出ない
