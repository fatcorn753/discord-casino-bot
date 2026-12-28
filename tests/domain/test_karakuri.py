"""からくり（自動運営）のはかり・見張り・日誌（domain/karakuri.py・services/karakuri.py・cogs/karakuri/）。"""

import asyncio
import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from cogs.karakuri.cog import KarakuriCog
from cogs.karakuri.embeds import owner_embed, public_embed
from domain import karakuri
from domain.flows import FlowRow
from domain.games import jackpot, rtplevel
from domain.ports.clock import IClock
from infra.db.repositories import open_repositories
from services.governor import GovernorService
from services.karakuri import KarakuriService, WeekReport
from tests.fakes import must

pytestmark = pytest.mark.real_scope

G, A, B, OWNER = 10, 1, 2, 99
TZ = datetime.timezone(datetime.timedelta(hours=9))
MON = datetime.datetime(2026, 11, 2, 0, 5, tzinfo=TZ)  # 先週 = 10/26〜11/1


class Clock(IClock):
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at

    def today(self):
        return self.at.date()

    def offset_hours(self):
        return 9.0


def bet(game, amount, n=1):
    return FlowRow("game_bet", f"賭け:{game}", 0, -amount, n)


def pay(game, amount):
    return FlowRow("game_payout", f"払い戻し:{game}", amount, 0, 1)


# ----------------------------- はかり ----------------------------- #
def test_luck_does_not_move_the_structural_growth():
    """同じ額を賭けたら、大勝ちでも大負けでも地力は同じ。差は運に入る。"""
    won = karakuri.measure([bet("スロット", 10_000), pay("スロット", 90_000)], 0, {})
    lost = karakuri.measure([bet("スロット", 10_000)], 0, {})
    assert won.structural == lost.structural
    assert won.luck - lost.luck == 90_000
    for m in (won, lost):
        assert m.net == m.structural + m.luck + m.other


def test_theory_uses_level_refund_and_jackpot():
    rows = [bet("スロット", 12_000, 3), FlowRow("game_refund", "返金（中断したゲーム）:スロット", 2_000, 0, 1)]
    m = karakuri.measure(rows, 0, {"スロット": 5})
    line = m.games[0]
    assert (line.plays, line.bets) == (3, 10_000)
    assert line.expected == round(10_000 * (rtplevel.approx_rtp("スロット", 5) - 1))
    rtp, win = rtplevel.base_stats("スロット")
    assert m.structural == line.expected + round(10_000 * (1 + win - rtp) * jackpot.SHARE)


def test_blackjack_theory_assumes_players_play_well():
    got = must(karakuri.expected_net("ブラックジャック", 3, 100_000))
    assert got == round(100_000 * (karakuri.PLAYED_RTP["ブラックジャック"] - 1))
    assert got > 100_000 * (rtplevel.approx_rtp("ブラックジャック", 3) - 1)
    lowered = must(karakuri.expected_net("ブラックジャック", 2, 100_000))
    assert lowered == pytest.approx(got - 100_000 * rtplevel.STEP, abs=1)


def test_sources_investment_and_unknown_are_kept_apart():
    m = karakuri.measure(
        [
            FlowRow("trust_interest", "", 500, 0, 1),
            FlowRow("living_cost", "", 0, -200, 1),
            FlowRow("crypto_buy", "", 0, -9_000, 1),  # 証券の購入は、あとで戻る
            FlowRow("admin_credit", "", 1_000, 0, 1),
            FlowRow("trust_deposit", "", 0, -7_000, 1),  # 預け入れは M の中の移動
            FlowRow("mystery", "", 77, 0, 1),
            bet("ポーカー", 100),
            pay("ポーカー", 90),
        ],
        40,
        {},
    )
    assert m.structural == 500 - 200 + 40 - 10  # 対人戦は実績のまま
    assert m.other == -8_000 and m.luck == 0
    assert m.unclassified == ("mystery",)
    assert [s.kind for s in m.sources] == ["trust_interest", "living_cost", "house_grant"]


@pytest.mark.parametrize(
    ("growth", "word"), [(0.2, "増えすぎ"), (0.03, "範囲"), (-0.2, "足りません"), (None, "判断しません")]
)
def test_verdict(growth, word):
    assert word in karakuri.verdict(growth)


