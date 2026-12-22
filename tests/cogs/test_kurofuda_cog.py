"""黒札（cogs/casino/kurofuda_engine.py / kurofuda_embeds.py）の統合テスト。"""

import asyncio
import random
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import discord

from cogs.casino import kurofuda_embeds as embeds
from cogs.casino import kurofuda_engine as engine
from cogs.casino import kurofuda_ui
from cogs.casino.common import GameContext, begin_context
from domain.games import kurofuda as rules
from domain.types import INITIAL_BALANCE
from tests.fakes import fake_response, must
from tests.support import make_casino_deps, make_test_bot

G = 10
P1 = 1
P2 = 2


def _make_match(bet: int = 100, *, turn_seconds: float = 90.0):
    bot = make_test_bot()
    deps = make_casino_deps(bot)
    host_ctx = must(begin_context(deps, G, P1, "アリス", bet, engine.GAME))
    assert isinstance(host_ctx, GameContext)
    match = engine.KurofudaMatch(
        deps,
        G,
        bet,
        P1,
        join_seconds=30,
        turn_seconds=turn_seconds,
        rng=random.Random(1),
    )
    match.seat_host(host_ctx)
    return bot, match


def test_lobby_cancel_refunds_host():
    async def _run():
        bot, match = _make_match(200)
        assert bot.repos.wallet.balance(P1) == INITIAL_BALANCE - 200
        ok, err = await match.cancel(P2)
        assert not ok and err
        ok2, _ = await match.cancel(P1)
        assert ok2
        assert match.stage == engine.STAGE_FOLDED
        assert bot.repos.wallet.balance(P1) == INITIAL_BALANCE

    asyncio.run(_run())


def test_lobby_timeout_refunds_host():
    async def _run():
        bot, match = _make_match(150)
        await match.fold_lobby_timeout()
        assert match.stage == engine.STAGE_FOLDED
        assert bot.repos.wallet.balance(P1) == INITIAL_BALANCE

    asyncio.run(_run())


def test_join_and_forfeit_settles_with_rake():
    async def _run():
        bot, match = _make_match(100)
        assert await match.join(P1, "アリス") is not None  # 自分参加不可
        assert await match.join(P2, "ボブ") is None
        assert match.stage == engine.STAGE_PLAYING
        assert match.game is not None
        # Embed 生成テスト（公開・手札・ガイド）
        assert embeds.board_embed(match).title
        assert embeds.hand_embed(match, P1).title
        assert embeds.guide_embed().title

        res = await match.forfeit(P1)
        assert res.ok
        assert match.stage == engine.STAGE_DONE
        payout = rules.pvp_payout(100)
        assert bot.repos.wallet.balance(P1) == INITIAL_BALANCE - 100
        assert bot.repos.wallet.balance(P2) == INITIAL_BALANCE - 100 + payout
        assert embeds.result_embed(match).title

    asyncio.run(_run())


def test_turn_timeout_forfeits_active_player():
    async def _run():
        bot, match = _make_match(100, turn_seconds=60.0)
        assert await match.join(P2, "ボブ") is None
        assert match.game is not None
        active = match.game.active_uid
        other = match.game.opponent_of(active)
        await match.expire_turn(match.game.turn, match.game.phase, active)
        assert match.stage == engine.STAGE_DONE
        assert match.game.winner_uid == other
        assert match.game.end_reason == rules.END_TIMEOUT
        assert bot.repos.wallet.balance(other) == INITIAL_BALANCE - 100 + rules.pvp_payout(100)
        assert bot.repos.wallet.balance(active) == INITIAL_BALANCE - 100

    asyncio.run(_run())


def test_draw_refunds_both_players():
    async def _run():
        bot, match = _make_match(250)
        assert await match.join(P2, "ボブ") is None
        assert match.game is not None
        # 強制的に班長同数で引き分け決着させる
        match.game.hands[P1] = [rules.RANK_FOREMAN, rules.RANK_BODYGUARD]
        match.game.hands[P2] = [rules.RANK_BODYGUARD]
        match.game.active_uid = P1
        match.game.phase = rules.PHASE_TURN
        match.game.protected[P2] = False
        res = await match.play_card(P1, 0)
        assert res.ok and match.stage == engine.STAGE_DONE
        assert match.game.winner_uid is None
        assert match.game.end_reason == rules.END_FOREMAN_TIE
        assert bot.repos.wallet.balance(P1) == INITIAL_BALANCE
        assert bot.repos.wallet.balance(P2) == INITIAL_BALANCE

    asyncio.run(_run())


