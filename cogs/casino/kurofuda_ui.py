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
from cogs.casino.visuals import render_kurofuda_board, render_kurofuda_hand
from cogs.shared import approval_guard, ui
from domain.games import kurofuda as rules

_log = logging.getLogger(__name__)


def _remaining_counts(game: rules.KurofudaGame) -> dict[int, int]:
    used = dict.fromkeys(rules.ALL_RANKS, 0)
    for ds in game.discards.values():
        for c in ds:
            used[c] += 1
    return {r: rules.CARD_DEFS[r].count - used[r] for r in rules.ALL_RANKS}


def _board_bytes(
    match: KurofudaMatch,
    *,
    viewer_uid: int | None = None,
    god_view: bool = False,
) -> bytes | None:
    if match.game is None or match.stage not in (engine.STAGE_PLAYING, engine.STAGE_DONE):
        return None
    names = {u: match.name_of(u) for u in match.game.players}
    return render_kurofuda_board(
        match.game,
        names,
        match.bet,
        viewer_uid=viewer_uid,
        god_view=god_view,
        animated=(match.game.total_debtor_discards() >= 1),
    )


def _hand_bytes(match: KurofudaMatch, uid: int) -> bytes | None:
    if match.game is None or match.stage != engine.STAGE_PLAYING:
        return _board_bytes(match, viewer_uid=uid)
    names = {u: match.name_of(u) for u in match.game.players}
    return render_kurofuda_hand(
        match.game,
        names,
        uid,
        match.bet,
        animated=(match.game.total_debtor_discards() >= 1),
    )


def _attach_board_png(
    emb: discord.Embed,
    match: KurofudaMatch,
    *,
    viewer_uid: int | None = None,
    god_view: bool = False,
    filename: str = "kurofuda_board.webp",
) -> discord.File | None:
    img_bytes = _board_bytes(match, viewer_uid=viewer_uid, god_view=god_view)
    return ui.attach_embed_image(emb, img_bytes, filename)


def _attach_hand_png(emb: discord.Embed, match: KurofudaMatch, uid: int) -> discord.File | None:
    img_bytes = _hand_bytes(match, uid)
    return ui.attach_embed_image(emb, img_bytes, "kurofuda_hand.webp")


def _resolve_file(
    emb: discord.Embed, img_bytes: bytes | None, filename: str, prev: bytes | None
) -> discord.File | None:
    if img_bytes is not None and img_bytes == prev:
        ui.keep_embed_image(emb, filename)
        return None
    return ui.attach_embed_image(emb, img_bytes, filename)


async def _handle_action(
    interaction: discord.Interaction,
    post: KurofudaPost,
    uid: int,
    coro: Awaitable[rules.KurofudaActionResult],
) -> None:
    """操作前に defer し、エンジン側の通知で公開ロビー＋全員の統合パネル＋観戦パネルを自動更新する。"""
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
        emb = embeds.hand_embed(post.match, uid, notice=notice, spectator_count=post.spectator_count)
        hfile = _attach_hand_png(emb, post.match, uid)
        sent = await ui.followup_with_file(
            interaction,
            embed=emb,
            view=view if view is not None else discord.utils.MISSING,
            file=hfile,
            ephemeral=True,
            wait=True,
        )
        post.register_hand_message(uid, sent, view)
    except discord.HTTPException as exc:
        _log.warning("黒札 統合パネルの再表示に失敗: %r", exc)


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


class _TargetPickButton(discord.ui.Button["KurofudaActionView"]):
    def __init__(self, post: KurofudaPost, uid: int, target_uid: int) -> None:
        label = post.match.name_of(target_uid)[:70]
        super().__init__(label=label, emoji="🎯", style=discord.ButtonStyle.primary, row=0)
        self._post = post
        self._uid = uid
        self._target_uid = target_uid

    async def callback(self, interaction: discord.Interaction) -> None:
        await _handle_action(
            interaction, self._post, self._uid, self._post.match.pick_target(self._uid, self._target_uid)
        )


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
        if self.label == "降参する":  # 札のボタンの近くにあり、押し間違えると賭け金を失うので、2回押してもらう
            self.label = "もう一度押すと、降参します"
            await ui.safe_edit_message(interaction, view=self.view)
            return
        await _handle_action(interaction, self._post, self._uid, self._post.match.forfeit(self._uid))


