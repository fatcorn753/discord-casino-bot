"""黒札（cogs/casino/kurofuda_engine.py / kurofuda_embeds.py / kurofuda_ui.py）の統合テスト。"""

import asyncio
import random
from types import SimpleNamespace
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
P3 = 3


def _make_match(bet: int = 100, *, target_players: int = 2, turn_seconds: float = 90.0):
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
        target_players=target_players,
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


def test_lobby_timeout_refunds_solo_or_starts_with_2plus():
    async def _run():
        bot, match = _make_match(150)
        await match.fold_lobby_timeout()
        assert match.stage == engine.STAGE_FOLDED
        assert bot.repos.wallet.balance(P1) == INITIAL_BALANCE

        # 3人募集で2人揃った状態で締切を迎えたら2人で自動開始
        _, match3 = _make_match(100, target_players=3)
        err, started = await match3.join(P2, "ボブ")
        assert err is None and not started and match3.stage == engine.STAGE_LOBBY
        await match3.fold_lobby_timeout()
        assert match3.stage == engine.STAGE_PLAYING and match3.game is not None
        assert len(match3.game.players) == 2

    asyncio.run(_run())


def test_3p_join_leave_and_early_start_button_visibility():
    async def _run():
        bot, match = _make_match(100, target_players=3)
        post = kurofuda_ui.KurofudaPost(match)
        # 3人募集では初期状態から「始める」ボタンがあり、2人未満の間は disabled
        start_btn = post.lobby_view.start_btn
        assert start_btn in post.lobby_view.children and start_btn.disabled

        # 2人目が参加するとまだ待機中だが「始める」ボタンが有効化される
        err, started = await match.join(P2, "ボブ")
        assert err is None and not started and match.stage == engine.STAGE_LOBBY
        _, view = post._lobby_embed_and_view()
        assert isinstance(view, kurofuda_ui.KurofudaLobbyView)
        assert not view.start_btn.disabled

        # 退出すると返金され、再び disabled に戻る
        ok, _ = await match.leave(P2)
        assert ok and bot.repos.wallet.balance(P2) == INITIAL_BALANCE
        assert len(match.seats) == 1

        # 2人目が再参加して募集主が早期開始できる
        err2, _ = await match.join(P2, "ボブ")
        assert err2 is None
        ok_start, _ = await match.start_early(P1)
        assert ok_start and match.stage == engine.STAGE_PLAYING

        # 2人募集では「始める」ボタンを出さない
        _, match2 = _make_match(100, target_players=2)
        post2 = kurofuda_ui.KurofudaPost(match2)
        assert post2.lobby_view.start_btn not in post2.lobby_view.children

    asyncio.run(_run())


def test_join_and_forfeit_settles_with_rake():
    async def _run():
        bot, match = _make_match(100)
        err_self, _ = await match.join(P1, "アリス")
        assert err_self is not None
        err, started = await match.join(P2, "ボブ")
        assert err is None and started
        assert match.stage == engine.STAGE_PLAYING and match.game is not None
        assert embeds.board_embed(match).title
        assert embeds.hand_embed(match, P1).title
        assert embeds.guide_embed().title

        res = await match.forfeit(P1)
        assert res.ok and match.stage == engine.STAGE_DONE
        payout = rules.pvp_payout(100)
        assert bot.repos.wallet.balance(P1) == INITIAL_BALANCE - 100
        assert bot.repos.wallet.balance(P2) == INITIAL_BALANCE - 100 + payout
        assert embeds.result_embed(match).title

    asyncio.run(_run())


def test_turn_timeout_forfeits_active_player():
    async def _run():
        bot, match = _make_match(100, turn_seconds=60.0)
        err, _ = await match.join(P2, "ボブ")
        assert err is None and match.game is not None
        active = match.game.active_uid
        other = match.game.next_alive_after(active)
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
        err, _ = await match.join(P2, "ボブ")
        assert err is None and match.game is not None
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


def test_3p_eliminated_player_panel_switches_to_spectator_mode():
    async def _run():
        bot, match = _make_match(100, target_players=3)
        assert (await match.join(P2, "ボブ"))[0] is None
        err, started = await match.join(P3, "キャロル")
        assert err is None and started and match.game is not None
        post = kurofuda_ui.KurofudaPost(match)
        match.add_listener(post)
        res = await match.forfeit(P1)
        assert res.ok and match.stage == engine.STAGE_PLAYING  # まだ P2 vs P3 が続く
        emb = embeds.hand_embed(match, P1)
        assert any("観戦モード" in (f.name or "") for f in emb.fields)
        view = post.build_hand_view(P1)
        assert view is not None
        # 脱落者の View には「降参する」ボタンが出ない
        assert all(getattr(c, "label", "") != "降参する" for c in view.children)
        assert bot.repos.wallet.balance(P1) == INITIAL_BALANCE - 100

    asyncio.run(_run())


