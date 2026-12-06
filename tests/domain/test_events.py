"""突発イベント: 日付とサーバーで決まる開催、勝ち分の上乗せと上限、開始・終了の告知。"""

import asyncio
import datetime
from types import SimpleNamespace

import pytest

from cogs.casino import common
from domain import events
from infra.db.repositories import open_repositories
from tests.fakes import as_guild, must
from tests.support import make_casino_deps, make_event_cog, make_test_bot

pytestmark = [pytest.mark.real_scope, pytest.mark.real_events]

G = 10
DAY = datetime.date(2026, 11, 2)
JST = datetime.timezone(datetime.timedelta(hours=9))


def run(coro):
    return asyncio.run(coro)


def at(day, minutes):
    return datetime.datetime.combine(day, datetime.time(minutes // 60, minutes % 60), tzinfo=JST)


def test_schedule_is_deterministic_and_inside_the_window():
    seen_games = set()
    for i in range(200):
        day = DAY + datetime.timedelta(days=i)
        ev = events.schedule(G, day)
        assert ev == events.schedule(G, day)  # 同じ日・同じサーバーなら同じ
        assert events.EARLIEST_MIN <= ev.start_min <= events.LATEST_MIN and ev.start_min % 5 == 0
        assert ev.end_min <= 24 * 60  # 0時をまたがない
        seen_games.add(ev.game)
    assert seen_games == set(events.GAMES)  # どのゲームも選ばれうる
    assert any(
        events.schedule(G, DAY + datetime.timedelta(days=i)) != events.schedule(G + 1, DAY + datetime.timedelta(days=i))
        for i in range(10)
    )


def test_active_only_during_the_thirty_minutes():
    ev = events.schedule(G, DAY)
    assert events.active(G, at(DAY, ev.start_min)) == ev
    assert events.active(G, at(DAY, ev.end_min - 1)) == ev
    assert events.active(G, at(DAY, ev.end_min)) is None and events.active(G, at(DAY, ev.start_min - 1)) is None


def test_bonus_only_on_wins_and_is_capped():
    assert events.bonus(1000, 3000) == 400  # 勝ち分2000の20%
    assert events.bonus(1000, 1000) == 0 and events.bonus(1000, 0) == 0
    assert events.bonus(100_000, 1_000_000) == events.BONUS_CAP


def make_bot(tmp_path, monkeypatch, now):
    bot = make_test_bot(str(tmp_path / "t.db"), strict=True)
    monkeypatch.setattr(bot.services.clock, "now", lambda: now[0])
    return bot


def test_settle_adds_the_bonus_only_for_the_event_game(tmp_path, monkeypatch):
    ev = events.schedule(G, DAY)
    now = [at(DAY, ev.start_min + 1)]
    bot = make_bot(tmp_path, monkeypatch, now)
    deps = make_casino_deps(bot)
    other = next(g for g in events.GAMES if g != ev.game)
    for game, expect_bonus in ((ev.game, 400), (other, 0)):
        eco = bot.repos.for_guild(G)
        eid = eco.escrow.place_bet(1, 1000, game)
        ctx = common.GameContext(deps, 1, eid, game, 1000, G)
        before = eco.wallet.balance(1)
        net = ctx.settle(3000)
        assert ctx.event_bonus == expect_bonus and net == 2000 + expect_bonus
        assert eco.wallet.balance(1) == before + 3000 + expect_bonus
    now[0] = at(DAY, ev.end_min + 1)  # 終わったあとは付かない
    eid = eco.escrow.place_bet(1, 1000, ev.game)
    ctx = common.GameContext(deps, 1, eid, ev.game, 1000, G)
    assert ctx.settle(3000) == 2000 and ctx.event_bonus == 0


class Chan:
    def __init__(self):
        self.sent = []

    def permissions_for(self, _me):
        return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

    async def send(self, **kw):
        self.sent.append(kw)


def test_cog_announces_start_and_end_once_even_after_restart(tmp_path, monkeypatch):
    ev = events.schedule(G, DAY)
    now = [at(DAY, ev.start_min - 10)]
    chan = Chan()
    guild = SimpleNamespace(id=G, me=object(), system_channel=chan, get_channel=lambda cid: None)
    bot = make_bot(tmp_path, monkeypatch, now)
    bot.guilds = [guild]
    cog = make_event_cog(bot)
    run(cog.run_once())
    assert chan.sent == []  # 開始前は何も投稿しない
    now[0] = at(DAY, ev.start_min + 2)
    run(cog.run_once())
    run(make_event_cog(bot).run_once())  # 再起動しても二重に告知しない
    assert (
        len(chan.sent) == 1
        and "突発イベント" in chan.sent[0]["embed"].title
        and ev.game in chan.sent[0]["embed"].description
    )
    now[0] = at(DAY, ev.end_min + 1)
    run(cog.run_once())
    run(cog.run_once())
    assert len(chan.sent) == 2 and "終了" in chan.sent[1]["embed"].title


def test_event_missed_while_down_is_not_announced(tmp_path, monkeypatch):
    ev = events.schedule(G, DAY)
    chan = Chan()
    guild = SimpleNamespace(id=G, me=object(), system_channel=chan, get_channel=lambda cid: None)
    now = [at(DAY, ev.end_min + 5)]
    bot = make_bot(tmp_path, monkeypatch, now)
    bot.guilds = [guild]
    run(make_event_cog(bot).run_once())
    assert chan.sent == []


# ----------------------------- 持ち主が開く特別イベント ----------------------------- #


def test_bonus_takes_a_custom_boost_and_best_boost_never_stacks():
    assert events.bonus(100, 300, 1.0) == 200 and events.bonus(100, 300, 0.2) == 40
    assert events.bonus(1000, 100_000, 3.0) == events.BONUS_CAP
    ev = events.Event("スロット", 0, DAY)
    manual = {"game": "スロット", "boost": 120, "starts": 1.0}
    assert events.best_boost("スロット", None, None) == 0
    assert events.best_boost("スロット", ev, None) == events.BOOST
    assert events.best_boost("スロット", None, manual) == 1.2
    assert events.best_boost("スロット", ev, manual) == 1.2  # 重ねず、大きいほう
    assert events.best_boost("スロット", ev, {"game": "スロット", "boost": 10, "starts": 2.0}) == events.BOOST
    assert events.best_boost("ルーレット", ev, manual) == 0  # 別のゲームには付かない


def test_manual_event_lifecycle(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db")).for_guild(G)
    assert (
        eco.events.manual_event_get(100) is None
        and eco.events.manual_event_stop(100) is None
        and eco.events.manual_event_finish_due(100) is None
    )
    eco.events.manual_event_start("ルーレット", 80, 50, 200)
    assert eco.events.manual_event_get(49) is None  # 開始前
    assert (
        must(eco.events.manual_event_get(50))["boost"] == 80
        and eco.events.manual_event_get(199) is not None
        and eco.events.manual_event_get(200) is None
    )
    assert eco.events.manual_event_finish_due(199) is None  # まだ
    done = eco.events.manual_event_finish_due(200)
    assert must(done)["game"] == "ルーレット" and eco.events.manual_event_finish_due(300) is None  # 終了の告知は1回だけ
    eco.events.manual_event_start("パチンコ", 50, 0, 1000)
    eco.events.manual_event_start("スロット", 60, 0, 1000)  # 新しく開くと置き換わる
    assert must(eco.events.manual_event_get(10))["game"] == "スロット"
    stopped = eco.events.manual_event_stop(500)
    assert must(stopped)["game"] == "スロット" and eco.events.manual_event_get(501) is None
    assert (
        eco.events.manual_event_stop(501) is None and eco.events.manual_event_finish_due(5000) is None
    )  # 手動終了のあとに二重告知しない


def test_manual_events_are_per_guild(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"))
    eco.for_guild(G).events.manual_event_start("ルーレット", 50, 0, 1000)
    assert eco.for_guild(G).events.manual_event_get(10) and eco.for_guild(G + 1).events.manual_event_get(10) is None


def test_settle_applies_the_manual_boost_for_its_game_only(tmp_path, monkeypatch):
    now = [at(DAY, 60)]  # 1:00 → 定例イベントはない
    bot = make_bot(tmp_path, monkeypatch, now)
    deps = make_casino_deps(bot)
    eco = bot.repos.for_guild(G)
    t = bot.services.clock.now_ts()
    eco.events.manual_event_start("スロット", 100, t - 10, t + 600)
    for game, expect in (("スロット", 200), ("ルーレット", 0)):
        eid = eco.escrow.place_bet(1, 100, game)
        ctx = common.GameContext(deps, 1, eid, game, 100, G)
        net = ctx.settle(300)
        assert ctx.event_bonus == expect and net == 200 + expect  # 勝ち分200に+100%
    eco.events.manual_event_stop(t)  # 終わらせたあとは付かない
    eid = eco.escrow.place_bet(1, 100, "スロット")
    ctx = common.GameContext(deps, 1, eid, "スロット", 100, G)
    assert ctx.settle(300) == 200 and ctx.event_bonus == 0


def test_manual_boost_does_not_stack_with_the_scheduled_event(tmp_path, monkeypatch):
    ev = events.schedule(G, DAY)
    now = [at(DAY, ev.start_min + 1)]
    bot = make_bot(tmp_path, monkeypatch, now)
    deps = make_casino_deps(bot)
    eco = bot.repos.for_guild(G)
    t = bot.services.clock.now_ts()
    eco.events.manual_event_start(ev.game, 10, t - 10, t + 600)  # 定例(20%)より小さい特別イベント
    eid = eco.escrow.place_bet(1, 1000, ev.game)
    ctx = common.GameContext(deps, 1, eid, ev.game, 1000, G)
    assert ctx.settle(3000) == 2000 + 400 and ctx.event_bonus == 400  # 20% のほうだけ


def make_cog(tmp_path, monkeypatch):
    chan = Chan()
    guild = SimpleNamespace(id=G, name="鯖", me=object(), system_channel=chan, get_channel=lambda cid: None)
    now = [at(DAY, 60)]
    bot = make_bot(tmp_path, monkeypatch, now)
    bot.guilds = [guild]
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    return make_event_cog(bot), bot, guild, chan


def test_cog_start_announces_replaces_and_stop_announces_the_end(tmp_path, monkeypatch):
    cog, bot, guild, chan = make_cog(tmp_path, monkeypatch)
    ok, text = run(cog.start_manual(as_guild(guild), "スロット", 80, 45))
    assert ok and "45分" in text and "+80%" in text and "置き換え" not in text
    e = chan.sent[-1]["embed"]
    assert "特別イベント発生" in e.title and "1.8倍" in e.description and "/カジノ スロット" in e.description
    ok, text = run(cog.start_manual(as_guild(guild), "ルーレット", 50, 30))
    assert (
        "置き換え" in text
        and bot.repos.for_guild(G).events.manual_event_get(bot.services.clock.now_ts())["game"] == "ルーレット"
    )
    ok, text = run(cog.stop_manual(as_guild(guild)))
    assert ok and "終了" in chan.sent[-1]["embed"].title
    ok, text = run(cog.stop_manual(as_guild(guild)))
    assert not ok and len(chan.sent) == 3  # 開催中でなければ何も出さない


def test_cog_announces_the_end_once_when_time_runs_out(tmp_path, monkeypatch):
    cog, bot, guild, chan = make_cog(tmp_path, monkeypatch)
    t = bot.services.clock.now_ts()
    bot.repos.for_guild(G).events.manual_event_start("ルーレット", 50, t - 100, t - 1)  # 時間が過ぎた
    run(cog.run_once())
    run(cog.run_once())
    run(make_event_cog(bot).run_once())
    assert len(chan.sent) == 1 and "終了" in chan.sent[0]["embed"].title


def test_a_removed_game_in_a_running_manual_event_does_not_break_the_announcements(tmp_path, monkeypatch):
    """廃止したゲーム（例: コイン）の特別イベントが DB に残っていても、終了の告知で落ちない。"""
    cog, bot, guild, chan = make_cog(tmp_path, monkeypatch)
    t = bot.services.clock.now_ts()
    bot.repos.for_guild(G).events.manual_event_start("コイン", 50, t - 100, t - 1)
    run(cog.run_once())
    assert len(chan.sent) == 1 and "終了" in chan.sent[0]["embed"].title
    bot.repos.for_guild(G).events.manual_event_start("コイン", 50, t - 10, t + 600)
    ok, text = run(cog.stop_manual(as_guild(guild)))
    assert ok and "コイン" in text


def test_the_coin_game_is_gone():
    from cogs.casino.cog import Casino
    from domain import missions

    assert "コイン" not in events.GAMES and "コイン" not in missions.GAMES
    assert not hasattr(Casino, "coin")


# ----------------------------- 予定表（/イベント 予定） ----------------------------- #
def test_schedule_table_lists_raffle_horse_and_event_in_time_order():
    from domain import schedule

    items = schedule.day_items(DAY, G, 9.0, raffle_open_hour=9, raffle_close_hour=21)
    assert [i.start_min for i in items] == sorted(i.start_min for i in items)
    titles = " ".join(i.title for i in items)
    assert "競馬（重賞）" in titles and events.schedule(G, DAY).game in titles
    assert any(i.title in ("くじ", "ビンゴ") for i in items)
    horse = next(i for i in items if i.icon == "🏇")
    assert horse.start_min == 18 * 60 and horse.end_min == 20 * 60  # 申し込み18時、発走20時
    assert not [
        i
        for i in schedule.day_items(DAY, G, 9.0, raffle_open_hour=9, raffle_close_hour=21, horse_on=False)
        if i.icon == "🏇"
    ]


def test_schedule_command_embed_shows_today_tomorrow_and_strikes_finished(tmp_path, monkeypatch):
    now = [at(DAY, 20 * 60 + 30)]  # 競馬の発走（20時）のあと
    bot = make_bot(tmp_path, monkeypatch, now)
    cog = make_event_cog(bot)
    embed = cog.schedule_embed(G)
    text = embed.description or ""
    assert "今日（11/2）" in text and "明日（11/3）" in text
    horse_line = next(line for line in text.splitlines() if "🏇" in line)
    assert horse_line.startswith("~~")  # 今日の競馬は終わった
    tomorrow = text.split("明日（11/3）")[1]
    assert "🏇" in tomorrow and "~~" not in tomorrow


# ----------------------------- 1人あたりの合計上限 ----------------------------- #


def test_clamp_bonus_cuts_to_the_remaining_room():
    assert events.clamp_bonus(500, 0) == 500
    assert events.clamp_bonus(5000, events.USER_CAP - 1200) == 1200  # 残り枠に切り詰める
    assert events.clamp_bonus(5000, events.USER_CAP) == 0 and events.clamp_bonus(5000, events.USER_CAP + 100) == 0
    assert events.clamp_bonus(0, 0) == 0
    assert events.clamp_bonus(500, 100, user_cap=300) == 200


def test_event_keys_and_best_event_pick_the_adopted_one():
    ev = events.Event("スロット", 0, DAY)
    key = f"d:{DAY.isoformat()}"
    big = {"game": "スロット", "boost": 120, "starts": 1234.9}
    small = {"game": "スロット", "boost": 10, "starts": 99.0}
    assert events.best_event("スロット", None, None) == (0.0, "")
    assert events.best_event("スロット", ev, None) == (events.BOOST, key)
    assert events.best_event("スロット", None, big) == (1.2, "m:1234")
    assert events.best_event("スロット", ev, big) == (1.2, "m:1234")  # 大きいほうの特別イベントで数える
    assert events.best_event("スロット", ev, small) == (events.BOOST, key)
    assert events.best_event("スロット", ev, {**big, "boost": 20}) == (events.BOOST, key)  # 同じなら定例
    assert events.best_event("ルーレット", ev, big) == (0.0, "")


# 勝ち分200,000 の20% = 40,000 → 1回の上限 BONUS_CAP。合計上限 USER_CAP（BONUS_CAP の2回分）は2回目で使い切る
BIG_BET, BIG_PAYOUT = 100_000, 300_000


def _win(deps, eco, game, bet=BIG_BET, payout=BIG_PAYOUT):
    """bet を預けて payout で精算し、(コンテキスト, 損益) を返す。"""
    eid = eco.escrow.place_bet(1, bet, game)
    ctx = common.GameContext(deps, 1, eid, game, bet, G)
    return ctx, ctx.settle(payout)


def _user_cap_env(tmp_path, monkeypatch):
    ev = events.schedule(G, DAY)
    now = [at(DAY, ev.start_min + 1)]
    bot = make_bot(tmp_path, monkeypatch, now)
    deps = make_casino_deps(bot)
    eco = bot.repos.for_guild(G)
    eco.wallet.credit(1, 5_000_000, "テスト")
    return ev, now, bot, deps, eco


def test_user_total_never_exceeds_the_cap_across_many_wins(tmp_path, monkeypatch):
    ev, _now, _bot, deps, eco = _user_cap_env(tmp_path, monkeypatch)
    got = []
    for _ in range(5):
        ctx, net = _win(deps, eco, ev.game)
        got.append(ctx.event_bonus)
        assert net == 200_000 + ctx.event_bonus
    assert got == [events.BONUS_CAP, events.BONUS_CAP, 0, 0, 0] and sum(got) == events.USER_CAP


def test_capped_flag_marks_the_win_that_reaches_the_cap(tmp_path, monkeypatch):
    ev, _now, _bot, deps, eco = _user_cap_env(tmp_path, monkeypatch)
    flags = []
    ctx = None
    for _ in range(3):
        ctx, _ = _win(deps, eco, ev.game)
        flags.append((ctx.event_bonus, ctx.event_capped, ctx.event_user_cap))
    # 2回目でちょうど満額（まだ切り詰めはないが、これ以上は付かない）、3回目は付かない
    assert flags == [
        (events.BONUS_CAP, False, 0),
        (events.BONUS_CAP, True, events.USER_CAP),
        (0, True, events.USER_CAP),
    ]
    assert ctx is not None
    lines = common._event_lines(ctx)
    assert len(lines) == 1 and "付きませんでした" in lines[0] and "上限" in lines[0]


def test_partial_room_is_truncated_not_dropped(tmp_path, monkeypatch):
    ev, _now, _bot, deps, eco = _user_cap_env(tmp_path, monkeypatch)
    _win(deps, eco, ev.game, bet=1_000, payout=7_000)  # 勝ち分6,000の20% = 1,200 → 上限で +1,000
    _win(deps, eco, ev.game, bet=1_000, payout=4_000)  # 勝ち分3,000の20% = 600
    ctx, _ = _win(deps, eco, ev.game, bet=1_000, payout=7_000)  # 残りは 400 だけ
    assert ctx.event_bonus == 400 and ctx.event_capped
    lines = common._event_lines(ctx)
    assert "+400" in lines[0] and f"{events.USER_CAP:,}" in lines[0] and "上限" in lines[0]


def test_each_event_has_its_own_room(tmp_path, monkeypatch):
    ev, now, _bot, deps, eco = _user_cap_env(tmp_path, monkeypatch)
    for _ in range(3):
        _win(deps, eco, ev.game)
    assert _win(deps, eco, ev.game)[0].event_bonus == 0  # 今日の定例イベントは使い切り
    t = now[0].timestamp()
    eco.events.manual_event_start(ev.game, 50, t - 10, t + 600)  # 特別イベント(50%)は別枠
    assert _win(deps, eco, ev.game)[0].event_bonus == events.BONUS_CAP
    eco.events.manual_event_start(ev.game, 50, t - 5, t + 600)  # 開き直すと、また別のイベント
    assert _win(deps, eco, ev.game)[0].event_bonus == events.BONUS_CAP
    eco.events.manual_event_stop(t)
    next_day = DAY + datetime.timedelta(days=1)
    ev2 = events.schedule(G, next_day)  # 翌日の定例は別の日付のキー
    now[0] = at(next_day, ev2.start_min + 1)
    assert _win(deps, eco, ev2.game)[0].event_bonus == events.BONUS_CAP


def test_other_users_and_keys_have_their_own_room(tmp_path, monkeypatch):
    ev, _now, _bot, deps, eco = _user_cap_env(tmp_path, monkeypatch)
    for _ in range(3):
        _win(deps, eco, ev.game)
    assert eco.events.event_bonus_used(1, f"d:{DAY.isoformat()}") == events.USER_CAP
    assert eco.events.event_bonus_used(2, f"d:{DAY.isoformat()}") == 0
    assert eco.events.event_bonus_used(1, "d:2000-01-01") == 0


def test_duplicate_settle_does_not_add_to_the_used_total(tmp_path, monkeypatch):
    ev, _now, _bot, deps, eco = _user_cap_env(tmp_path, monkeypatch)
    eid = eco.escrow.place_bet(1, BIG_BET, ev.game)
    first = deps.casino.settle_game(G, 1, eid, ev.game, BIG_BET, BIG_PAYOUT)
    assert not first.duplicate and first.event_bonus == events.BONUS_CAP
    again = deps.casino.settle_game(G, 1, eid, ev.game, BIG_BET, BIG_PAYOUT)  # 同じ預かり金の二重精算
    assert again.duplicate
    assert eco.events.event_bonus_used(1, f"d:{DAY.isoformat()}") == events.BONUS_CAP


def test_failed_settle_does_not_add_to_the_used_total(tmp_path, monkeypatch):
    ev, _now, _bot, deps, eco = _user_cap_env(tmp_path, monkeypatch)
    eid = eco.escrow.place_bet(1, BIG_BET, ev.game)
    escrow_repo = deps.casino._escrow.for_guild(G)

    def boom(*_a, **_k):
        raise RuntimeError("精算失敗")

    monkeypatch.setattr(type(escrow_repo), "settle_with_penalty", boom)
    with pytest.raises(RuntimeError):
        deps.casino.settle_game(G, 1, eid, ev.game, BIG_BET, BIG_PAYOUT)
    assert eco.events.event_bonus_used(1, f"d:{DAY.isoformat()}") == 0


def test_used_total_survives_a_restart(tmp_path, monkeypatch):
    ev, now, _bot, deps, eco = _user_cap_env(tmp_path, monkeypatch)
    for _ in range(3):
        _win(deps, eco, ev.game)
    # 同じ DB を、新しい Bot（サービスのインスタンス）で開き直す
    bot2 = make_bot(tmp_path, monkeypatch, now)
    deps2 = make_casino_deps(bot2)
    eco2 = bot2.repos.for_guild(G)
    assert eco2.events.event_bonus_used(1, f"d:{DAY.isoformat()}") == events.USER_CAP
    ctx, net = _win(deps2, eco2, ev.game)
    assert ctx.event_bonus == 0 and net == 200_000 and ctx.event_capped


def test_old_event_rows_are_swept_when_recording(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db")).for_guild(G)
    day = 86400.0
    eco.events.event_bonus_add(1, "d:old", 100, 10 * day, events.KEEP_DAYS)
    eco.events.event_bonus_add(2, "d:recent", 100, 15 * day, events.KEEP_DAYS)
    eco.events.event_bonus_add(1, "d:now", 50, 18 * day, events.KEEP_DAYS)  # old は8日前 → 掃除、recent は3日前 → 残る
    assert eco.events.event_bonus_used(1, "d:old") == 0
    assert eco.events.event_bonus_used(2, "d:recent") == 100 and eco.events.event_bonus_used(1, "d:now") == 50
    eco.events.event_bonus_add(1, "d:now", 25, 18 * day + 1, events.KEEP_DAYS)  # 加算は積み上がる
    assert eco.events.event_bonus_used(1, "d:now") == 75