class _FakeEditableMessage:
    def __init__(self, *, fail_edit: bool = False) -> None:
        self.edits: list[dict[str, Any]] = []
        self._fail_edit = fail_edit

    async def edit(self, **kwargs: Any) -> None:
        if self._fail_edit:
            raise discord.HTTPException(fake_response(404), "unknown message")
        self.edits.append(kwargs)


def test_auto_panels_update_on_join_finish_cancel_and_drop_failed():
    async def _run():
        _, match = _make_match(100)
        post = kurofuda_ui.KurofudaPost(match)
        lobby_msg = _FakeEditableMessage()
        host_board_msg = _FakeEditableMessage()
        host_hand_msg = _FakeEditableMessage()
        broken_board_msg = _FakeEditableMessage(fail_edit=True)
        post.lobby_message = lobby_msg
        post.register_board_message(P1, host_board_msg, None)
        post.register_board_message(999, broken_board_msg, None)
        post.register_hand_message(P1, host_hand_msg, None)
        match.add_listener(post)

        # 募集待ち中は両方とも待機パネル
        assert "対戦相手の参加を待っています" in (embeds.ephemeral_board_embed(match).description or "")
        assert "対戦相手の参加を待っています" in (embeds.hand_embed(match, P1).description or "")

        # 参加成立するとロビーが対局中サマリ（再表示・観戦用）になり、募集主の盤面＋手札が操作ビュー付きへ切り替わる
        assert await match.join(P2, "ボブ") is None
        assert 999 not in post.board_messages
        assert isinstance(lobby_msg.edits[-1]["view"], kurofuda_ui.KurofudaLobbyActiveView)
        assert lobby_msg.edits[-1]["embed"].title and "対局中" in lobby_msg.edits[-1]["embed"].title
        assert isinstance(host_board_msg.edits[-1]["view"], kurofuda_ui.KurofudaBoardView)
        assert isinstance(host_hand_msg.edits[-1]["view"], kurofuda_ui.KurofudaActionView)

        # 決着すると公開ロビー・両者盤面・両者手札すべてが view=None に更新される
        joiner_board_msg = _FakeEditableMessage()
        joiner_hand_msg = _FakeEditableMessage()
        post.register_board_message(P2, joiner_board_msg, post.build_board_view(P2))
        post.register_hand_message(P2, joiner_hand_msg, post.build_hand_view(P2))
        res = await match.forfeit(P1)
        assert res.ok
        assert lobby_msg.edits[-1]["view"] is None
        assert lobby_msg.edits[-1]["embed"].title and "決着" in lobby_msg.edits[-1]["embed"].title
        assert host_board_msg.edits[-1]["view"] is None
        assert joiner_board_msg.edits[-1]["view"] is None
        assert host_board_msg.edits[-1]["embed"].title and "決着" in host_board_msg.edits[-1]["embed"].title
        assert host_hand_msg.edits[-1]["view"] is None
        assert joiner_hand_msg.edits[-1]["view"] is None
        assert host_hand_msg.edits[-1]["embed"].title and "対局終了" in host_hand_msg.edits[-1]["embed"].title

    asyncio.run(_run())


class _FakeResponse:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.sent: list[dict[str, Any]] = []

    def is_done(self) -> bool:
        return bool(self.sent)

    async def send_message(self, **kwargs: Any) -> None:
        self._events.append("response_ephemeral" if kwargs.get("ephemeral") else "response_public")
        self.sent.append(kwargs)


