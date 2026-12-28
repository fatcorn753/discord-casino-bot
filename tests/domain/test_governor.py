"""からくりの調速機（domain/governor.py・services/governor.py）。段の決め方と、利息・生活費・還元率への効き方。"""

import asyncio
import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from cogs.help.cog import page_embed
from cogs.karakuri.cog import KarakuriCog
from domain import governor, karakuri, weekly
from domain.games import rtplevel
from domain.governor import Decision
from domain.karakuri import WeekRecord
from domain.ports.clock import IClock
from infra.db.repositories import open_repositories
from services.economy import EconomyService
from services.governor import GovernorService
from services.karakuri import KarakuriService
from tests.fakes import must

pytestmark = pytest.mark.real_scope

G, A, OWNER = 10, 1, 99
TZ = datetime.timezone(datetime.timedelta(hours=9))
MON = datetime.datetime(2026, 11, 30, 0, 5, tzinfo=TZ)
WEEK = datetime.timedelta(days=7)
HOT = 0.15  # 目標（3% ± 3%）を大きく超える増え方


class Clock(IClock):
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at

    def today(self):
        return self.at.date()

    def offset_hours(self):
        return 9.0


def rec(growth, players=4, plays=400, week="2026-11-23", supply=1_000_000):
    s = round(supply * growth)
    return WeekRecord(week, supply, supply + s, s, s, 0, 0, players, plays)


# ----------------------------- 段の決め方 ----------------------------- #
@pytest.mark.parametrize(
    ("records", "current", "settled", "cooling", "want"),
    [
        ([rec(HOT)] * 4, 0, True, False, (1, governor.TIGHTEN)),
        ([rec(-0.05)] * 4, 0, True, False, (-1, governor.LOOSEN)),
        ([rec(-0.05)] * 4, 2, True, False, (1, governor.LOOSEN)),
        ([rec(0.05)] * 4, 1, True, False, (1, governor.ON_TARGET)),
        ([rec(-1.2), rec(HOT), rec(HOT)], 0, True, False, (1, governor.TIGHTEN)),  # 1 週だけの大きな買い物
        ([rec(HOT)] * 2, 0, True, False, (0, governor.FEW_WEEKS)),
        ([rec(HOT, plays=9)] * 4, 0, True, False, (0, governor.FEW_WEEKS)),
        ([rec(HOT, supply=5_000)] * 4, 0, True, False, (0, governor.FEW_WEEKS)),
        ([rec(0.9)] * 4, 0, True, False, (0, governor.ABNORMAL)),
        ([rec(HOT)] * 4, 1, False, False, (1, governor.SETTLING)),
        ([rec(HOT)] * 4, 0, True, True, (0, governor.COOLDOWN)),
        ([rec(HOT)] * 4, governor.TIGHTEST, True, False, (governor.TIGHTEST, governor.AT_LIMIT)),
        ([rec(-0.05)] * 4, governor.LOOSEST, True, False, (governor.LOOSEST, governor.AT_LIMIT)),
        # 人か回数が減ったら、増えすぎでも引き締めず、引き締めていた分は戻す（効き目を待たない）
        ([rec(HOT, players=2), *[rec(HOT)] * 3], 0, True, False, (0, governor.SHRINK_HOLD)),
        ([rec(HOT, plays=200), *[rec(HOT)] * 3], 2, False, False, (1, governor.SHRINK_BACK)),
        ([rec(HOT, players=3), *[rec(HOT)] * 3], 0, True, False, (1, governor.TIGHTEN)),  # 4人→3人は、ふだんの揺れ
    ],
)
def test_decide(records, current, settled, cooling, want):
    assert governor.decide(records, current, settled, cooling)[:2] == want


def test_every_game_moves_by_the_same_width_and_never_above_the_owner():
    base = dict.fromkeys(rtplevel.GAMES, 3)
    for step, level in governor.LEVELS.items():
        assert set(governor.shifted(base, step).values()) == {3 + level.rtp}
        assert level.rtp <= 0
    assert set(governor.shifted(dict.fromkeys(base, 1), governor.TIGHTEST).values()) == {1}  # 下限より下げない
    # 還元率は最後の手段
    assert [s for s, level in governor.LEVELS.items() if level.rtp] == [governor.TIGHTEST]


# ----------------------------- 予告・適用・停止 ----------------------------- #
NO_PROMO: Any = SimpleNamespace(plan_week=lambda _g: None)  # 呼び込みなどは tests/domain/test_promo.py で確かめる