class _RefreshHandButton(discord.ui.Button["KurofudaActionView"]):
    def __init__(self, post: KurofudaPost, uid: int) -> None:
        super().__init__(label="更新", emoji="🔄", style=discord.ButtonStyle.secondary, row=1)
        self._post = post
        self._uid = uid

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self._post.build_hand_view(self._uid)
        emb = embeds.hand_embed(self._post.match, self._uid, spectator_count=self._post.spectator_count)
        hfile = _attach_hand_png(emb, self._post.match, self._uid)
        await ui.safe_edit_message(
            interaction,
            embed=emb,
            view=view,
            attachments=[hfile] if hfile is not None else discord.utils.MISSING,
        )
        if interaction.message is not None:
            self._post.register_hand_message(self._uid, interaction.message, view)


class KurofudaActionView(discord.ui.View):
    """本人のみ操作できる統合 Ephemeral パネル（盤面＋手札）用 View。"""

    def __init__(self, post: KurofudaPost, uid: int) -> None:
        super().__init__(timeout=max(180.0, post.match.turn_seconds * 2))
        self.post = post
        self.match = post.match
        self.uid = uid
        game = self.match.game
        if game is None or self.match.stage != engine.STAGE_PLAYING:
            return
        alive = game.alive.get(uid, False)
        if alive and game.active_uid == uid:
            self._build_active_controls(game)
        self.add_item(_RefreshHandButton(post, uid))
        if alive:
            self.add_item(_ForfeitButton(post, uid))

    def _build_active_controls(self, game: rules.KurofudaGame) -> None:
        if game.phase == rules.PHASE_TURN:
            for idx, rank in enumerate(game.hands[self.uid]):
                self.add_item(_PlayCardButton(self.post, self.uid, idx, rank))
            return
        if game.phase == rules.PHASE_TARGET_PICK:
            for target_uid in game.valid_targets_for(self.uid):
                self.add_item(_TargetPickButton(self.post, self.uid, target_uid))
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
    embed = embeds.hand_embed(post.match, uid, spectator_count=post.spectator_count)
    hfile = _attach_hand_png(embed, post.match, uid)
    if interaction.response.is_done():
        try:
            sent = await ui.followup_with_file(
                interaction,
                embed=embed,
                view=view if view is not None else discord.utils.MISSING,
                file=hfile,
                ephemeral=True,
                wait=True,
            )
            post.register_hand_message(uid, sent, view)
        except discord.HTTPException:
            if view is not None:
                view.stop()
        return
    await ui.send_response_with_file(
        interaction,
        embed=embed,
        view=view if view is not None else discord.utils.MISSING,
        file=hfile,
        ephemeral=True,
    )
    try:
        post.register_hand_message(uid, await interaction.original_response(), view)
    except discord.HTTPException:
        pass


async def _send_spectator_god_panel(interaction: discord.Interaction, post: KurofudaPost, uid: int, name: str) -> None:
    if uid in post.match.seats:
        await ui.reply_error(
            interaction,
            "参加者は「盤面・手札を表示」から自分のパネルを開いてください（脱落後も観戦モードは自分のパネルに表示されます）。",
            title="観戦できません",
        )
        return
    post.spectator_names[uid] = name or f"<@{uid}>"
    embed = embeds.spectator_god_embed(post.match, spectator_names=post.spectator_name_list())
    sfile = _attach_board_png(embed, post.match, god_view=True, filename="kurofuda_god.webp")
    if interaction.response.is_done():
        try:
            sent = await ui.followup_with_file(interaction, embed=embed, file=sfile, ephemeral=True, wait=True)
            post.spectator_messages[uid] = sent
        except discord.HTTPException:
            return
    else:
        await ui.send_response_with_file(interaction, embed=embed, file=sfile, ephemeral=True)
        try:
            post.spectator_messages[uid] = await interaction.original_response()
        except discord.HTTPException:
            return
    await post.refresh_lobby_only()


