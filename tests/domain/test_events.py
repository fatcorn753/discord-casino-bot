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
    alpha_red, beta_red = events.rates_for("ルーレット", "red")
    alpha_num, beta_num = events.rates_for("ルーレット", "number")
    c_pos_red, c_neg_red = events.caps_for("ルーレット", "red")
    c_pos_num, c_neg_num = events.caps_for("ルーレット", "number")
    assert alpha_red > alpha_num and beta_red > beta_num  # 2倍は一点より高率に補正される
    assert c_pos_num > c_pos_red * 10 and c_pos_num < int(events.BET_CAP * events.TAIL_CAP_MULT)
    assert c_neg_num < c_neg_red

    # 勝ち: b_eff = min(bet, BET_CAP) と相対テール上限でクリップ
    adj, w, loss_r, cap = events.event_adjustment("ルーレット", 100, 200, rtp_kind="red")
    assert adj == w == int(100 * alpha_red) and loss_r == 0 and cap == c_pos_red
    adj_big, w_big, _, _ = events.event_adjustment("ルーレット", 100_000, 200_000, rtp_kind="red")
    assert adj_big == w_big == int(events.BET_CAP * alpha_red) == c_pos_red

    # テール上限: パチンコの超高倍率は b_eff * TAIL_CAP_MULT で切り捨て
    adj_tail, w_tail, _, cap_tail = events.event_adjustment("パチンコ", 100, 100 * 100)
    assert adj_tail == w_tail == int(100 * events.TAIL_CAP_MULT)
    assert cap_tail == int(events.BET_CAP * events.TAIL_CAP_MULT)

    # 負け: 定率 β と b_eff で軽減
    adj_l, w_l, l_l, cap_l = events.event_adjustment("ルーレット", 100, 0, rtp_kind="red")
    assert adj_l == l_l == int(100 * beta_red) and w_l == 0 and cap_l == c_neg_red
    adj_l_big, _, l_l_big, _ = events.event_adjustment("ルーレット", 100_000, 0, rtp_kind="red")
    assert adj_l_big == l_l_big == int(events.BET_CAP * beta_red) == c_neg_red

    # 引き分け: 0
    assert events.event_adjustment("ルーレット", 1000, 1000, rtp_kind="red") == (0, 0, 0, 0)


