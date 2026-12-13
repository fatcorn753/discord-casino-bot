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


def test_distribution_caps_and_adjustment_on_win_loss_and_push():
    c_pos_red, c_neg_red = events.caps_for("ルーレット", "red")
    c_pos_num, c_neg_num = events.caps_for("ルーレット", "number")
    assert c_pos_red == int(events.EV_CAP_POS / (18 / 37))
    assert c_neg_red == int(events.EV_CAP_NEG / (19 / 37))
    assert c_pos_num > c_pos_red * 10  # 単点 36 倍は赤黒より 1 回勝ち上限が大幅に大きい
    assert c_neg_num < c_neg_red

    # 勝ち: 定率 boost で増幅し C_+ でクリップ
    adj, w, loss_r, cap = events.event_adjustment("ルーレット", 100, 200, rtp_kind="red")
    assert adj == w == 20 and loss_r == 0 and cap == c_pos_red
    adj_big, w_big, _, _ = events.event_adjustment("ルーレット", 100_000, 200_000, rtp_kind="red")
    assert adj_big == w_big == c_pos_red

    # 負け: 定率 loss_cut で軽減し C_- でクリップ
    adj_l, w_l, l_l, cap_l = events.event_adjustment("ルーレット", 100, 0, rtp_kind="red")
    assert adj_l == l_l == 10 and w_l == 0 and cap_l == c_neg_red
    adj_l_big, _, l_l_big, _ = events.event_adjustment("ルーレット", 100_000, 0, rtp_kind="red")
    assert adj_l_big == l_l_big == c_neg_red

    # 引き分け: 0
    assert events.event_adjustment("ルーレット", 1000, 1000, rtp_kind="red") == (0, 0, 0, 0)


def test_all_games_and_rtp_levels_respect_ev_cap_and_large_bet_converges_below_100pct():
    """#337 完了条件: 全対象ゲーム・全賭け種別・全 RTP レベル(Lv1〜6)で最大期待上乗せ <= E_+ + E_-。"""
    from domain.games import roulette, rtplevel

    max_ev = events.EV_CAP_POS + events.EV_CAP_NEG
    cases: list[tuple[str, str | None]] = [("ルーレット", k) for k in roulette.BETS]
    cases.extend((g, None) for g in events.GAMES if g != "ルーレット")
    for game, kind in cases:
        dist = events.outcome_dist(game, kind)
        c_pos, c_neg = events.caps_from_dist(dist)
        p_pos = sum(p for p, r in dist if r > 0)
        p_neg = sum(p for p, r in dist if r < 0)
        assert p_pos * c_pos <= events.EV_CAP_POS + 1e-9
        assert p_neg * c_neg <= events.EV_CAP_NEG + 1e-9
        assert p_pos * c_pos + p_neg * c_neg <= max_ev + 1e-9

        # 全 RTP レベル (Lv1〜6) で大口ベット時の 1 回期待上乗せ <= E_+ + E_-
        for level in rtplevel.LEVELS:
            big_bet = 100_000
            ev_add = 0.0
            for p, r in dist:
                base_payout = max(0, round(big_bet * (1.0 + r)))
                adj_payout = rtplevel.DEFAULT_RTP_POLICY.adjust(game, level, big_bet, base_payout, kind)
                bonus, _, _, _ = events.event_adjustment(game, big_bet, adj_payout, rtp_kind=kind)
                ev_add += p * bonus
            assert ev_add <= max_ev + 1e-6

        # 標準レベル (Lv3) はハウスエッジ > 0 のため、大口ベットで実質 RTP < 100% へ収束する
        base_rtp, _ = rtplevel.PROFILES[game](kind)
        if base_rtp < 1.0:
            big_bet = 100_000
            assert base_rtp + max_ev / big_bet < 1.0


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
    c_pos, _ = events.caps_for(ev.game)
    for game, expect_bonus in ((ev.game, min(400, c_pos)), (other, 0)):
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


def test_event_adjustment_takes_a_custom_boost_and_best_boost_never_stacks():
    c_pos, _ = events.caps_for("スロット")
    assert events.event_adjustment("スロット", 100, 200, boost=0.2)[0] == min(20, c_pos)
    assert events.event_adjustment("スロット", 1000, 100_000, boost=3.0)[0] == c_pos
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
    c_pos_slot, _ = events.caps_for("スロット")
    for game, expect in (("スロット", min(200, c_pos_slot)), ("ルーレット", 0)):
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
    eid = eco.escrow.place_bet(1, 100, ev.game)
    ctx = common.GameContext(deps, 1, eid, ev.game, 100, G)
    assert ctx.settle(200) == 100 + 20 and ctx.event_bonus == 20  # 20% のほうだけ（10% とは重ねない）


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
    assert "特別イベント発生" in e.title and "+80%" in e.description and "/カジノ スロット" in e.description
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


# ----------------------------- 分布由来 1 回上限と user_cap 撤廃（#337） ----------------------------- #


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


BIG_BET, BIG_PAYOUT = 100_000, 300_000


def _settle(deps, eco, game, bet=BIG_BET, payout=BIG_PAYOUT, rtp_kind=None):
    """bet を預けて payout で精算し、(コンテキスト, 損益) を返す。"""
    eid = eco.escrow.place_bet(1, bet, game)
    ctx = common.GameContext(deps, 1, eid, game, bet, G)
    return ctx, ctx.settle(payout, rtp_kind=rtp_kind)


def _event_env(tmp_path, monkeypatch):
    ev = events.schedule(G, DAY)
    now = [at(DAY, ev.start_min + 1)]
    bot = make_bot(tmp_path, monkeypatch, now)
    deps = make_casino_deps(bot)
    eco = bot.repos.for_guild(G)
    eco.wallet.credit(1, 5_000_000, "テスト")
    return ev, now, bot, deps, eco


def test_no_user_cap_cutoff_and_both_win_and_loss_adjustments_apply(tmp_path, monkeypatch):
    """#337: user_cap 打ち切りはなく、毎回分布由来の 1 回上限で勝ち増幅・負け軽減が掛かる。"""
    ev, _now, _bot, deps, eco = _event_env(tmp_path, monkeypatch)
    c_pos, c_neg = events.caps_for(ev.game)
    got = []
    ctx_win = None
    for _ in range(5):
        ctx_win, net = _settle(deps, eco, ev.game)
        got.append(ctx_win.event_bonus)
        assert net == 200_000 + c_pos
    assert got == [c_pos] * 5  # 5 回連続でも途中で打ち切られない
    assert ctx_win is not None
    win_lines = common._event_lines(ctx_win)
    assert len(win_lines) == 1 and "勝ち分ボーナス" in win_lines[0] and f"{c_pos:,}" in win_lines[0]

    # 負け時: 負け分軽減が掛かる
    ctx_loss, net_loss = _settle(deps, eco, ev.game, bet=10_000, payout=0)
    assert ctx_loss.event_bonus == c_neg and ctx_loss.event_loss_cut == c_neg and net_loss == -10_000 + c_neg
    loss_lines = common._event_lines(ctx_loss)
    assert len(loss_lines) == 1 and "負け分軽減" in loss_lines[0] and f"{c_neg:,}" in loss_lines[0]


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
