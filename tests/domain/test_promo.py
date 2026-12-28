"""からくりの呼び込み・お題・店番（domain/promo.py・services/promo.py）。"""

import asyncio
import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from cogs.event.cog import EventCog
from cogs.karakuri.cog import KarakuriCog
from cogs.karakuri.promo_embeds import week_embed
from cogs.shop.embeds import TABS, catalog_embed
from domain import events, features, karakuri, missions, promo, shop, teiai, weekly
from domain.promo import Promo
from infra.db.repositories import open_repositories
from services.container import build_services
from services.promo import WeekPlan
from tests.domain.test_karakuri import MON, Clock
from tests.fakes import must

pytestmark = [pytest.mark.real_scope, pytest.mark.real_missions]

G, OTHER, A, B = 10, 20, 1, 2
WEEK = datetime.timedelta(days=7)
DAY = datetime.timedelta(days=1)


# ----------------------------- 決め方 ----------------------------- #
def test_event_hour_is_the_busiest_and_never_overlaps_the_daily_event():
    for i in range(300):
        day = MON.date() + datetime.timedelta(days=i)
        daily = events.schedule(G, day)
        hour = must(promo.event_hour({20: 9, 21: 9, 3: 99}, day, G))
        assert hour in promo.EVENT_HOURS
        assert hour * 60 + promo.EVENT_MINUTES <= daily.start_min or daily.end_min <= hour * 60
        if daily.end_min <= 21 * 60:
            assert hour == 21


def test_event_game_is_the_least_played_but_not_twice_in_a_row():
    plays = {"スロット": 9, "ルーレット": 8, "ブラックジャック": 7, "パチンコ": 2, "チンチロ": 1, "黒服狙撃": 0}
    assert promo.event_game(plays, (), None, "w") == "チンチロ"
    assert promo.event_game(plays, (), "チンチロ", "w") == "パチンコ"
    assert promo.event_game(plays, {"パチンコ"}, "チンチロ", "w") == "ブラックジャック"
    assert promo.event_game(plays, set(events.GAMES) - {"チンチロ"}, "チンチロ", "w") == "チンチロ"
    assert promo.event_game(plays, set(events.GAMES), None, "w") is None


def test_mission_weights_favour_neglected_solo_games():
    w = promo.mission_weights({"スロット": 100, "ルーレット": 50, "黒札": 0}, {"チンチロ"})
    assert w["スロット"] == promo.EVEN and w["パチンコ"] == promo.MISSION_MAX_WEIGHT
    assert w["スロット"] < w["ルーレット"] < w["パチンコ"]
    assert not {*missions.HUMAN_ONLY, "チンチロ"} & set(w)
    assert promo.mission_weights({}, ()) == {}


def test_weighted_missions_appear_more_and_keep_the_daily_total():
    weights = {"パチンコ": 300, "スロット": 100}
    seen = {"plain": 0, "weighted": 0}
    for i in range(400):
        day = MON.date() + datetime.timedelta(days=i)
        plain, weighted = missions.today_missions(day), missions.today_missions(day, weights)
        assert weighted == missions.today_missions(day, weights)
        assert [m.reward for m in weighted] == [m.reward for m in plain]
        games = [m.game for m in weighted if m.game]
        assert len(set(games)) == 3 and len(missions.HUMAN_ONLY.intersection(games)) <= 1
        seen["plain"] += any(m.game == "パチンコ" for m in plain)
        seen["weighted"] += "パチンコ" in games
    assert seen["weighted"] > seen["plain"] * 1.4


def test_sales_are_deeper_for_longer_unsold_and_of_distinct_kinds():
    idle = {i.id: 5.0 for k in promo.SALE_KINDS for i in shop.of_kind(k)}
    idle["title_rookie"] = 9.0
    picked = promo.pick_sales(idle, "w")
    assert next(iter(picked)) == "title_rookie" and picked["title_rookie"] == 30
    assert len(picked) == len({shop.BY_ID[i].kind for i in picked}) == promo.SALE_ITEMS
    assert promo.pick_sales(dict.fromkeys(idle, 3.9), "w") == {}  # 最近売れた品は安くしない
    assert picked == promo.pick_sales(idle, "w")


def test_buying_on_sale_and_going_bankrupt_never_pays():
    deepest = max(promo.SALE_STEPS.values())
    for kind in promo.SALE_KINDS:
        for item in shop.of_kind(kind):
            assert promo.sale_price(item.price, deepest) > item.price * teiai.SEIZE_RATE


