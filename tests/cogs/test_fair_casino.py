"""胴元の取り分・還元率の公開・遊んだお礼。"""

import datetime

import pytest

from cogs.casino.common import jackpot_line
from cogs.help.cog import page_embed
from cogs.weekly.embeds import weekly_embed
from domain import weekly
from domain.games import chinchiro, jackpot, pachinko, roulette, rtplevel, slot
from infra.db.repositories import open_repositories

G, A, B, C = 10, 1, 2, 3
WEEK = "2026-12-28"
MON = datetime.date(2026, 12, 28)


def test_house_keeps_an_edge_even_with_the_jackpot():
    """ジャックポットは負けた額の一部を全額払い戻すので、込みでも 100% を超えないこと。"""
    dists = {
        "スロット": [(p, m - 1) for m, p in slot.distribution().items()],
        "パチンコ": [(p, m - 1) for m, p in enumerate(pachinko._set_distribution())],
        "チンチロ": [(p, max(r, -1)) for r, p in chinchiro.return_distribution().items()],
        "ルーレット": [(1 / 37, 35), (36 / 37, -1)],
    }
    assert roulette.rtp("number") == pytest.approx(rtplevel.approx_rtp("ルーレット", 3))
    for game, dist in dists.items():
        lost = sum(p * -r for p, r in dist if r < 0)
        assert rtplevel.approx_rtp(game, 3) + lost * jackpot.SHARE + weekly.COMP_RATE < 1, game


def test_odds_page_follows_the_real_level():
    def body(levels=None):
        return "".join(f.value or "" for f in page_embed("odds", levels=levels).fields)

    for game in rtplevel.GAMES:
        assert f"{rtplevel.approx_rtp(game, 3) * 100:.1f}" in body()
    assert f"{rtplevel.approx_rtp('スロット', 1) * 100:.1f}" in body({"スロット": 1})


def test_odds_page_never_claims_an_edge_the_house_does_not_have():
    def body(levels):
        return "".join(f.value or "" for f in page_embed("odds", levels=levels).fields)

    assert "胴元が少し有利" in body({})
    assert "胴元が少し有利" not in body({"スロット": 6})
    assert "還元アップ中" in body({"スロット": 6})


def test_jackpot_line_shows_the_way_to_unlock():
    assert "あと 6,800ペリカ" in jackpot_line(jackpot.MIN_POOL - 6_800)
    assert "あと" not in jackpot_line(jackpot.MIN_POOL)


@pytest.mark.real_scope
def test_other_servers_do_not_share_the_comp(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    for _ in range(weekly.MIN_PLAYS):
        eco.for_guild(G).records.record_play(A, "コイン", 10, -10, MON)
    other = eco.for_guild(G + 1)
    before = other.wallet.balance(A)
    res = other.records.weekly_award(WEEK)
    assert res is not None
    assert res["comps"] == []
    assert other.wallet.balance(A) == before


def test_comp_amount():
    assert weekly.comp(weekly.MIN_PLAYS - 1, 10**6) == 0
    assert weekly.comp(weekly.MIN_PLAYS, 0) == weekly.COMP_BASE
    assert weekly.comp(5, 1_000_000) == weekly.COMP_BASE + 1_000
    assert weekly.comp(5, 10**9) == weekly.COMP_CAP


@pytest.mark.real_scope
def test_comp_is_paid_once_by_wager_in_the_week(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    a = eco.for_guild(G)
    since, until = weekly.week_range(WEEK, 9)
    assert datetime.datetime.fromtimestamp(since, datetime.UTC).isoformat() == "2026-12-27T15:00:00+00:00"
    before = {}
    for uid, plays in ((A, 5), (B, 4), (C, 5)):
        before[uid] = a.wallet.balance(uid)
        for _ in range(plays):
            a.records.record_play(uid, "コイン", 10, -10, MON)
        before[uid] = a.wallet.balance(uid)
    rows = [
        (since, "game_bet", -500_000),
        (since + 1, "game_refund", 100_000),  # 返金された分は数えない
        (until - 1, "game_bet_add", -100_000),
        (since - 1, "game_bet", -900_000),  # 前の週
        (until, "game_bet", -900_000),  # 次の週
    ]
    with eco.db.tx():
        for ts, kind, delta in rows:
            eco.db.conn.execute(
                "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) VALUES (?, ?, ?, 0, '', ?, ?)",
                (G, A, delta, ts, kind),
            )
    res = a.records.weekly_award(WEEK)
    assert res is not None
    assert res["comps"] == [(A, weekly.COMP_BASE + 500), (C, weekly.COMP_BASE)]  # B は回数が足りない
    assert a.wallet.balance(A) == before[A] + weekly.COMP_BASE + 500
    assert a.wallet.balance(B) == before[B]
    text = weekly_embed(WEEK, res).description or ""
    assert "遊んだお礼" in text
    assert f"<@{A}>・<@{C}>" in text
    assert f"{weekly.COMP_BASE + 500:,}" not in text  # 額を並べると、賭けた量が分かってしまう
    assert a.records.weekly_award(WEEK) is None  # 二重には払わない
    assert a.wallet.balance(A) == before[A] + weekly.COMP_BASE + 500