class KurofudaLobbyActiveView(discord.ui.View):
    """対局中の公開盤面メッセージに置く View（再表示・神視点観戦・ルール）。"""

    def __init__(self, post: KurofudaPost) -> None:
        super().__init__(timeout=None)
        self.post = post
        self.match = post.match

    @discord.ui.button(label="盤面・手札を表示", emoji="🖐️", style=discord.ButtonStyle.primary)
    async def reopen_panel(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        uid = interaction.user.id
        if uid in self.match.seats:
            await _send_hand_panel(interaction, self.post, uid)
            return
        name = getattr(interaction.user, "display_name", "") or ""
        await _send_spectator_god_panel(interaction, self.post, uid, name)

    @discord.ui.button(label="観戦する", emoji="👁️", style=discord.ButtonStyle.secondary)
    async def spectate_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        name = getattr(interaction.user, "display_name", "") or ""
        await _send_spectator_god_panel(interaction, self.post, interaction.user.id, name)

    @discord.ui.button(label="ルール", emoji="❓", style=discord.ButtonStyle.secondary)
    async def guide_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.send_message(embed=embeds.guide_embed(), ephemeral=True)


class KurofudaLobbyView(discord.ui.View):
    """参加者募集ロビー View（規定人数 3 人以上のみ「始める」ボタンを表示）。"""

    def __init__(self, post: KurofudaPost) -> None:
        super().__init__(timeout=None)
        self.post = post
        self.match = post.match
        if self.match.target_players < 3:
            self.remove_item(self.start_btn)
        else:
            self.start_btn.disabled = len(self.match.seats) < rules.MIN_PLAYERS

    @discord.ui.button(label="参加する", emoji="⚔️", style=discord.ButtonStyle.primary)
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
        err, _started = await self.match.join(uid, name)
        if err is not None:
            await ui.reply_error(interaction, err, title="参加できません")
            return
        # 待機中・開始後いずれでも募集先へ統合 Ephemeral パネルを自動オープン
        await _send_hand_panel(interaction, self.post, uid)

    @discord.ui.button(label="席を立つ", emoji="🚪", style=discord.ButtonStyle.secondary)
    async def leave_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        ok, err = await self.match.leave(interaction.user.id)
        if not ok:
            await ui.reply_error(interaction, err, title="退出できません")
            return
        self.post.hand_messages.pop(interaction.user.id, None)
        await interaction.response.defer()

    @discord.ui.button(label="始める", emoji="▶️", style=discord.ButtonStyle.success)
    async def start_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        ok, err = await self.match.start_early(interaction.user.id)
        if not ok:
            await ui.reply_error(interaction, err, title="開始できません")
            return
        await interaction.response.defer()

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
    """募集専用ロビー（公開）と、各自の統合 Ephemeral パネル（盤面＋手札）・観戦盤面を同期更新する。"""

    def __init__(self, match: KurofudaMatch) -> None:
        self.match = match
        self.lobby_message: Any = None
        # Interaction の token は15分で切れるので、Bot の token で編集できる同じ投稿の参照も持つ
        self.lobby_fallback: Any = None
        self.lobby_view: KurofudaLobbyView = KurofudaLobbyView(self)
        self.lobby_active_view: KurofudaLobbyActiveView | None = None
        self.hand_messages: dict[int, Any] = {}
        self.hand_views: dict[int, KurofudaActionView] = {}
        self.spectator_messages: dict[int, Any] = {}
        self.spectator_names: dict[int, str] = {}
        self._last_lobby_img: bytes | None = None
        self._last_hand_img: dict[int, bytes] = {}
        self._last_spectator_img: dict[int, bytes] = {}

    @property
    def spectator_count(self) -> int:
        return len(self.spectator_names)

    def spectator_name_list(self) -> tuple[str, ...]:
        return tuple(self.spectator_names.values())

    def _stop_hand_view(self, uid: int) -> None:
        old = self.hand_views.pop(uid, None)
        if old is not None:
            old.stop()

    def build_hand_view(self, uid: int) -> KurofudaActionView | None:
        if self.match.stage != engine.STAGE_PLAYING or uid not in self.match.seats:
            return None
        return KurofudaActionView(self, uid)

    def register_hand_message(self, uid: int, msg: Any, view: KurofudaActionView | None) -> None:
        self._stop_hand_view(uid)
        self.hand_messages[uid] = msg
        if view is not None:
            self.hand_views[uid] = view

    def _lobby_embed_and_view(self) -> tuple[discord.Embed, discord.ui.View | None]:
        if self.match.stage == engine.STAGE_LOBBY:
            self.lobby_view.stop()
            self.lobby_view = KurofudaLobbyView(self)
            return embeds.lobby_embed(self.match), self.lobby_view
        self.lobby_view.stop()
        if self.match.stage == engine.STAGE_PLAYING:
            if self.lobby_active_view is None:
                self.lobby_active_view = KurofudaLobbyActiveView(self)
            return (
                embeds.board_embed(
                    self.match,
                    spectator_count=self.spectator_count,
                    spectator_names=self.spectator_name_list(),
                ),
                self.lobby_active_view,
            )
        if self.lobby_active_view is not None:
            self.lobby_active_view.stop()
            self.lobby_active_view = None
        return (
            embeds.board_embed(
                self.match,
                spectator_count=self.spectator_count,
                spectator_names=self.spectator_name_list(),
            ),
            None,
        )

    async def refresh_hand(self, uid: int, *, notice: str = "") -> bool:
        msg = self.hand_messages.get(uid)
        if msg is None:
            return False
        self._stop_hand_view(uid)
        view = self.build_hand_view(uid)
        try:
            emb = embeds.hand_embed(self.match, uid, notice=notice, spectator_count=self.spectator_count)
            hbytes = _hand_bytes(self.match, uid)
            hfile = _resolve_file(emb, hbytes, "kurofuda_hand.webp", self._last_hand_img.get(uid))
            keep_h = hfile is None and hbytes is not None
            if hbytes is not None:
                self._last_hand_img[uid] = hbytes
            await ui.edit_message_with_file(msg, embed=emb, view=view, file=hfile, keep_attachment=keep_h)
        except discord.HTTPException as exc:
            _log.warning("黒札 統合パネル更新に失敗: %r", exc)
            self.hand_messages.pop(uid, None)
            if view is not None:
                view.stop()
            return False
        if view is not None:
            self.hand_views[uid] = view
        return True

    async def _refresh_spectator(self, uid: int) -> None:
        msg = self.spectator_messages.get(uid)
        if msg is None:
            return
        try:
            emb = embeds.spectator_god_embed(self.match, spectator_names=self.spectator_name_list())
            sbytes = _board_bytes(self.match, god_view=True)
            sfile = _resolve_file(emb, sbytes, "kurofuda_god.webp", self._last_spectator_img.get(uid))
            keep_s = sfile is None and sbytes is not None
            if sbytes is not None:
                self._last_spectator_img[uid] = sbytes
            await ui.edit_message_with_file(msg, embed=emb, view=None, file=sfile, keep_attachment=keep_s)
        except discord.HTTPException as exc:
            _log.warning("黒札 神視点観戦パネル更新に失敗: %r", exc)
            self.spectator_messages.pop(uid, None)

    async def _edit_lobby(self, embed: discord.Embed, view: discord.ui.View | None) -> None:
        bbytes = _board_bytes(self.match)
        bfile = _resolve_file(embed, bbytes, "kurofuda_board.webp", self._last_lobby_img)
        keep_b = bfile is None and bbytes is not None
        if bbytes is not None:
            self._last_lobby_img = bbytes
        try:
            await ui.edit_message_with_file(
                self.lobby_message, embed=embed, view=view, file=bfile, keep_attachment=keep_b
            )
            return
        except discord.HTTPException as exc:
            if self.lobby_fallback is None:
                _log.warning("黒札 募集投稿の更新に失敗: %r", exc)
                return
        try:
            bfile2 = ui.attach_embed_image(embed, bbytes, "kurofuda_board.webp") if bbytes is not None else None
            await ui.edit_message_with_file(self.lobby_fallback, embed=embed, view=view, file=bfile2)
        except discord.HTTPException as exc:
            _log.warning("黒札 募集投稿の更新に失敗: %r", exc)

    async def refresh_lobby_only(self) -> None:
        if self.lobby_message is None:
            return
        lembed, lview = self._lobby_embed_and_view()
        await self._edit_lobby(lembed, lview)

    async def __call__(self, match: KurofudaMatch) -> None:
        await self.refresh_lobby_only()
        for uid in list(self.hand_messages):
            await self.refresh_hand(uid)
        for uid in list(self.spectator_messages):
            await self._refresh_spectator(uid)


async def open_kurofuda(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    bet: int,
    join_seconds: int | None = None,
    *,
    target_players: int | None = None,
) -> KurofudaMatch | None:
    """`/カジノ 黒札` の入口（公開ロビー → 募集主の統合パネル(Eph) を連続送信）。"""
    ctx = await start_game(interaction, deps, bet, engine.GAME)
    if ctx is None:
        return None
    match = KurofudaMatch(
        deps,
        ctx.guild_id,
        bet,
        ctx.user_id,
        join_seconds,
        target_players=target_players,
    )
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
        hmsg = await interaction.followup.send(
            embed=embeds.hand_embed(match, ctx.user_id),
            ephemeral=True,
            wait=True,
        )
        post.register_hand_message(ctx.user_id, hmsg, None)
    except discord.HTTPException as exc:
        _log.warning("黒札 募集主の統合パネル初期表示に失敗: %r", exc)
    match.add_listener(post)
    match.schedule_lobby_timeout()
    return match
