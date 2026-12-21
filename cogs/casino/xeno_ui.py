"""XENO（`/カジノ xeno`）の Discord View・操作パネル・入口。"""

from __future__ import annotations

import logging
from typing import Any

import discord

from cogs.casino import xeno_embeds as embeds
from cogs.casino import xeno_engine as engine
from cogs.casino.common import CasinoDeps, start_game
from cogs.casino.xeno_engine import XenoMatch
from cogs.shared import approval_guard, ui
from domain.games import xeno as rules

_log = logging.getLogger(__name__)


def _remaining_counts(game: rules.XenoGame) -> dict[int, int]:
    used = dict.fromkeys(rules.ALL_RANKS, 0)
    for ds in game.discards.values():
        for c in ds:
            used[c] += 1
    return {r: rules.CARD_DEFS[r].count - used[r] for r in rules.ALL_RANKS}


async def _refresh_action_view(
    interaction: discord.Interaction,
    match: XenoMatch,
    uid: int,
    res: rules.XenoActionResult,
) -> None:
    if not res.ok:
        await ui.reply_error(interaction, res.error or "操作できません。", title="操作できません")
        return
    notice = res.private_message or res.message
    view = XenoActionView(match, uid) if match.stage == engine.STAGE_PLAYING else None
    await ui.safe_edit_message(interaction, embed=embeds.hand_embed(match, uid, notice=notice), view=view)


class _PlayCardButton(discord.ui.Button["XenoActionView"]):
    def __init__(self, match: XenoMatch, uid: int, idx: int, rank: int) -> None:
        c = rules.CARD_DEFS[rank]
        disabled = rank == rules.RANK_HERO or not match.game or not match.game.can_play_index(uid, idx)
        super().__init__(
            label=f"出す: {c.rank}:{c.name}",
            emoji=c.emoji,
            style=discord.ButtonStyle.secondary if disabled else discord.ButtonStyle.primary,
            disabled=disabled,
            row=0,
        )
        self._match = match
        self._uid = uid
        self._idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        res = await self._match.play_card(self._uid, self._idx)
        await _refresh_action_view(interaction, self._match, self._uid, res)


class _SoldierGuessSelect(discord.ui.Select["XenoActionView"]):
    def __init__(self, match: XenoMatch, uid: int) -> None:
        assert match.game is not None
        rem = _remaining_counts(match.game)
        options = [
            discord.SelectOption(
                label=f"{rules.CARD_DEFS[r].rank}: {rules.CARD_DEFS[r].name}（未公開 {rem[r]}枚）",
                value=str(r),
                emoji=rules.CARD_DEFS[r].emoji,
            )
            for r in rules.ALL_RANKS
        ]
        super().__init__(placeholder="相手の手札と思う番号（1〜10）を宣言…", options=options, row=0)
        self._match = match
        self._uid = uid

    async def callback(self, interaction: discord.Interaction) -> None:
        rank = int(self.values[0])
        res = await self._match.guess_soldier(self._uid, rank)
        await _refresh_action_view(interaction, self._match, self._uid, res)


class _ReaperPickButton(discord.ui.Button["XenoActionView"]):
    def __init__(self, match: XenoMatch, uid: int, idx: int) -> None:
        label = "A の札を捨てさせる" if idx == 0 else "B の札を捨てさせる"
        super().__init__(label=label, emoji="💀", style=discord.ButtonStyle.danger, row=0)
        self._match = match
        self._uid = uid
        self._idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        res = await self._match.pick_reaper_target(self._uid, self._idx)
        await _refresh_action_view(interaction, self._match, self._uid, res)


class _ExecutionPickButton(discord.ui.Button[Any]):
    def __init__(self, match: XenoMatch, idx: int, rank: int, *, private_uid: int | None = None) -> None:
        c = rules.CARD_DEFS[rank]
        super().__init__(
            label=f"処刑: {c.rank}:{c.name}",
            emoji=c.emoji,
            style=discord.ButtonStyle.danger,
            row=0,
        )
        self._match = match
        self._idx = idx
        self._private_uid = private_uid

    async def callback(self, interaction: discord.Interaction) -> None:
        uid = interaction.user.id
        res = await self._match.pick_execution_target(uid, self._idx)
        if self._private_uid is not None:
            await _refresh_action_view(interaction, self._match, self._private_uid, res)
            return
        if not res.ok:
            await ui.reply_error(interaction, res.error or "操作できません。", title="操作できません")
            return
        await interaction.response.defer()


class _SagePickButton(discord.ui.Button["XenoActionView"]):
    def __init__(self, match: XenoMatch, uid: int, idx: int, rank: int) -> None:
        c = rules.CARD_DEFS[rank]
        super().__init__(
            label=f"残す: {c.rank}:{c.name}",
            emoji=c.emoji,
            style=discord.ButtonStyle.success,
            row=0,
        )
        self._match = match
        self._uid = uid
        self._idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        res = await self._match.pick_sage_card(self._uid, self._idx)
        await _refresh_action_view(interaction, self._match, self._uid, res)


