"""黒札（`/カジノ 黒札`）の Discord View・操作パネル・入口。"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import Any

import discord

from cogs.casino import kurofuda_embeds as embeds
from cogs.casino import kurofuda_engine as engine
from cogs.casino.common import CasinoDeps, start_game
from cogs.casino.kurofuda_engine import KurofudaMatch
from cogs.shared import approval_guard, ui
from domain.games import kurofuda as rules

_log = logging.getLogger(__name__)


def _remaining_counts(game: rules.KurofudaGame) -> dict[int, int]:
    used = dict.fromkeys(rules.ALL_RANKS, 0)
    for ds in game.discards.values():
        for c in ds:
            used[c] += 1
    return {r: rules.CARD_DEFS[r].count - used[r] for r in rules.ALL_RANKS}


async def _handle_action(
    interaction: discord.Interaction,
    post: KurofudaPost,
    uid: int,
    coro: Awaitable[rules.KurofudaActionResult],
) -> None:
    """操作前に defer し、エンジン側の通知で公開盤面＋両者の手札パネルを自動更新する。"""
    if not interaction.response.is_done():
        await interaction.response.defer()
    res = await coro
    if not res.ok:
        await ui.reply_error(interaction, res.error or "操作できません。", title="操作できません")
        return
    if uid in post.hand_messages:
        return
    # 追跡中の Ephemeral メッセージが失効/削除されていた場合は自動で開き直す
    view = post.build_hand_view(uid)
    notice = res.private_message or res.message
    try:
        sent = await interaction.followup.send(
            embed=embeds.hand_embed(post.match, uid, notice=notice),
            view=view if view is not None else discord.utils.MISSING,
            ephemeral=True,
            wait=True,
        )
        post.register_hand_message(uid, sent, view)
    except discord.HTTPException as exc:
        _log.warning("黒札 手札パネルの再表示に失敗: %r", exc)


class _PlayCardButton(discord.ui.Button["KurofudaActionView"]):
    def __init__(self, post: KurofudaPost, uid: int, idx: int, rank: int) -> None:
        c = rules.CARD_DEFS[rank]
        game = post.match.game
        disabled = rank == rules.RANK_REBEL or game is None or not game.can_play_index(uid, idx)
        super().__init__(
            label=f"出す: {c.rank}:{c.name}",
            emoji=c.emoji,
            style=discord.ButtonStyle.secondary if disabled else discord.ButtonStyle.primary,
            disabled=disabled,
            row=0,
        )
        self._post = post
        self._uid = uid
        self._idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        await _handle_action(interaction, self._post, self._uid, self._post.match.play_card(self._uid, self._idx))


class _BlacksuitGuessSelect(discord.ui.Select["KurofudaActionView"]):
    def __init__(self, post: KurofudaPost, uid: int) -> None:
        assert post.match.game is not None
        rem = _remaining_counts(post.match.game)
        options = [
            discord.SelectOption(
                label=f"{rules.CARD_DEFS[r].rank}: {rules.CARD_DEFS[r].name}（未公開 {rem[r]}枚）",
                value=str(r),
                emoji=rules.CARD_DEFS[r].emoji,
            )
            for r in rules.ALL_RANKS
        ]
        super().__init__(placeholder="相手の手札と思う番号（1〜10）を指名…", options=options, row=0)
        self._post = post
        self._uid = uid

    async def callback(self, interaction: discord.Interaction) -> None:
        rank = int(self.values[0])
        await _handle_action(interaction, self._post, self._uid, self._post.match.guess_blacksuit(self._uid, rank))


class _CollectorPickButton(discord.ui.Button["KurofudaActionView"]):
    def __init__(self, post: KurofudaPost, uid: int, idx: int) -> None:
        label = "A の札を捨てさせる" if idx == 0 else "B の札を捨てさせる"
        super().__init__(label=label, emoji="💀", style=discord.ButtonStyle.danger, row=0)
        self._post = post
        self._uid = uid
        self._idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        await _handle_action(
            interaction, self._post, self._uid, self._post.match.pick_collector_target(self._uid, self._idx)
        )


class _PurgePickButton(discord.ui.Button[Any]):
    def __init__(self, post: KurofudaPost, idx: int, rank: int, *, private_uid: int | None = None) -> None:
        c = rules.CARD_DEFS[rank]
        super().__init__(
            label=f"粛清: {c.rank}:{c.name}",
            emoji=c.emoji,
            style=discord.ButtonStyle.danger,
            row=0,
        )
        self._post = post
        self._idx = idx
        self._private_uid = private_uid

    async def callback(self, interaction: discord.Interaction) -> None:
        uid = interaction.user.id
        if self._private_uid is not None:
            await _handle_action(
                interaction,
                self._post,
                self._private_uid,
                self._post.match.pick_purge_target(uid, self._idx),
            )
            return
        if not interaction.response.is_done():
            await interaction.response.defer()
        res = await self._post.match.pick_purge_target(uid, self._idx)
        if not res.ok:
            await ui.reply_error(interaction, res.error or "操作できません。", title="操作できません")


class _StrategistPickButton(discord.ui.Button["KurofudaActionView"]):
    def __init__(self, post: KurofudaPost, uid: int, idx: int, rank: int) -> None:
        c = rules.CARD_DEFS[rank]
        super().__init__(
            label=f"残す: {c.rank}:{c.name}",
            emoji=c.emoji,
            style=discord.ButtonStyle.success,
            row=0,
        )
        self._post = post
        self._uid = uid
        self._idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        await _handle_action(
            interaction, self._post, self._uid, self._post.match.pick_strategist_card(self._uid, self._idx)
        )


class _ForfeitButton(discord.ui.Button["KurofudaActionView"]):
    def __init__(self, post: KurofudaPost, uid: int) -> None:
        super().__init__(label="降参する", emoji="🏳️", style=discord.ButtonStyle.danger, row=1)
        self._post = post
        self._uid = uid

    async def callback(self, interaction: discord.Interaction) -> None:
        await _handle_action(interaction, self._post, self._uid, self._post.match.forfeit(self._uid))


class _RefreshHandButton(discord.ui.Button["KurofudaActionView"]):
    def __init__(self, post: KurofudaPost, uid: int) -> None:
        super().__init__(label="更新", emoji="🔄", style=discord.ButtonStyle.secondary, row=1)
        self._post = post
        self._uid = uid

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self._post.build_hand_view(self._uid)
        await ui.safe_edit_message(interaction, embed=embeds.hand_embed(self._post.match, self._uid), view=view)
        if interaction.message is not None:
            self._post.register_hand_message(self._uid, interaction.message, view)


class KurofudaActionView(discord.ui.View):
    """本人のみ操作できる Ephemeral 手札・アクション View。"""

    def __init__(self, post: KurofudaPost, uid: int) -> None:
        super().__init__(timeout=max(180.0, post.match.turn_seconds * 2))
        self.post = post
        self.match = post.match
        self.uid = uid
        game = self.match.game
        if game is None or self.match.stage != engine.STAGE_PLAYING:
            return
        if game.active_uid == uid:
            self._build_active_controls(game)
        self.add_item(_RefreshHandButton(post, uid))
        self.add_item(_ForfeitButton(post, uid))

    def _build_active_controls(self, game: rules.KurofudaGame) -> None:
        if game.phase == rules.PHASE_TURN:
            for idx, rank in enumerate(game.hands[self.uid]):
                self.add_item(_PlayCardButton(self.post, self.uid, idx, rank))
            return
        if game.phase == rules.PHASE_INTERROGATION:
            self.add_item(_BlacksuitGuessSelect(self.post, self.uid))
            return
        if game.phase == rules.PHASE_COLLECT_PICK:
            self.add_item(_CollectorPickButton(self.post, self.uid, 0))
            self.add_item(_CollectorPickButton(self.post, self.uid, 1))
            return
        if game.phase == rules.PHASE_PURGE_PICK:
            for idx, rank in enumerate(game.pending_target_cards):
                self.add_item(_PurgePickButton(self.post, idx, rank, private_uid=self.uid))
            return
        if game.phase == rules.PHASE_STRATEGIST_PICK:
            for idx, rank in enumerate(game.strategist_choices):
                self.add_item(_StrategistPickButton(self.post, self.uid, idx, rank))


async def _send_hand_panel(interaction: discord.Interaction, post: KurofudaPost, uid: int) -> None:
    view = post.build_hand_view(uid)
    embed = embeds.hand_embed(post.match, uid)
    if interaction.response.is_done():
        try:
            sent = await interaction.followup.send(
                embed=embed,
                view=view if view is not None else discord.utils.MISSING,
                ephemeral=True,
                wait=True,
            )
            post.register_hand_message(uid, sent, view)
        except discord.HTTPException:
            if view is not None:
                view.stop()
        return
    if view is not None:
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=True)
    try:
        post.register_hand_message(uid, await interaction.original_response(), view)
    except discord.HTTPException:
        pass


async def _send_board_and_hand_pair(interaction: discord.Interaction, post: KurofudaPost, uid: int) -> None:
    """参加者に「盤面(Ephemeral) → 手札(Ephemeral)」のセットを隙間なく連続送信して登録する。"""
    bview = post.build_board_view(uid)
    bembed = embeds.ephemeral_board_embed(post.match)
    if interaction.response.is_done():
        try:
            bmsg = await interaction.followup.send(
                embed=bembed,
                view=bview if bview is not None else discord.utils.MISSING,
                ephemeral=True,
                wait=True,
            )
            post.register_board_message(uid, bmsg, bview)
        except discord.HTTPException:
            if bview is not None:
                bview.stop()
    else:
        if bview is not None:
            await interaction.response.send_message(embed=bembed, view=bview, ephemeral=True)
        else:
            await interaction.response.send_message(embed=bembed, ephemeral=True)
        try:
            post.register_board_message(uid, await interaction.original_response(), bview)
        except discord.HTTPException:
            pass
    hview = post.build_hand_view(uid)
    hembed = embeds.hand_embed(post.match, uid)
    try:
        hmsg = await interaction.followup.send(
            embed=hembed,
            view=hview if hview is not None else discord.utils.MISSING,
            ephemeral=True,
            wait=True,
        )
        post.register_hand_message(uid, hmsg, hview)
    except discord.HTTPException:
        if hview is not None:
            hview.stop()


class KurofudaBoardView(discord.ui.View):
    """各自の Ephemeral 盤面メッセージに付与する View。"""

    def __init__(self, post: KurofudaPost, *, spectator: bool = False) -> None:
        super().__init__(timeout=None)
        self.post = post
        self.match = post.match
        self._spectator = spectator
        if spectator:
            self.remove_item(self.open_hand)
            return
        game = self.match.game
        if game is not None and self.match.stage == engine.STAGE_PLAYING and game.phase == rules.PHASE_PURGE_PICK:
            for idx, rank in enumerate(game.pending_target_cards):
                self.add_item(_PurgePickButton(post, idx, rank))

    @discord.ui.button(label="手札を再表示", emoji="🖐️", style=discord.ButtonStyle.primary, row=1)
    async def open_hand(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        uid = interaction.user.id
        if uid not in self.match.seats:
            await ui.reply_error(interaction, "この対戦の参加者ではありません。", title="確認できません")
            return
        await _send_hand_panel(interaction, self.post, uid)

    @discord.ui.button(label="ルール", emoji="❓", style=discord.ButtonStyle.secondary, row=1)
    async def show_guide(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.send_message(embed=embeds.guide_embed(), ephemeral=True)


class KurofudaLobbyActiveView(discord.ui.View):
    """対局中に元チャンネルのロビー投稿へ置く View（閉じた時の再表示・観戦用）。"""

    def __init__(self, post: KurofudaPost) -> None:
        super().__init__(timeout=None)
        self.post = post
        self.match = post.match

    @discord.ui.button(label="盤面・手札を表示", emoji="🖐️", style=discord.ButtonStyle.primary)
    async def reopen_pair(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        uid = interaction.user.id
        if uid in self.match.seats:
            await _send_board_and_hand_pair(interaction, self.post, uid)
            return
        bview = self.post.build_board_view(uid)
        bembed = embeds.ephemeral_board_embed(self.match)
        if bview is not None:
            await interaction.response.send_message(embed=bembed, view=bview, ephemeral=True)
        else:
            await interaction.response.send_message(embed=bembed, ephemeral=True)
        try:
            self.post.register_board_message(uid, await interaction.original_response(), bview)
        except discord.HTTPException:
            pass

    @discord.ui.button(label="ルール", emoji="❓", style=discord.ButtonStyle.secondary)
    async def guide_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.send_message(embed=embeds.guide_embed(), ephemeral=True)


class KurofudaLobbyView(discord.ui.View):
    """対戦相手募集ロビー View。"""

    def __init__(self, post: KurofudaPost) -> None:
        super().__init__(timeout=None)
        self.post = post
        self.match = post.match

    @discord.ui.button(label="対戦に参加", emoji="⚔️", style=discord.ButtonStyle.primary)
    async def join_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        if not await approval_guard.allow_component(
            interaction,
            self.match.deps.guild_repo,
            self.match.deps.config,
            title="使えません",
            text="このサーバーでは、いまは遊べません。",
        ):
            return
        uid = interaction.user.id
        name = getattr(interaction.user, "display_name", "") or ""
        err = await self.match.join(uid, name)
        if err is not None:
            await ui.reply_error(interaction, err, title="参加できません")
            return
        # 募集先にも「盤面(Eph) → 手札(Eph)」のセットを連続追記（募集元と完全統一）
        await _send_board_and_hand_pair(interaction, self.post, uid)

    @discord.ui.button(label="ルール", emoji="❓", style=discord.ButtonStyle.secondary)
    async def guide_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.send_message(embed=embeds.guide_embed(), ephemeral=True)

    @discord.ui.button(label="キャンセル", emoji="❌", style=discord.ButtonStyle.danger)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        ok, err = await self.match.cancel(interaction.user.id)
        if not ok:
            await ui.reply_error(interaction, err, title="キャンセルできません")
            return
        await interaction.response.defer()


class KurofudaPost:
    """募集専用ロビー（公開）と、各自の Ephemeral「盤面＋手札」ペアを同期更新する。"""

    def __init__(self, match: KurofudaMatch) -> None:
        self.match = match
        self.lobby_message: Any = None
        # Interaction の token は15分で切れるので、Bot の token で編集できる同じ投稿の参照も持つ
        self.lobby_fallback: Any = None
        self.lobby_view: KurofudaLobbyView = KurofudaLobbyView(self)
        self.lobby_active_view: KurofudaLobbyActiveView | None = None
        self.board_messages: dict[int, Any] = {}
        self.board_views: dict[int, KurofudaBoardView] = {}
        self.hand_messages: dict[int, Any] = {}
        self.hand_views: dict[int, KurofudaActionView] = {}

    def _stop_board_view(self, uid: int) -> None:
        old = self.board_views.pop(uid, None)
        if old is not None:
            old.stop()

    def _stop_hand_view(self, uid: int) -> None:
        old = self.hand_views.pop(uid, None)
        if old is not None:
            old.stop()

    def build_board_view(self, uid: int) -> KurofudaBoardView | None:
        if self.match.stage != engine.STAGE_PLAYING:
            return None
        return KurofudaBoardView(self, spectator=uid not in self.match.seats)

    def build_hand_view(self, uid: int) -> KurofudaActionView | None:
        if self.match.stage != engine.STAGE_PLAYING or uid not in self.match.seats:
            return None
        return KurofudaActionView(self, uid)

    def register_board_message(self, uid: int, msg: Any, view: KurofudaBoardView | None) -> None:
        self._stop_board_view(uid)
        self.board_messages[uid] = msg
        if view is not None:
            self.board_views[uid] = view

    def register_hand_message(self, uid: int, msg: Any, view: KurofudaActionView | None) -> None:
        self._stop_hand_view(uid)
        self.hand_messages[uid] = msg
        if view is not None:
            self.hand_views[uid] = view

    def _lobby_embed_and_view(self) -> tuple[discord.Embed, discord.ui.View | None]:
        if self.match.stage == engine.STAGE_LOBBY:
            return embeds.lobby_embed(self.match), self.lobby_view
        self.lobby_view.stop()
        if self.match.stage == engine.STAGE_PLAYING:
            if self.lobby_active_view is None:
                self.lobby_active_view = KurofudaLobbyActiveView(self)
            return embeds.lobby_matched_embed(self.match, finished=False), self.lobby_active_view
        if self.lobby_active_view is not None:
            self.lobby_active_view.stop()
            self.lobby_active_view = None
        return embeds.board_embed(self.match), None

    async def refresh_board(self, uid: int) -> bool:
        msg = self.board_messages.get(uid)
        if msg is None:
            return False
        self._stop_board_view(uid)
        view = self.build_board_view(uid)
        try:
            await msg.edit(embed=embeds.ephemeral_board_embed(self.match), view=view)
        except discord.HTTPException as exc:
            _log.warning("黒札 盤面パネル更新に失敗: %r", exc)
            self.board_messages.pop(uid, None)
            if view is not None:
                view.stop()
            return False
        if view is not None:
            self.board_views[uid] = view
        return True

    async def refresh_hand(self, uid: int, *, notice: str = "") -> bool:
        msg = self.hand_messages.get(uid)
        if msg is None:
            return False
        self._stop_hand_view(uid)
        view = self.build_hand_view(uid)
        try:
            await msg.edit(embed=embeds.hand_embed(self.match, uid, notice=notice), view=view)
        except discord.HTTPException as exc:
            _log.warning("黒札 手札パネル更新に失敗: %r", exc)
            self.hand_messages.pop(uid, None)
            if view is not None:
                view.stop()
            return False
        if view is not None:
            self.hand_views[uid] = view
        return True

    async def _edit_lobby(self, embed: discord.Embed, view: discord.ui.View | None) -> None:
        try:
            await self.lobby_message.edit(embed=embed, view=view)
            return
        except discord.HTTPException as exc:
            if self.lobby_fallback is None:
                _log.warning("黒札 募集投稿の更新に失敗: %r", exc)
                return
        try:
            await self.lobby_fallback.edit(embed=embed, view=view)
        except discord.HTTPException as exc:
            _log.warning("黒札 募集投稿の更新に失敗: %r", exc)

    async def __call__(self, match: KurofudaMatch) -> None:
        if self.lobby_message is not None:
            lembed, lview = self._lobby_embed_and_view()
            await self._edit_lobby(lembed, lview)
        for uid in list(self.board_messages):
            await self.refresh_board(uid)
        for uid in list(self.hand_messages):
            await self.refresh_hand(uid)


async def open_kurofuda(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    bet: int,
    join_seconds: int | None = None,
) -> KurofudaMatch | None:
    """`/カジノ 黒札` の入口（ロビー → 盤面(Eph) → 手札(Eph) の 3 パネルを連続送信）。"""
    ctx = await start_game(interaction, deps, bet, engine.GAME)
    if ctx is None:
        return None
    match = KurofudaMatch(deps, ctx.guild_id, bet, ctx.user_id, join_seconds)
    match.seat_host(ctx)
    post = KurofudaPost(match)
    try:
        await ui.send_pre_edited(
            interaction,
            embed=embeds.lobby_embed(match),
            view=post.lobby_view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        post.lobby_message = await interaction.original_response()
        channel: Any = getattr(interaction, "channel", None)
        message_id = getattr(post.lobby_message, "id", None)
        if message_id is not None and hasattr(channel, "get_partial_message"):
            post.lobby_fallback = channel.get_partial_message(message_id)
    except Exception:
        ctx.abort()
        raise
    try:
        bmsg = await interaction.followup.send(
            embed=embeds.ephemeral_board_embed(match),
            ephemeral=True,
            wait=True,
        )
        post.register_board_message(ctx.user_id, bmsg, None)
        hmsg = await interaction.followup.send(
            embed=embeds.hand_embed(match, ctx.user_id),
            ephemeral=True,
            wait=True,
        )
        post.register_hand_message(ctx.user_id, hmsg, None)
    except discord.HTTPException as exc:
        _log.warning("黒札 募集主の非公開パネル初期表示に失敗: %r", exc)
    match.add_listener(post)
    match.schedule_lobby_timeout()
    return match