@pytest.fixture
def world(tmp_path):
    clock = Clock(MON)
    eco = open_repositories(str(tmp_path / "t.db"), strict=True, clock=clock)
    eco.db.conn.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 0, 0)", (G, A))
    svc = KarakuriService(eco.karakuri, eco.rtp, clock)
    gov = GovernorService(eco.karakuri, eco.rtp, eco.guild, svc, clock)
    dms, posts = [], []
    channel = SimpleNamespace(
        id=5, permissions_for=lambda _m: SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
    )

    async def send(**kw):
        posts.append(kw)

    async def dm(**kw):
        dms.append(kw["embed"])

    channel.send = send
    guild = SimpleNamespace(id=G, name="友達鯖", me=None, system_channel=channel, get_channel=lambda _i: None)
    bot: Any = SimpleNamespace(guilds=[guild], get_user=lambda _i: SimpleNamespace(send=dm))
    cog = KarakuriCog(bot, {"owner_ids": [OWNER], "allowed_guild_ids": [G]}, svc, gov, NO_PROMO, eco.guild)
    yield SimpleNamespace(eco=eco, clock=clock, svc=svc, gov=gov, cog=cog, dms=dms, posts=posts, guild=guild)
    eco.close()


def close_as(world, growth=HOT, **kw):
    """いまの時点で終わった週を、決まった増え方で締めたことにする。"""
    repo = world.eco.karakuri.for_guild(G)
    day = weekly.week_start(world.clock.today())
    for back in range(1, 6):  # すでにある週は、そのまま残る
        repo.add_week(rec(growth, week=(day - back * WEEK).isoformat(), **kw))


def tick(world, growth=HOT, **kw):
    close_as(world, growth, **kw)
    asyncio.run(world.cog.run_once())


def notices(world):
    return [p["embed"] for p in world.posts if "調整" in p["embed"].title]


def go_live(world):
    """お試しを決まった回数すませて、本番にする。"""
    for _ in range(governor.TRIAL_WEEKS):
        tick(world)
        world.clock.at += WEEK
    assert world.gov.set_live(G, True) == 0


def test_trial_only_tells_the_owner(world):
    tick(world)
    assert "お試し中" in world.dms[-1].title and "100% → **80%**" in world.dms[-1].description
    count = len(world.dms)
    tick(world)
    assert len(world.dms) == count  # 同じ週に 2 度決めない
    assert world.gov.set_live(G, True) == governor.TRIAL_WEEKS - 1  # まだ本番にできない
    world.clock.at += WEEK
    assert world.eco.karakuri.for_guild(G).effective_level(world.clock.now_ts()).interest == 1
    tick(world)
    assert notices(world) == [] and world.gov.view(G) is None
    assert world.gov.set_live(G, True) == 0


def test_live_change_is_announced_and_starts_next_monday(world):
    go_live(world)
    repo = world.eco.karakuri.for_guild(G)
    tick(world)
    assert len(notices(world)) == 1 and "80%" in notices(world)[0].description
    view = must(world.gov.view(G))
    assert view.level.interest == 1 and must(view.next_level).interest == 0.8
    text = page_embed("odds", adjust=view).fields[-1].value
    assert "全員同じ" in must(text) and "80%" in must(text)

    monday = datetime.datetime.combine(world.clock.today() + WEEK, datetime.time(), TZ)
    assert repo.effective_level(monday.timestamp() - 1).interest == 1
    assert repo.effective_level(monday.timestamp()).interest == 0.8

    world.clock.at += WEEK
    tick(world)  # 変えた週がまだ終わっていないので、続けては動かさない
    assert repo.decisions(1)[0].reason == governor.SETTLING
    world.clock.at += WEEK
    tick(world)
    assert repo.decisions(1)[0].step == 2


def test_no_change_without_a_notice(world):
    go_live(world)
    world.guild.system_channel = None
    tick(world)
    latest = world.eco.karakuri.for_guild(G).decisions(1)[0]
    assert (latest.step, latest.proposed, latest.reason) == (0, 1, governor.NO_NOTICE)


def test_too_late_in_the_week_to_give_notice(world):
    world.clock.at = MON + datetime.timedelta(days=4)
    close_as(world)
    assert world.gov.plan(G) is None


def tighten(world, step):
    world.eco.karakuri.for_guild(G).set_governor_live(True)
    start = datetime.datetime.combine(MON.date() - WEEK, datetime.time(), TZ).timestamp()
    world.eco.karakuri.for_guild(G).add_decision(Decision(start, step, step, True, governor.TIGHTEN, HOT))