# ----------------------------- 見張り ----------------------------- #
def day(**kw):
    base = {
        "supply": 1_000_000,
        "day_net": 0,
        "holdings": {A: 400_000, B: 300_000},
        "gains": {},
        "sources_now": {},
        "sources_past": {},
        "past_weeks": 4,
        "unclassified": (),
    }
    return karakuri.DayWatch(**{**base, **kw})


@pytest.mark.parametrize(
    ("change", "keys"),
    [
        ({}, []),
        ({"day_net": 150_000}, ["surge"]),
        ({"holdings": {A: 600_000}}, ["holder:1"]),
        ({"gains": {B: 200_000, A: -500_000}}, ["gain:2"]),
        ({"sources_now": {"daily": 60_000}, "sources_past": {"daily": 40_000}}, ["spike:daily"]),
        ({"sources_now": {"daily": 60_000}, "sources_past": {"daily": 200_000}}, []),  # いつもの範囲
        ({"sources_now": {"daily": 60_000}, "past_weeks": 3}, []),  # 比べる記録が足りない
        ({"unclassified": ("x",)}, ["unclassified:x"]),
        ({"supply": 1_000, "day_net": 900, "holdings": {A: 1_000}}, []),  # 小さいサーバーは割合で見ない
    ],
)
def test_watch(change, keys):
    assert [a.key for a in karakuri.watch(day(**change))] == keys


# ----------------------------- 週の締めと日誌 ----------------------------- #
@pytest.fixture
def eco(tmp_path):
    repos = open_repositories(str(tmp_path / "t.db"), strict=True)
    yield repos
    repos.close()


def ledger(eco, uid, delta, kind, at, reason=""):
    """残高と台帳を、同じだけ動かす。"""
    c = eco.db.conn
    c.execute("INSERT OR IGNORE INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 0, 0)", (G, uid))
    c.execute("UPDATE accounts SET balance=balance+? WHERE guild_id=? AND user_id=?", (delta, G, uid))
    c.execute(
        "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) VALUES (?, ?, ?, 0, ?, ?, ?)",
        (G, uid, delta, reason, at.timestamp(), kind),
    )
    c.commit()


def seed(eco):
    before, during = MON - datetime.timedelta(days=9), MON - datetime.timedelta(days=3)
    ledger(eco, A, 1_000, "daily", before)
    ledger(eco, A, 300, "daily", during)
    for _ in range(12):
        ledger(eco, A, -10, "game_bet", during, "賭け:スロット")
    ledger(eco, B, 50, "daily", MON.replace(minute=0))  # 月曜 0:00 ちょうどは今週
    ledger(eco, B, 25, "daily", MON - datetime.timedelta(minutes=2))


def service(eco, at=MON):
    clock = Clock(at)
    return KarakuriService(eco.karakuri, eco.rtp, clock), clock


def test_week_is_closed_once_and_supply_is_rolled_back(eco):
    seed(eco)
    svc, clock = service(eco)
    first, reports = svc.close_weeks(G)
    assert first and len(reports) == 1
    r = reports[0].record
    assert (r.week, r.supply_start, r.supply_end, r.net) == ("2026-10-26", 1_000, 1_180, 180)
    assert (r.players, r.plays) == (1, 12)
    assert r.net == r.structural + r.luck + r.other
    assert svc.close_weeks(G) == (False, [])
    assert svc.history(G, 5) == [r]
    assert svc.history(20, 5) == []  # 別サーバーとは混ざらない

    clock.at = MON + datetime.timedelta(days=14)  # 2 週止まっていても、間の週を落とさない
    _, later = svc.close_weeks(G)
    assert [x.record.week for x in later] == ["2026-11-02", "2026-11-09"]
    assert later[0].record.supply_start == r.supply_end and later[0].record.net == 75


def test_measuring_changes_nothing_but_its_own_tables(eco):
    seed(eco)
    svc, _ = service(eco)
    dump = lambda: [x for x in eco.db.conn.iterdump() if "karakuri_" not in x]  # noqa: E731
    before = dump()
    svc.close_weeks(G)
    svc.mark_alerted(G, svc.new_alerts(G))
    svc.last_seven_days(G)
    assert dump() == before