def test_all_games_equalize_rtp_lift_under_tail_cap_and_converge_on_large_bets():
    """#449: 実分布ベース逆算により全ゲーム・全賭け種別で期待値増分が一致し、大口ベットは基礎 RTP へ収束する。"""
    from domain.games import roulette, rtplevel

    target_ev = events.EV_CAP_POS + events.EV_CAP_NEG
    cases: list[tuple[str, str | None]] = [("ルーレット", k) for k in roulette.BETS]
    cases.extend((g, None) for g in events.GAMES if g != "ルーレット")
    for game, kind in cases:
        dist = events.outcome_dist(game, kind)
        alpha, beta = events.rates_from_dist(dist)
        ev_pos = sum(p * min(alpha * r, events.TAIL_CAP_MULT) for p, r in dist if r > 0)
        ev_neg = sum(p * beta * (-r) for p, r in dist if r < 0)
        assert abs(ev_pos - events.RTP_BOOST_POS) < 1e-9, (game, kind)
        assert abs(ev_neg - events.RTP_BOOST_NEG) < 1e-9, (game, kind)

        # 大口ベット時（Lv3）の実効期待上乗せは EV_CAP_POS + EV_CAP_NEG 以下（整数丸め分で若干下回るのみ）
        big_bet = 100_000
        ev_big = 0.0
        for p, r in dist:
            payout = max(0, round(big_bet * (1.0 + r)))
            penalty = max(0, round(big_bet * (-1.0 - r)))
            bonus, _, _, _ = events.event_adjustment(game, big_bet, payout, penalty=penalty, rtp_kind=kind)
            ev_big += p * bonus
        assert ev_big <= target_ev + 1e-6
        assert ev_big >= target_ev - 2.0  # 1/p 誤差や端数切り捨て分のみ

        # 全 RTP レベル (Lv1〜6) で大口ベットの期待上乗せが有限の上界に収まる
        for level in rtplevel.LEVELS:
            factor = rtplevel.DEFAULT_RTP_POLICY.factor(game, level, kind)
            lv_max_ev = events.BET_CAP * (
                min(events.TAIL_CAP_MULT, events.RTP_BOOST_POS * max(1.0, factor)) + events.RTP_BOOST_NEG
            )
            ev_lv = 0.0
            for p, r in dist:
                base_payout = max(0, round(big_bet * (1.0 + r)))
                penalty = max(0, round(big_bet * (-1.0 - r)))
                adj_payout = rtplevel.DEFAULT_RTP_POLICY.adjust(game, level, big_bet, base_payout, kind)
                bonus, _, _, _ = events.event_adjustment(game, big_bet, adj_payout, penalty=penalty, rtp_kind=kind)
                ev_lv += p * bonus
            assert ev_lv <= lv_max_ev + 1.0

        # 標準レベル (Lv3) でハウスエッジ > 0 なら大口ベットで実質 RTP < 100% へ収束する
        base_rtp = sum(p * (1.0 + r) for p, r in dist)
        if base_rtp < 1.0:
            assert base_rtp + target_ev / big_bet < 1.0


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
    expect_ev, _, _, _ = events.event_adjustment(ev.game, 1000, 3000)
    for game, expect_bonus in ((ev.game, expect_ev), (other, 0)):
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
    alpha_slot, _ = events.rates_for("スロット")
    c_pos, _ = events.caps_for("スロット")
    assert events.event_adjustment("スロット", 100, 200, boost=0.2)[0] == 20
    assert events.event_adjustment("スロット", 1000, 100_000, boost=3.0)[0] == int(
        events.BET_CAP * events.TAIL_CAP_MULT
    )
    assert c_pos == int(events.BET_CAP * events.TAIL_CAP_MULT)
    ev = events.Event("スロット", 0, DAY)
    manual = {"game": "スロット", "boost": 300, "starts": 1.0}  # boost は「定例の何％か」
    assert events.best_boost("スロット", None, None) == 0
    assert events.best_boost("スロット", ev, None) == alpha_slot
    assert events.best_boost("スロット", None, manual) == pytest.approx(alpha_slot * 3)
    assert events.best_boost("スロット", ev, manual) == pytest.approx(alpha_slot * 3)  # 重ねず、大きいほう
    assert events.best_boost("スロット", ev, {"game": "スロット", "boost": 50, "starts": 2.0}) == alpha_slot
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
    eco.events.manual_event_start("スロット", 200, t - 10, t + 600)  # 定例の 2 倍
    alpha_slot, _ = events.rates_for("スロット")
    for game, expect in (("スロット", int(200 * alpha_slot * 2)), ("ルーレット", 0)):
        eid = eco.escrow.place_bet(1, 100, game)
        ctx = common.GameContext(deps, 1, eid, game, 100, G)
        net = ctx.settle(300)
        assert ctx.event_bonus == expect and net == 200 + expect  # 勝ち分200に定例の2倍（bet<=BET_CAP なので丸々付く）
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
    eco.events.manual_event_start(ev.game, 5, t - 10, t + 600)  # 定例より小さい特別イベント
    alpha_ev, _ = events.rates_for(ev.game)
    eid = eco.escrow.place_bet(1, 100, ev.game)
    ctx = common.GameContext(deps, 1, eid, ev.game, 100, G)
    expect = int(100 * alpha_ev)
    assert ctx.settle(200) == 100 + expect and ctx.event_bonus == expect  # 定例のほうだけ（5% とは重ねない）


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
    alpha_slot, _ = events.rates_for("スロット")
    ok, text = run(cog.start_manual(as_guild(guild), "スロット", 200, 45))
    assert ok and "45分" in text and "定例の200%" in text and "置き換え" not in text
    e = chan.sent[-1]["embed"]
    assert "特別イベント発生" in e.title and f"+{alpha_slot * 2:.1%}" in e.description
    assert "/カジノ スロット" in e.description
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
    alpha_slot, _ = events.rates_for("スロット")
    key = f"d:{DAY.isoformat()}"
    big = {"game": "スロット", "boost": 300, "starts": 1234.9}
    small = {"game": "スロット", "boost": 50, "starts": 99.0}
    alpha_big = alpha_slot * 3
    assert events.best_event("スロット", None, None) == (0.0, "")
    assert events.best_event("スロット", ev, None) == (alpha_slot, key)
    for sched in (None, ev):
        got, got_key = events.best_event("スロット", sched, big)
        assert got == pytest.approx(alpha_big) and got_key == "m:1234"  # 大きいほうの特別イベントで数える
    assert events.best_event("スロット", ev, small) == (alpha_slot, key)
    assert events.best_event("スロット", ev, {**big, "boost": 100}) == (alpha_slot, key)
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
    expect_win, _, _, _ = events.event_adjustment(ev.game, BIG_BET, BIG_PAYOUT)
    got = []
    ctx_win = None
    for _ in range(5):
        ctx_win, net = _settle(deps, eco, ev.game)
        got.append(ctx_win.event_bonus)
        assert net == 200_000 + expect_win
    assert got == [expect_win] * 5  # 5 回連続でも途中で打ち切られない
    assert ctx_win is not None
    win_lines = common._event_lines(ctx_win)
    assert len(win_lines) == 1 and "勝ち分ボーナス" in win_lines[0] and f"{expect_win:,}" in win_lines[0]

    # 負け時: 負け分軽減が掛かる
    ctx_loss, net_loss = _settle(deps, eco, ev.game, bet=10_000, payout=0)
    assert ctx_loss.event_bonus == c_neg and ctx_loss.event_loss_cut == c_neg and net_loss == -10_000 + c_neg
    loss_lines = common._event_lines(ctx_loss)
    assert len(loss_lines) == 1 and "負け分軽減" in loss_lines[0] and f"{c_neg:,}" in loss_lines[0]