class _FakeFollowup:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.sent: list[dict[str, Any]] = []
        self.messages: list[_FakeEditableMessage] = []

    async def send(self, **kwargs: Any) -> _FakeEditableMessage:
        self._events.append("followup_ephemeral" if kwargs.get("ephemeral") else "followup_public")
        self.sent.append(kwargs)
        msg = _FakeEditableMessage()
        self.messages.append(msg)
        return msg


class _FakeInteraction:
    def __init__(self, msg: _FakeEditableMessage, events: list[str], *, uid: int = P1, name: str = "アリス") -> None:
        self.msg = msg
        self.guild_id = G
        self.user = type("U", (), {"id": uid, "display_name": name})()
        self.response = _FakeResponse(events)
        self.followup = _FakeFollowup(events)

    async def original_response(self) -> _FakeEditableMessage:
        return self.msg

    async def edit_original_response(self, **kwargs: Any) -> None:
        await self.msg.edit(**kwargs)


def test_open_kurofuda_sends_lobby_board_hand_and_join_sends_board_hand_pair():
    async def _run():
        events: list[str] = []
        lobby_msg = _FakeEditableMessage()
        host_it = _FakeInteraction(lobby_msg, events)
        bot = make_test_bot()
        deps = make_casino_deps(bot)
        match = await kurofuda_ui.open_kurofuda(cast(discord.Interaction, host_it), deps, 100)
        assert match is not None
        # 募集元: ロビー(公開) → 盤面(Eph) → 手札(Eph) の 3 パネル連続送信
        assert events == ["response_public", "followup_ephemeral", "followup_ephemeral"]
        assert "盤面パネル" in (host_it.followup.sent[0]["embed"].title or "")
        assert "手札パネル" in (host_it.followup.sent[1]["embed"].title or "")

        post = cast(kurofuda_ui.KurofudaPost, match.listeners[0])
        assert P1 in post.board_messages and P1 in post.hand_messages

        # 募集先: 参加成立後に 盤面(Eph) → 手札(Eph) の 2 パネル連続送信
        join_events: list[str] = []
        join_board_msg = _FakeEditableMessage()
        join_it = _FakeInteraction(join_board_msg, join_events, uid=P2, name="ボブ")
        assert await match.join(P2, "ボブ") is None
        await kurofuda_ui._send_board_and_hand_pair(cast(discord.Interaction, join_it), post, P2)
        assert join_events == ["response_ephemeral", "followup_ephemeral"]
        assert isinstance(join_it.response.sent[0]["view"], kurofuda_ui.KurofudaBoardView)
        assert isinstance(join_it.followup.sent[0]["view"], kurofuda_ui.KurofudaActionView)
        assert P2 in post.board_messages and P2 in post.hand_messages

    asyncio.run(_run())


def test_lobby_cancel_updates_lobby_and_host_ephemeral_pair():
    async def _run():
        events: list[str] = []
        lobby_msg = _FakeEditableMessage()
        host_it = _FakeInteraction(lobby_msg, events)
        bot = make_test_bot()
        deps = make_casino_deps(bot)
        match = await kurofuda_ui.open_kurofuda(cast(discord.Interaction, host_it), deps, 100)
        assert match is not None
        host_board_msg, host_hand_msg = host_it.followup.messages
        ok, _ = await match.cancel(P1)
        assert ok
        assert lobby_msg.edits[-1]["view"] is None
        assert lobby_msg.edits[-1]["embed"].title and "中止" in lobby_msg.edits[-1]["embed"].title
        assert host_board_msg.edits[-1]["view"] is None
        assert host_hand_msg.edits[-1]["view"] is None
        assert host_hand_msg.edits[-1]["embed"].title and "募集終了" in host_hand_msg.edits[-1]["embed"].title

    asyncio.run(_run())


def test_lobby_edit_falls_back_after_interaction_token_expires():
    async def run() -> None:
        _bot, match = _make_match()
        post = kurofuda_ui.KurofudaPost(match)
        expired = AsyncMock()
        expired.edit.side_effect = discord.HTTPException(MagicMock(status=401, reason="Unauthorized"), "expired")
        fallback = AsyncMock()
        post.lobby_message = expired
        post.lobby_fallback = fallback

        await post(match)

        fallback.edit.assert_awaited_once()

    asyncio.run(run())