def test_forfeit_needs_two_presses():
    """「降参する」は札のボタンの近くにあるので、1回の押し間違いで賭け金を失わないようにする。"""

    async def _run():
        bot, match = _make_match(100)
        assert (await match.join(P2, "ボブ"))[0] is None
        post = kurofuda_ui.KurofudaPost(match)
        match.add_listener(post)
        view = post.build_hand_view(P1)
        assert view is not None
        button = next(c for c in view.children if getattr(c, "label", "") == "降参する")
        edits = []

        async def edit_message(**kw):
            edits.append(kw)

        async def noop(*_a, **_kw):
            return None

        it = SimpleNamespace(
            user=SimpleNamespace(id=P1),
            message=None,
            response=SimpleNamespace(is_done=lambda: False, edit_message=edit_message, defer=noop),
            followup=SimpleNamespace(send=noop),
        )
        await button.callback(it)  # type: ignore[arg-type]
        assert match.stage == engine.STAGE_PLAYING and edits and "もう一度" in str(getattr(button, "label", ""))
        await button.callback(it)  # type: ignore[arg-type]
        assert match.stage == engine.STAGE_DONE and bot.repos.wallet.balance(P1) == INITIAL_BALANCE - 100

    asyncio.run(_run())


class _FakeEditableMessage:
    def __init__(self, *, fail_edit: bool = False) -> None:
        self.edits: list[dict[str, Any]] = []
        self._fail_edit = fail_edit

    async def edit(self, **kwargs: Any) -> None:
        if self._fail_edit:
            raise discord.HTTPException(fake_response(404), "unknown message")
        self.edits.append(kwargs)


def test_unified_panel_updates_on_join_finish_spectator_and_drop_failed():
    async def _run():
        _, match = _make_match(100)
        post = kurofuda_ui.KurofudaPost(match)
        lobby_msg = _FakeEditableMessage()
        host_panel_msg = _FakeEditableMessage()
        broken_msg = _FakeEditableMessage(fail_edit=True)
        post.lobby_message = lobby_msg
        post.register_hand_message(P1, host_panel_msg, None)
        post.register_hand_message(999, broken_msg, None)
        match.add_listener(post)

        assert "対局開始を待っています" in (embeds.hand_embed(match, P1).description or "")

        err, started = await match.join(P2, "ボブ")
        assert err is None and started
        assert 999 not in post.hand_messages
        assert isinstance(lobby_msg.edits[-1]["view"], kurofuda_ui.KurofudaLobbyActiveView)
        # ロビーは公開盤面へ書き換わる
        board_fields = [f.name or "" for f in lobby_msg.edits[-1]["embed"].fields]
        assert "プレイヤー" in board_fields and "直近のログ" in board_fields
        assert isinstance(host_panel_msg.edits[-1]["view"], kurofuda_ui.KurofudaActionView)
        labels = [getattr(c, "label", "") for c in lobby_msg.edits[-1]["view"].children]
        assert "盤面・手札を表示" in labels and "観戦する" in labels

        # 非参加者の神視点パネル: 全員の手札・再起札を含み、公開盤面に観戦者名が表示される
        spec_events: list[str] = []
        spec_msg = _FakeEditableMessage()
        spec_it = _FakeInteraction(spec_msg, spec_events, uid=777, name="観戦太郎")
        await kurofuda_ui._send_spectator_god_panel(cast(discord.Interaction, spec_it), post, 777, "観戦太郎")
        assert post.spectator_count == 1
        god_emb = spec_it.response.sent[0]["embed"]
        assert any("神視点" in (f.name or "") for f in god_emb.fields)
        spec_field = next((f for f in lobby_msg.edits[-1]["embed"].fields if "神視点観戦" in (f.name or "")), None)
        assert spec_field is not None and "観戦太郎" in (spec_field.value or "")

        # 参加者は神視点を開けない
        p1_spec_it = _FakeInteraction(_FakeEditableMessage(), [], uid=P1, name="アリス")
        await kurofuda_ui._send_spectator_god_panel(cast(discord.Interaction, p1_spec_it), post, P1, "アリス")
        assert P1 not in post.spectator_names and P1 not in post.spectator_messages

        joiner_panel_msg = _FakeEditableMessage()
        post.register_hand_message(P2, joiner_panel_msg, post.build_hand_view(P2))

        res = await match.forfeit(P1)
        assert res.ok
        assert lobby_msg.edits[-1]["view"] is None
        assert lobby_msg.edits[-1]["embed"].title and "決着" in lobby_msg.edits[-1]["embed"].title
        # 降参/脱落決着でも勝者の手札・未使用再起札は公開盤面では伏せる（神視点では全公開）
        pub_result = lobby_msg.edits[-1]["embed"].fields[0].value or ""
        assert match.game is not None and rules.card_label(match.game.hands[P2][0]) not in pub_result
        assert pub_result.count("🂠（伏せ）") == 2
        god_result = spec_msg.edits[-1]["embed"].fields[0].value or ""
        assert "🂠（伏せ）" not in god_result
        p2_result = joiner_panel_msg.edits[-1]["embed"].fields[0].value or ""
        assert rules.card_label(match.game.hands[P2][0]) in p2_result
        assert "**再起札**: 🂠（伏せ）" in p2_result
        assert host_panel_msg.edits[-1]["view"] is None
        assert joiner_panel_msg.edits[-1]["view"] is None
        assert spec_msg.edits[-1]["view"] is None


