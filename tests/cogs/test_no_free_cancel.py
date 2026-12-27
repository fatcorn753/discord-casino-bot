"""負けが見えたあとに、放置や盤面の削除で賭けを取り消せないこと。"""

import asyncio
import random
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.casino import blackjack, chinchiro, common, ecard_ui, poker_engine
from domain import weekly
from domain.games import ecard, jackpot, kurofuda, manhunt, poker
from domain.games.ecard import EMPEROR, SIDE_SLAVE, TONEGAWA_UID, ECardMatch, pvp_payout
from infra.clock import ConfigClock
from infra.db.repositories import open_repositories
from services.casino import CasinoService
from services.session import Sessions

pytestmark = pytest.mark.real_scope

G, A, B = 1, 10, 11
START, BET = 100_000, 20_000


def _http(cls, status, code=0):
    return cls(SimpleNamespace(status=status, reason="x"), {"code": code, "message": "x"})


GONE = _http(discord.NotFound, 404, 10008)
ARCHIVED = _http(discord.HTTPException, 400, 50083)
OUTAGE = _http(discord.DiscordServerError, 503)


@pytest.fixture
def env(tmp_path):
    clock = ConfigClock({})
    r = open_repositories(str(tmp_path / "t.db"), clock=clock)
    svc = CasinoService(r.wallet, r.escrow, r.shop, r.rtp, r.events, r.notices, r.records, Sessions(cooldown=0), clock)
    teiai = MagicMock()
    teiai.debt_of.return_value = 0
    teiai.status_of.return_value = "katagi"
    guild_repo = MagicMock()
    guild_repo.features_off.return_value = set()
    for uid in (A, B):
        with r.escrow._db.tx():
            r.escrow._account.ensure(G, uid)
            r.escrow._account.apply(G, uid, START - r.escrow._account.raw_balance(G, uid), "準備")
    return SimpleNamespace(r=r, svc=svc, deps=common.CasinoDeps(svc, teiai, guild_repo, {}))


def _begin(env, uid, game, bet=BET):
    ctx = common.begin_context(env.deps, G, uid, str(uid), bet, game)
    assert isinstance(ctx, common.GameContext)
    return ctx


def _inter(uid):
    i = MagicMock()
    i.user.id = uid
    i.response.send_message = AsyncMock()
    i.response.edit_message = AsyncMock()
    i.edit_original_response = AsyncMock()
    i.channel.send = AsyncMock()
    return i


def _ecard(env, guest=False):
    host = _begin(env, A, "Eカード")
    other = _begin(env, B, "Eカード") if guest else None
    match = ECardMatch(A, B if guest else TONEGAWA_UID, vs_ai=not guest, host_initial_side=SIDE_SLAVE)
    message = MagicMock()
    message.edit = AsyncMock()
    return ecard_ui.ECardGameView(host, other, match, message, SIDE_SLAVE), match


@pytest.mark.parametrize("how", ["放置", "盤面の削除"])
def test_ecard_ai_peek_then_leave_is_a_loss(env, how):
    async def run():
        view, _ = _ecard(env)
        await view.use_watch_btn.callback(_inter(A))
        if how == "放置":
            await view.on_timeout()
            await view.on_timeout()  # 二重には精算しない
        else:
            await view.on_error(_inter(A), GONE, MagicMock())

    asyncio.run(run())
    assert env.svc.balance_of(G, A) == START - BET


def test_ecard_outage_is_still_refunded(env):
    async def run():
        view, _ = _ecard(env)
        await view.on_error(_inter(A), OUTAGE, MagicMock())

    asyncio.run(run())
    assert env.svc.balance_of(G, A) == START


def test_ecard_pvp_the_one_who_leaves_loses(env, monkeypatch):
    for name in ("AI_THINK_DELAY", "REVEAL_DELAY", "ROUND_GAP_DELAY"):
        monkeypatch.setattr(ecard_ui, name, 0)

    async def run():
        view, match = _ecard(env, guest=True)
        await view._handle_pick(_inter(A), True)
        await view._handle_pick(_inter(B), False)
        assert match.scores[A] == 1
        assert match.current.expected_uid == B
        assert match.current.trump_of(B) == EMPEROR
        await view.on_timeout()

    asyncio.run(run())
    assert env.svc.balance_of(G, B) == START - BET
    assert env.svc.balance_of(G, A) == START - BET + pvp_payout(BET)


