"""黒札（cogs/casino/kurofuda_engine.py / kurofuda_embeds.py）の統合テスト。"""

import asyncio
import random
from typing import Any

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


def test_auto_hand_panel_updates_on_join_action_and_finish():
    async def _run():
        _, match = _make_match(100)
        post = kurofuda_ui.KurofudaPost(match)
        board_msg = _FakeEditableMessage()
        host_hand_msg = _FakeEditableMessage()
        joiner_hand_msg = _FakeEditableMessage()
        post.message = board_msg
        post.register_hand_message(P1, host_hand_msg, None)
        match.add_listener(post)

        # 募集待ち中は待機パネル
        lobby_hand = embeds.hand_embed(match, P1)
        assert lobby_hand.description and "対戦相手の参加を待っています" in lobby_hand.description

        # 相手が参加すると公開盤面＋募集主の手札パネルが自動で操作ビュー付きに更新される
        assert await match.join(P2, "ボブ") is None
        assert len(board_msg.edits) == 1
        assert isinstance(board_msg.edits[-1]["view"], kurofuda_ui.KurofudaBoardView)
        assert len(host_hand_msg.edits) == 1
        assert isinstance(host_hand_msg.edits[-1]["view"], kurofuda_ui.KurofudaActionView)

        # 参加者側の Ephemeral パネルを登録したあと、決着すると両者とも view=None の結果画面へ更新される
        post.register_hand_message(P2, joiner_hand_msg, post.build_hand_view(P2))
        res = await match.forfeit(P1)
        assert res.ok
        assert host_hand_msg.edits[-1]["view"] is None
        assert joiner_hand_msg.edits[-1]["view"] is None
        assert host_hand_msg.edits[-1]["embed"].title and "決着" in host_hand_msg.edits[-1]["embed"].title
        assert joiner_hand_msg.edits[-1]["embed"].title and "決着" in joiner_hand_msg.edits[-1]["embed"].title

    asyncio.run(_run())


def test_auto_hand_panel_updates_on_cancel_and_drops_failed_message():
    async def _run():
        _, match = _make_match(100)
        post = kurofuda_ui.KurofudaPost(match)
        board_msg = _FakeEditableMessage()
        host_hand_msg = _FakeEditableMessage()
        broken_msg = _FakeEditableMessage(fail_edit=True)
        post.message = board_msg
        post.register_hand_message(P1, host_hand_msg, None)
        post.register_hand_message(999, broken_msg, None)
        match.add_listener(post)

        ok, _ = await match.cancel(P1)
        assert ok
        assert 999 not in post.hand_messages
        assert host_hand_msg.edits[-1]["view"] is None
        assert host_hand_msg.edits[-1]["embed"].title and "募集終了" in host_hand_msg.edits[-1]["embed"].title
        assert board_msg.edits[-1]["view"] is None

    asyncio.run(_run())