def test_showdown_hides_survivor_hands_on_public_board_and_logs():
    async def _run():
        _, match = _make_match(100)
        err, started = await match.join(P2, "ボブ")
        assert err is None and started and match.game is not None
        match.game.hands[P1] = [rules.RANK_INFORMANT, rules.RANK_BODYGUARD]
        match.game.hands[P2] = [rules.RANK_COLLECTOR]
        match.game.active_uid = P1
        match.game.phase = rules.PHASE_TURN
        match.game.deck.clear()
        res = await match.play_card(P1, 1)  # 用心棒 -> 山札切れ手札比べ（P1:8 > P2:5）
        assert res.ok and match.game.end_reason == rules.END_SHOWDOWN
        # 開いた手札は絵にだけ出す。公開の絵は、敗者（P2）の手札で変わり、勝者（P1）の手札では変わらない
        pub = embeds.result_embed(match)
        text = (pub.description or "") + "".join(f"{f.name}{f.value}" for f in pub.fields)
        assert rules.card_label(rules.RANK_INFORMANT) not in text
        public = kurofuda_ui._board_bytes(match)
        own = kurofuda_ui._board_bytes(match, viewer_uid=P1)
        god = kurofuda_ui._board_bytes(match, god_view=True)
        assert public != own and own != god
        match.game.hands[P1] = [rules.RANK_STRATEGIST]
        assert kurofuda_ui._board_bytes(match) == public
        assert kurofuda_ui._board_bytes(match, viewer_uid=P1) != own
        match.game.hands[P2] = [rules.RANK_BODYGUARD]
        assert kurofuda_ui._board_bytes(match) != public
        # 公開ログにも手札名は出さない
        assert all(rules.card_short(rules.RANK_INFORMANT) not in line for line in match.game.logs)

    asyncio.run(_run())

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


def test_open_kurofuda_sends_lobby_and_single_unified_panel():
    async def _run():
        events: list[str] = []
        lobby_msg = _FakeEditableMessage()
        host_it = _FakeInteraction(lobby_msg, events)
        bot = make_test_bot()
        deps = make_casino_deps(bot)
        match = await kurofuda_ui.open_kurofuda(cast(discord.Interaction, host_it), deps, 100)
        assert match is not None
        assert events == ["response_public", "followup_ephemeral"]
        assert "盤面・手札パネル" in (host_it.followup.sent[0]["embed"].title or "")
        post = cast(kurofuda_ui.KurofudaPost, match.listeners[0])
        assert P1 in post.hand_messages

        join_events: list[str] = []
        join_it = _FakeInteraction(_FakeEditableMessage(), join_events, uid=P2, name="ボブ")
        assert (await match.join(P2, "ボブ"))[0] is None
        await kurofuda_ui._send_hand_panel(cast(discord.Interaction, join_it), post, P2)
        assert join_events == ["response_ephemeral"]
        assert isinstance(join_it.response.sent[0]["view"], kurofuda_ui.KurofudaActionView)
        assert P2 in post.hand_messages

    asyncio.run(_run())


def test_lobby_cancel_updates_lobby_and_host_unified_panel():
    async def _run():
        events: list[str] = []
        lobby_msg = _FakeEditableMessage()
        host_it = _FakeInteraction(lobby_msg, events)
        bot = make_test_bot()
        deps = make_casino_deps(bot)
        match = await kurofuda_ui.open_kurofuda(cast(discord.Interaction, host_it), deps, 100)
        assert match is not None
        (host_panel_msg,) = host_it.followup.messages
        ok, _ = await match.cancel(P1)
        assert ok
        assert lobby_msg.edits[-1]["view"] is None
        assert lobby_msg.edits[-1]["embed"].title and "中止" in lobby_msg.edits[-1]["embed"].title
        assert host_panel_msg.edits[-1]["view"] is None
        assert host_panel_msg.edits[-1]["embed"].title and "募集終了" in host_panel_msg.edits[-1]["embed"].title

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