@pytest.mark.parametrize(("error", "refunded"), [(GONE, False), (ARCHIVED, False), (OUTAGE, True)])
def test_blackjack_losing_hand_cannot_be_cancelled(env, error, refunded):
    async def run():
        view = blackjack.BlackjackView(
            _begin(env, A, "ブラックジャック"), _inter(A), blackjack.rules.Game(random.Random(1))
        )
        view.game.player = [("10", "♠"), ("6", "♠")]
        view.game.dealer = [("10", "♥"), ("9", "♥")]
        await view.on_error(_inter(A), error, MagicMock())

    asyncio.run(run())
    assert env.svc.balance_of(G, A) == (START if refunded else START - BET)


@pytest.mark.parametrize(("error", "refunded"), [(GONE, False), (ARCHIVED, False), (OUTAGE, True)])
def test_chinchiro_dealer_roll_cannot_be_cancelled(env, monkeypatch, error, refunded):
    monkeypatch.setattr(chinchiro, "STEP", 0)
    monkeypatch.setattr(chinchiro.rules, "play_hand", lambda rng: [((4, 4, 6), chinchiro.rules.classify((4, 4, 6)))])

    async def run():
        i = _inter(A)
        i.guild_id = G
        i.edit_original_response = AsyncMock(side_effect=error)
        monkeypatch.setattr(chinchiro, "start_game", AsyncMock(return_value=_begin(env, A, "チンチロ", 1000)))
        if refunded:
            with pytest.raises(discord.HTTPException):
                await chinchiro.play_chinchiro(i, env.deps, 1000)
        else:
            await chinchiro.play_chinchiro(i, env.deps, 1000)

    asyncio.run(run())
    after = env.svc.balance_of(G, A)
    assert after == START if refunded else after < START


def test_poker_jackpot_uses_the_lost_amount(env, monkeypatch):
    seen = []
    monkeypatch.setattr(jackpot, "draw", lambda rng, bet, pool, pvp: seen.append(bet) or False)
    table = SimpleNamespace(
        _cancel_turn=lambda: None,
        seats={A: _begin(env, A, "ポーカー", 6000), B: _begin(env, B, "ポーカー", 6000)},
        stacks={A: 5900, B: 6088},
        tags={},
        notices={},
    )
    poker_engine.PokerTable._settle_match_locked(cast(Any, table))
    assert seen == [100, 0]


def test_missed_weeks_are_listed_oldest_first():
    assert weekly.weeks_between("2026-12-07", "2026-12-28") == ["2026-12-14", "2026-12-21", "2026-12-28"]
    assert weekly.weeks_between("2026-12-28", "2026-12-28") == []


def test_colluding_pvp_players_cannot_profit_from_the_jackpot():
    """勝ち負けを回せば費用は場代だけなので、抽選の期待値はどの対人戦の場代よりも小さいこと。"""
    rake = min(ecard.PVP_RAKE, kurofuda.RAKE, manhunt.RAKE / 2, poker.TABLE_RAKE, chinchiro.rules.TABLE_RAKE)
    for pool in (jackpot.MIN_POOL, 30_000, 1_000_000):
        for bet in (100, 6_000, 500_000):
            assert jackpot.chance(bet, pool, pvp=True) * pool < bet * rake
            assert jackpot.chance(bet, pool, pvp=True) <= jackpot.chance(bet, pool)


def test_table_games_draw_as_pvp(env, monkeypatch):
    seen = []
    monkeypatch.setattr(jackpot, "draw", lambda rng, bet, pool, pvp: seen.append(pvp) or False)

    async def run():
        view, _ = _ecard(env, guest=True)
        await view.on_timeout()
        view, _ = _ecard(env)
        await view.on_timeout()

    asyncio.run(run())
    assert seen == [True, True, False]  # 対人の2人と、利根川AI戦の1人