def test_pachinko_multi_set_event_adjustment_matches_individual_sets(tmp_path, monkeypatch):
    """パチンコの連続投入ではセットごとにイベント補正が掛かり、1セットずつ回した合計と一致する。"""
    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko as pg

    ev = events.Event("パチンコ", 0, DAY)
    monkeypatch.setattr(events, "active", lambda guild_id, now: ev)
    now = [at(DAY, 60)]
    bot = make_bot(tmp_path, monkeypatch, now)
    deps = make_casino_deps(bot)
    eco = bot.repos.for_guild(G)
    eco.wallet.credit(1, 100_000, "テスト")

    hit = pg.SpinInfo("", "", True, (30,), 0.1)
    miss = pg.SpinInfo("", "", False, (), 0.01)
    results = [
        pg.SetResult(3, (hit, miss), 30),
        pg.SetResult(3, (miss, miss), 0),
        pg.SetResult(3, (miss, miss), 0),
    ]
    per_bet = 500
    eid = eco.escrow.place_bet(1, per_bet * len(results), "パチンコ")
    ctx = common.GameContext(deps, 1, eid, "パチンコ", per_bet * len(results), G)
    raw = [per_bet * r.mult for r in results]
    net = ctx.settle(sum(raw), event_payouts=tuple((per_bet, p) for p in raw))

    expected_per_set = [events.event_adjustment("パチンコ", per_bet, p) for p in raw]
    expect_win = sum(x[1] for x in expected_per_set)
    expect_loss = sum(x[2] for x in expected_per_set)
    assert ctx.event_bonus == expect_win + expect_loss
    assert ctx.event_loss_cut == expect_loss
    assert net == sum(raw) - per_bet * len(results) + expect_win + expect_loss
    lines = common._event_lines(ctx)
    assert len(lines) == 2 and "勝ち分ボーナス" in lines[0] and "負け分軽減" in lines[1]
    assert play_pa.TITLE  # import sanity


def test_exact_game_distributions_match_analytical_properties():
    from domain.games import blackjack, chinchiro

    cc = chinchiro.return_distribution(include_penalty=True)
    assert abs(sum(cc.values()) - 1.0) < 1e-12
    assert abs(sum(r * p for r, p in cc.items()) - (-0.015625)) < 1e-9

    bj = blackjack.return_distribution()
    assert abs(sum(bj.values()) - 1.0) < 1e-12
    assert set(bj) == {-1.0, 0.0, 1.0, 1.5}


def test_chinchiro_penalty_is_included_in_event_loss_cut(tmp_path, monkeypatch):
    """チンチロの倍払い（penalty）も負け軽減対象となり、純損失・借金増加が抑えられる。"""
    ev = events.Event("チンチロ", 0, DAY)
    monkeypatch.setattr(events, "active", lambda guild_id, now: ev)
    now = [at(DAY, 60)]
    bot = make_bot(tmp_path, monkeypatch, now)
    deps = make_casino_deps(bot)
    eco = bot.repos.for_guild(G)
    eco.wallet.credit(1, 5_000, "テスト")

    _, beta_cc = events.rates_for("チンチロ")
    _, c_neg_cc = events.caps_for("チンチロ")
    bet, penalty = 100, 900  # 10倍負け（ピンゾロ対ヒフミ）
    eid = eco.escrow.place_bet(1, bet, "チンチロ")
    ctx = common.GameContext(deps, 1, eid, "チンチロ", bet, G)
    net = ctx.settle(0, penalty=penalty)
    expected_refund = int((bet + penalty) * beta_cc)
    assert ctx.event_bonus == expected_refund and ctx.event_loss_cut == expected_refund
    assert ctx.event_cap == c_neg_cc
    assert net == -(bet + penalty) + expected_refund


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