def make_cog(eco, clock_at=MON):
    svc, clock = service(eco, clock_at)
    dms, posts = [], []

    class Chan:
        id = 5

        def permissions_for(self, _me):
            return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

        async def send(self, **kw):
            posts.append(kw)

    async def dm(**kw):
        dms.append(kw["embed"])

    guild = SimpleNamespace(id=G, name="友達鯖", me=None, system_channel=Chan(), get_channel=lambda _i: None)
    bot = SimpleNamespace(guilds=[guild], get_user=lambda _i: SimpleNamespace(send=dm))
    config: dict[str, Any] = {"owner_ids": [OWNER], "allowed_guild_ids": [G]}
    bot_any: Any = bot
    gov = GovernorService(eco.karakuri, eco.rtp, eco.guild, svc, clock)
    promo: Any = SimpleNamespace(plan_week=lambda _g: None)  # tests/domain/test_promo.py で確かめる
    return KarakuriCog(bot_any, config, svc, gov, promo, eco.guild), clock, dms, posts


def test_first_run_reports_to_owner_only_then_posts_every_monday(eco):
    seed(eco)
    cog, clock, dms, posts = make_cog(eco)
    asyncio.run(cog.run_once())
    assert len(dms) == 1 and posts == []  # 初めては持ち主だけ
    asyncio.run(cog.run_once())
    assert len(dms) == 1  # 二重に出さない

    for _ in range(karakuri.PUBLIC_MIN_PLAYS):
        ledger(eco, B, -5, "game_bet", MON + datetime.timedelta(days=1), "賭け:ルーレット")
    clock.at = MON + datetime.timedelta(days=7)
    asyncio.run(cog.run_once())
    assert len(dms) == 2 and len(posts) == 1
    text = posts[0]["embed"].description
    assert "ルーレット" in text and "ペリカ" not in text and "<@" not in text  # 金額と名前は出さない


def test_stop_switch_stops_everything(eco):
    seed(eco)
    cog, _, dms, posts = make_cog(eco)
    eco.guild.set_feature(G, karakuri.FEATURE, False)
    asyncio.run(cog.run_once())
    assert (dms, posts, eco.for_guild(G).karakuri.weeks(1)) == ([], [], [])


def test_alert_is_sent_once_a_week_and_again_if_the_dm_failed(eco, monkeypatch):
    seed(eco)
    cog, clock, dms, _ = make_cog(eco)
    ledger(eco, A, 200_000, "daily", MON - datetime.timedelta(hours=1))
    monkeypatch.setitem(cog._config, "owner_ids", [])
    asyncio.run(cog.run_once())
    assert dms == []
    monkeypatch.setitem(cog._config, "owner_ids", [OWNER])
    asyncio.run(cog.run_once())
    asyncio.run(cog.run_once())
    assert len(dms) == 1 and f"<@{A}>" in dms[0].description
    clock.at = MON + datetime.timedelta(days=7)
    asyncio.run(cog.run_once())
    assert any(f"holder:{A}" == a.key for a in cog._karakuri.alerts(G))
    assert sum("見張り" in e.title for e in dms) == 2  # 次の週も続いていれば、もう一度知らせる


def test_embeds_fit_discord_limits():
    rows = [bet(f"ゲーム{i}", 10**9, 10**6) for i in range(30)]
    rows += [
        FlowRow(k, "", 10**9, 0, 1) for k in ("daily", "trust_interest", "labor_earn", "santa_gift", "horse_prize")
    ]
    m = karakuri.measure(rows, 10**9, {})
    r = karakuri.WeekRecord("2026-10-26", 10**12, 10**12, m.net, m.structural, m.luck, m.other, 999, m.plays)
    report = WeekReport(r, m)
    e = owner_embed("鯖" * 100, report, "からくりの日誌 10/26〜11/1", [r] * 6)
    assert len(e) <= 6_000 and len(must(e.title)) <= 256 and all(len(must(f.value)) <= 1_024 for f in e.fields)
    assert len(must(public_embed(report).description)) <= 4_096