def test_players_leaving_brings_it_back_and_then_waits(world):
    tighten(world, 2)
    repo = world.eco.karakuri.for_guild(G)
    repo.add_week(rec(HOT, players=1, plays=50, week="2026-11-23"))
    tick(world)
    assert (repo.decisions(1)[0].step, repo.decisions(1)[0].reason) == (1, governor.SHRINK_BACK)
    assert "ゆるめ" in notices(world)[0].description
    world.clock.at += WEEK
    world.clock.at += WEEK
    tick(world)
    assert repo.decisions(1)[0].reason == governor.COOLDOWN


def test_levels_reach_interest_living_cost_and_games(world):
    eco, now = world.eco, world.clock.now_ts()
    bank, rtp = eco.bank.for_guild(G), eco.rtp.for_guild(G)
    rtp.rtp_level_set("スロット", 5)
    eco.db.conn.execute("UPDATE accounts SET balance=1000000")
    eco.db.conn.execute(
        "INSERT INTO user_daily (guild_id, user_id, streak, last_daily) VALUES (?, ?, 1, ?)",
        (G, A, world.clock.today().isoformat()),
    )
    economy = EconomyService(
        eco.wallet, eco.notices, eco.earnings, eco.records, world.clock, eco.shop, eco.crypto, eco.bonds, eco.assets,
        eco.company, eco.karakuri,
    )  # fmt: skip
    usual = bank.trust_rate_per_day_for(G, now)
    tighten(world, governor.TIGHTEST)
    level = governor.LEVELS[governor.TIGHTEST]
    assert bank.trust_rate_per_day_for(G, now) == pytest.approx(usual * level.interest)
    assert (rtp.rtp_level_get("スロット"), rtp.rtp_level_get("パチンコ")) == (4, 2)
    assert rtp.rtp_levels()["スロット"] == 4 and rtp.rtp_base_levels()["スロット"] == 5
    paid = economy.collect_living_costs(G, world.clock.today(), 30_000, 0.005)[A]
    assert paid == int(0.005 * level.living * 10**12 / 1_030_000)


def test_stop_switch_restores_now_and_does_not_come_back(world):
    tighten(world, governor.TIGHTEST)
    repo, rtp = world.eco.karakuri.for_guild(G), world.eco.rtp.for_guild(G)
    world.eco.guild.set_feature(G, karakuri.FEATURE, False)
    assert set(rtp.rtp_levels().values()) == {3} and world.gov.view(G) is None
    assert world.gov.reset(G)
    world.eco.guild.set_feature(G, karakuri.FEATURE, True)
    assert set(rtp.rtp_levels().values()) == {3} and repo.effective_level(world.clock.now_ts()).interest == 1
    assert not world.gov.reset(G)


def test_reset_also_cancels_an_announced_change(world):
    go_live(world)
    tick(world)
    assert world.gov.set_live(G, False) == 0
    assert world.eco.karakuri.for_guild(G).recorded_step(world.clock.now_ts() + 30 * 86400) == 0


def test_last_week_is_measured_with_the_levels_of_that_week(world):
    """月曜 0 時に段が変わったあとで締めても、先週の理論値は先週のレベルで出す。"""
    during = (MON - datetime.timedelta(days=3)).timestamp()
    world.eco.db.conn.execute(
        "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) "
        "VALUES (?, ?, -100000, 0, '賭け:スロット', ?, 'game_bet')",
        (G, A, during),
    )
    start = datetime.datetime.combine(MON.date(), datetime.time(), TZ).timestamp()
    world.eco.karakuri.for_guild(G).add_decision(Decision(start, 3, 3, True, governor.TIGHTEN, HOT))
    assert world.eco.rtp.for_guild(G).rtp_levels()["スロット"] == 2
    _, reports = world.svc.close_weeks(G)
    assert reports[-1].measure.games[0].expected == karakuri.expected_net("スロット", 3, 100_000)


def test_missing_weeks_are_filled_from_the_ledger(world):
    for days in (24, 10, 3):
        world.eco.db.conn.execute(
            "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) "
            "VALUES (?, ?, 100, 0, '', ?, 'daily')",
            (G, A, (MON - datetime.timedelta(days=days)).timestamp()),
        )
    # 24 日前は、その週の途中から記録が始まるので数えない
    assert [r.week for r in world.svc.recent_weeks(G, 4)] == ["2026-11-23", "2026-11-16", "2026-11-09"]