class _ForfeitButton(discord.ui.Button["XenoActionView"]):
    def __init__(self, match: XenoMatch, uid: int) -> None:
        super().__init__(label="降参する", emoji="🏳️", style=discord.ButtonStyle.danger, row=1)
        self._match = match
        self._uid = uid

    async def callback(self, interaction: discord.Interaction) -> None:
        res = await self._match.forfeit(self._uid)
        if not res.ok:
            await ui.reply_error(interaction, res.error or "降参できません。", title="操作できません")
            return
        await ui.safe_edit_message(
            interaction,
            embed=ui.embed("🏳️ XENO — 降参しました", "降参を宣言し、対戦を終了しました。", ui.DARK),
            view=None,
        )


class _RefreshHandButton(discord.ui.Button["XenoActionView"]):
    def __init__(self, match: XenoMatch, uid: int) -> None:
        super().__init__(label="更新", emoji="🔄", style=discord.ButtonStyle.secondary, row=1)
        self._match = match
        self._uid = uid

    async def callback(self, interaction: discord.Interaction) -> None:
        view = XenoActionView(self._match, self._uid) if self._match.stage == engine.STAGE_PLAYING else None
        await ui.safe_edit_message(interaction, embed=embeds.hand_embed(self._match, self._uid), view=view)


class XenoActionView(discord.ui.View):
    """本人のみ操作できる Ephemeral 手札・アクション View。"""

    def __init__(self, match: XenoMatch, uid: int) -> None:
        super().__init__(timeout=max(180.0, match.turn_seconds * 2))
        self.match = match
        self.uid = uid
        game = match.game
        if game is None or match.stage != engine.STAGE_PLAYING:
            return
        if game.active_uid == uid:
            self._build_active_controls(game)
        self.add_item(_RefreshHandButton(match, uid))
        self.add_item(_ForfeitButton(match, uid))

    def _build_active_controls(self, game: rules.XenoGame) -> None:
        if game.phase == rules.PHASE_TURN:
            for idx, rank in enumerate(game.hands[self.uid]):
                self.add_item(_PlayCardButton(self.match, self.uid, idx, rank))
            return
        if game.phase == rules.PHASE_SOLDIER_GUESS:
            self.add_item(_SoldierGuessSelect(self.match, self.uid))
            return
        if game.phase == rules.PHASE_REAPER_PICK:
            self.add_item(_ReaperPickButton(self.match, self.uid, 0))
            self.add_item(_ReaperPickButton(self.match, self.uid, 1))
            return
        if game.phase == rules.PHASE_EXECUTION_PICK:
            for idx, rank in enumerate(game.pending_target_cards):
                self.add_item(_ExecutionPickButton(self.match, idx, rank, private_uid=self.uid))
            return
        if game.phase == rules.PHASE_SAGE_PICK:
            for idx, rank in enumerate(game.sage_choices):
                self.add_item(_SagePickButton(self.match, self.uid, idx, rank))


class XenoBoardView(discord.ui.View):
    """公開盤面メッセージに付与する View。"""

    def __init__(self, match: XenoMatch) -> None:
        super().__init__(timeout=None)
        self.match = match
        game = match.game
        if game is not None and match.stage == engine.STAGE_PLAYING and game.phase == rules.PHASE_EXECUTION_PICK:
            for idx, rank in enumerate(game.pending_target_cards):
                self.add_item(_ExecutionPickButton(match, idx, rank))

    @discord.ui.button(label="手札 / 操作", emoji="🖐️", style=discord.ButtonStyle.primary, row=1)
    async def open_hand(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        uid = interaction.user.id
        if uid not in self.match.seats:
            await ui.reply_error(interaction, "この対戦の参加者ではありません。", title="確認できません")
            return
        if self.match.stage == engine.STAGE_PLAYING:
            await interaction.response.send_message(
                embed=embeds.hand_embed(self.match, uid),
                view=XenoActionView(self.match, uid),
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            embed=embeds.hand_embed(self.match, uid),
            ephemeral=True,
        )

    @discord.ui.button(label="ルール", emoji="❓", style=discord.ButtonStyle.secondary, row=1)
    async def show_guide(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.send_message(embed=embeds.guide_embed(), ephemeral=True)


class XenoLobbyView(discord.ui.View):
    """対戦相手募集ロビー View。"""

    def __init__(self, match: XenoMatch) -> None:
        super().__init__(timeout=None)
        self.match = match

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
        name = getattr(interaction.user, "display_name", "") or ""
        err = await self.match.join(interaction.user.id, name)
        if err is not None:
            await ui.reply_error(interaction, err, title="参加できません")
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


async def open_xeno(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    bet: int,
    join_seconds: int | None = None,
) -> None:
    """`/カジノ xeno` の入口。"""
    ctx = await start_game(interaction, deps, bet, engine.GAME)
    if ctx is None:
        return
    match = XenoMatch(deps, ctx.guild_id, bet, ctx.user_id, join_seconds)
    match.seat_host(ctx)

    lobby_view = XenoLobbyView(match)
    await interaction.response.send_message(embed=embeds.lobby_embed(match), view=lobby_view)
    message = await interaction.original_response()

    async def _sync_message(m: XenoMatch) -> None:
        view: discord.ui.View | None
        if m.stage == engine.STAGE_LOBBY:
            view = lobby_view
        elif m.stage == engine.STAGE_PLAYING:
            view = XenoBoardView(m)
        else:
            view = None
        try:
            await message.edit(embed=embeds.board_embed(m), view=view)
        except discord.HTTPException as exc:
            _log.warning("XENO 盤面更新に失敗: %r", exc)

    match.add_listener(_sync_message)
    match.schedule_lobby_timeout()