# ----------------------------- 週の計画 ----------------------------- #
@pytest.fixture
def world(tmp_path):
    clock = Clock(MON)
    eco = open_repositories(str(tmp_path / "t.db"), strict=True, clock=clock)
    sessions: Any = SimpleNamespace()
    svc = build_services({}, eco, sessions, clock)
    posts: list[Any] = []

    async def send(**kw):
        posts.append(kw["embed"])

    channel = SimpleNamespace(
        id=5,
        send=send,
        permissions_for=lambda _m: SimpleNamespace(view_channel=True, send_messages=True, embed_links=True),
    )
    guild: Any = SimpleNamespace(id=G, name="友達鯖", me=None, system_channel=channel, get_channel=lambda _i: None)
    bot: Any = SimpleNamespace(guilds=[guild], get_user=lambda _i: None)
    config = {"owner_ids": [], "allowed_guild_ids": [G]}
    yield SimpleNamespace(
        eco=eco,
        clock=clock,
        svc=svc,
        posts=posts,
        guild=guild,
        repo=eco.karakuri.for_guild(G),
        karakuri=KarakuriCog(bot, config, svc.karakuri, svc.governor, svc.promo, eco.guild),
        event=EventCog(bot, config, svc.event, eco.guild, clock, svc.promo),
    )
    eco.close()


def write(world, uid, delta, kind, at, reason="", n=1):
    c = world.eco.db.conn
    c.execute("INSERT OR IGNORE INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 0, 0)", (G, uid))
    c.execute("UPDATE accounts SET balance=balance+? WHERE guild_id=? AND user_id=?", (delta * n, G, uid))
    c.executemany(
        "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) VALUES (?, ?, ?, 0, ?, ?, ?)",
        [(G, uid, delta, reason, at.timestamp(), kind)] * n,
    )
    c.commit()


def seed(world, last_week=5):
    """9 週前から記録があり、直近 4 週はスロットばかり。先週だけ last_week 回。"""
    write(world, A, 100_000, "daily", MON - 9 * WEEK)
    for back in range(1, 5):
        at = (MON - back * WEEK).replace(hour=20) + DAY
        write(world, A, -10, "game_bet", at, "賭け:スロット", last_week if back == 1 else 40)


def by_kind(world, kind):
    week = weekly.week_id(world.clock.today())
    return [p for p in world.repo.promos(week) if p.kind == kind]


def test_plan_is_made_once_a_week_and_announced(world):
    seed(world)
    asyncio.run(world.karakuri.run_once())
    asyncio.run(world.karakuri.run_once())
    notes = [e for e in world.posts if "おたのしみ" in e.title]
    assert len(notes) == 1 and [f.name[0] for f in notes[0].fields] == ["🔥", "🏷", "🎯"]
    (event,) = by_kind(world, promo.EVENT)
    start = datetime.datetime.fromtimestamp(event.starts, MON.tzinfo)
    assert start.weekday() == promo.EVENT_WEEKDAY and start.hour in promo.EVENT_HOURS and event.target != "スロット"
    world.clock.at += WEEK
    asyncio.run(world.karakuri.run_once())
    first, second = {s.target for s in world.repo.promos("2026-11-02")}, {s.target for s in by_kind(world, promo.SALE)}
    assert second and not first & second  # 同じ品は続けて出さない


def test_no_event_while_people_keep_playing(world):
    seed(world, last_week=40)
    plan = must(world.svc.promo.plan_week(G))
    assert plan.event is None and plan.sales and plan.missions


def test_tightening_week_brings_an_event(world):
    seed(world, last_week=40)
    world.eco.db.conn.execute(
        "INSERT INTO karakuri_steps VALUES (?, ?, 1, 1, 1, 'tighten', 0.2)", (G, MON.replace(minute=0).timestamp())
    )
    assert must(world.svc.promo.plan_week(G)).event is not None


def test_unused_guild_gets_nothing(world):
    assert must(world.svc.promo.plan_week(OTHER)).empty
    assert world.svc.promo.plan_week(OTHER) is None


def test_missions_do_not_change_during_the_day_and_never_have_a_gap(world):
    seed(world)
    records = world.eco.records.for_guild(G)
    today = MON.date()
    shown = lambda day: [m for m, _, _ in records.mission_status(A, day)]  # noqa: E731
    before = shown(today)
    world.svc.promo.plan_week(G)
    assert shown(today) == before == missions.today_missions(today)
    weights = {p.target: p.value for p in by_kind(world, promo.MISSION)}
    for i in range(1, 8):  # 次の月曜まで
        assert shown(today + i * DAY) == missions.today_missions(today + i * DAY, weights)
    assert shown(today + 8 * DAY) == missions.today_missions(today + 8 * DAY)
    world.eco.guild.set_feature(G, karakuri.FEATURE, False)
    assert shown(today + DAY) == missions.today_missions(today + DAY)


def test_sale_price_is_shown_charged_and_ends(world):
    seed(world)
    world.svc.promo.plan_week(G)
    write(world, B, 100_000_000, "daily", MON)
    sale = by_kind(world, promo.SALE)[0]
    item, svc = shop.BY_ID[sale.target], world.svc.shop
    price = promo.sale_price(item.price, sale.value)
    pre = svc.precheck_buy(G, B, item, 1)
    assert pre.ok and pre.price == pre.total == price < item.price
    snap = svc.catalog_snapshot(G, B, "home", [])
    text = "\n".join(str(f.value) for f in catalog_embed({}, 0, sales=snap["sales"]).fields)
    assert shop.label(item) in text and f"~~{item.price:,}~~ → **{price:,}**" in text
    tab = next(t for t, (_n, kinds) in TABS.items() if item.kind in kinds)
    text = "\n".join(str(f.value) for f in catalog_embed({}, 0, tab, sales=snap["sales"]).fields)
    assert f"{price:,}`" in text and f"定価 {item.price:,}" in text
    balance = svc.peek_balance(G, B)
    assert svc.purchase(G, B, item, 1, pre.price).ok and svc.peek_balance(G, B) == balance - price
    assert svc.sales(OTHER) == {}

    world.eco.guild.set_feature(G, karakuri.FEATURE, False)
    assert svc.sales(G) == {}
    world.eco.guild.set_feature(G, karakuri.FEATURE, True)
    world.clock.at = MON.replace(minute=0) + WEEK
    assert svc.sales(G) == {}
    assert sale.target not in {s.target for s in must(world.svc.promo.plan_week(G)).sales}  # 買われたばかり


def open_time(world):
    seed(world)
    world.svc.promo.plan_week(G)
    (event,) = by_kind(world, promo.EVENT)
    return event, datetime.datetime.fromtimestamp(event.starts, MON.tzinfo)


def specials(world, word="特別イベント発生"):
    return [e for e in world.posts if word in e.title]


def test_event_opens_once_on_time_and_ends(world):
    event, start = open_time(world)
    world.clock.at = start - datetime.timedelta(minutes=1)
    assert "今週の特別イベント" in must(world.event.schedule_embed(G).description)
    asyncio.run(world.event.run_once())
    assert specials(world) == []
    for minute in (0, 1, 30):
        world.clock.at = start + datetime.timedelta(minutes=minute)
        asyncio.run(world.event.run_once())
    assert len(specials(world)) == 1
    active = must(world.svc.event.manual_active(G))
    assert (active["game"], active["boost"], active["ends"]) == (event.target, promo.EVENT_BOOST, event.ends)
    assert world.svc.event.stop_manual(G)  # 持ち主が途中で止めたら、開き直さない
    asyncio.run(world.event.run_once())
    assert world.svc.event.manual_active(G) is None


def test_event_waits_for_the_owners_event_and_never_replaces_it(world):
    event, start = open_time(world)
    world.clock.at = start - datetime.timedelta(minutes=5)
    world.svc.event.start_manual(G, "スロット", 200, 25, 0)
    world.clock.at = start
    asyncio.run(world.event.run_once())
    assert must(world.svc.event.manual_active(G))["game"] == "スロット"
    world.clock.at = start + datetime.timedelta(minutes=20)
    asyncio.run(world.event.run_once())
    active = must(world.svc.event.manual_active(G))
    assert (active["game"], active["ends"]) == (event.target, event.ends)  # 終わりの時刻は、知らせたとおり


@pytest.mark.parametrize("stop", ["late", "karakuri", "game"])
def test_event_is_skipped(world, stop):
    event, start = open_time(world)
    world.clock.at = start + datetime.timedelta(minutes=50 if stop == "late" else 0)
    keys = {"karakuri": karakuri.FEATURE, "game": features.CASINO_GAMES[event.target]}
    if stop in keys:
        world.eco.guild.set_feature(G, keys[stop], False)
    asyncio.run(world.event.run_once())
    assert specials(world) == []


def test_week_embed_fits_discord_limits():
    items = sorted((i for k in promo.SALE_KINDS for i in shop.of_kind(k)), key=lambda i: -len(i.name))[:3]
    sales = [Promo(promo.SALE, i.id, 30, 0, 1) for i in items]
    plan = WeekPlan(Promo(promo.EVENT, "ブラックジャック", 100, 0, 3600), [Promo(promo.MISSION, "x", 300, 0, 1)], sales)
    e = week_embed(plan, 9.0)
    assert len(e.fields) == 3 and all(len(must(f.value)) <= 1_024 and len(must(f.name)) <= 256 for f in e.fields)
