"""黒服狙撃（`/カジノ 黒服狙撃`）の Discord Embed と操作 UI。進行管理は cogs/casino/manhunt_engine.py。"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

import discord

from cogs.casino import manhunt_engine as engine
from cogs.casino.common import BeginFailure, CasinoDeps, start_game
from cogs.casino.manhunt_embeds import (
    guide_embed as guide_embed,
)
from cogs.casino.manhunt_embeds import (
    hider_embed as hider_embed,
)
from cogs.casino.manhunt_embeds import (
    history_embed as history_embed,
)
from cogs.casino.manhunt_embeds import (
    host_waiting_embed as host_waiting_embed,
)
from cogs.casino.manhunt_embeds import (
    lobby_embed as lobby_embed,
)
from cogs.casino.manhunt_embeds import (
    public_embed as public_embed,
)
from cogs.casino.manhunt_embeds import (
    result_embed as result_embed,
)
from cogs.casino.manhunt_embeds import (
    short_room as _short_room,
)
from cogs.casino.manhunt_engine import ManhuntMatch
from cogs.casino.visuals import render_manhunt_board
from cogs.shared import ui
from domain.games import manhunt as rules

_log = logging.getLogger(__name__)


async def _say(interaction: discord.Interaction, text: str) -> None:
    await ui.reply_text(interaction, text, ephemeral=True)


async def _handle_result(interaction: discord.Interaction, err: str | None) -> None:
    if err:
        await _say(interaction, err)


# --------------------------- 部品ボタン --------------------------- #
class ActionButton(discord.ui.Button[Any]):
    """コールバックをコンストラクタで受け取る汎用ボタン。"""

    def __init__(
        self,
        label: str,
        style: discord.ButtonStyle,
        row: int,
        handler: Callable[[discord.Interaction], Awaitable[None]],
        *,
        disabled: bool = False,
    ) -> None:
        super().__init__(label=label, style=style, row=row, disabled=disabled)
        self._handler = handler

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._handler(interaction)


# --------------------------- サブ操作パネル --------------------------- #
class ModifyCapacityView(discord.ui.View):
    """黒服の `modify_capacity` 選択パネル（+1 / -1）。"""

    def __init__(self, match: ManhuntMatch) -> None:
        super().__init__(timeout=45)
        self.match = match
        game = match.game
        next_rooms = game.next_rooms if game is not None else {}
        for rid in rules.ROOM_IDS:
            nr = next_rooms.get(rid)
            sr = _short_room(rid)
            occ = sum(1 for u in game.alive_units() if game.positions[u] == rid) if game is not None else 0
            if nr is not None:
                plus_cap = min(rules.CAPACITY_MOD_MAX, nr.capacity + 1)
                minus_cap = max(rules.CAPACITY_MOD_MIN, nr.capacity - 1)
                plus_lbl = f"{sr} 報{nr.reward} {nr.capacity}→{plus_cap} (現{occ}体)"
                minus_lbl = f"{sr} 報{nr.reward} {nr.capacity}→{minus_cap} (現{occ}体)"
            else:
                plus_lbl = f"{sr} +1"
                minus_lbl = f"{sr} -1"
            self.add_item(ActionButton(plus_lbl, discord.ButtonStyle.success, 0, self._make_handler(rid, 1)))
            self.add_item(ActionButton(minus_lbl, discord.ButtonStyle.danger, 1, self._make_handler(rid, -1)))

    def _make_handler(self, room_id: str, delta: int) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.guard_id:
                return await _say(interaction, "黒服専用の操作です。")
            await interaction.response.defer()
            err = await self.match.modify_capacity(interaction.user.id, room_id, delta)
            if err:
                return await ui.reply_error(interaction, err)
            self.stop()
            sign = "+1" if delta > 0 else "-1"
            await interaction.edit_original_response(
                content=f"🔧 次ターンの **{_short_room(room_id)}** の定員を **{sign}** 操作予約しました。",
                view=None,
            )

        return on_click


class ShootUnitView(discord.ui.View):
    """黒服の `shoot_unit` 対象選択パネル（α〜θ）。"""

    def __init__(self, match: ManhuntMatch) -> None:
        super().__init__(timeout=45)
        self.match = match
        assert match.game is not None
        game = match.game
        burst_counts = rules.unit_burst_counts(game.history)
        latest = game.latest_turn()
        latest_burst_units = {u for s in latest.summaries if s.burst for u in s.units} if latest else set()
        for idx, uid in enumerate(rules.UNIT_IDS):
            alive = uid in game.alive
            room = _short_room(game.positions[uid])
            cnt = burst_counts[uid]
            star = "★" if uid in latest_burst_units else ""
            burst_tag = f" {star}💥{cnt}" if cnt else ""
            label = f"🎯 {uid} {room}{burst_tag}" if alive else f"💀 {uid} (済)"
            self.add_item(
                ActionButton(
                    label,
                    discord.ButtonStyle.danger if alive else discord.ButtonStyle.secondary,
                    idx // 4,
                    self._make_handler(uid),
                    disabled=not alive,
                )
            )

    def _make_handler(self, unit_id: str) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.guard_id:
                return await _say(interaction, "黒服専用の操作です。")
            await interaction.response.defer()
            err = await self.match.shoot_unit(interaction.user.id, unit_id)
            if err:
                return await ui.reply_error(interaction, err)
            self.stop()
            await interaction.edit_original_response(
                content=f"🔫 `{unit_id}` を狙撃しました。公開パネルで結果を確認してください。",
                view=None,
            )

        return on_click


# --------------------------- 潜伏者専用パネル --------------------------- #
class HiderConsoleView(discord.ui.View):
    """潜伏者本人向けの Ephemeral 操作コンソール（移動 + レイズ操作）。"""

    def __init__(self, match: ManhuntMatch) -> None:
        super().__init__(timeout=600)
        self.match = match
        self.sync()

    def sync(self) -> None:
        self.clear_items()
        game = self.match.game
        if self.match.finished or game is None:
            return
        stay, left, right = game.hider_reachable()
        r_left, r_stay, r_right = game.rooms[left], game.rooms[stay], game.rooms[right]
        alive = game.alive_units()
        c_left = sum(1 for u in alive if game.positions[u] == left)
        c_stay = sum(1 for u in alive if game.positions[u] == stay)
        c_right = sum(1 for u in alive if game.positions[u] == right)
        can_move = self.match.stage == engine.STAGE_PLAYING and game.phase == rules.PHASE_MOVE
        lbl_left = (
            f"⬅️ 左 {_short_room(left)} 報{r_left.reward} 定{r_left.capacity} 現{c_left}"
            if can_move
            else f"⏳ 移動待ち ({_short_room(left)})"
        )
        lbl_stay = (
            f"⏺️ 留 {_short_room(stay)} 報{r_stay.reward} 定{r_stay.capacity} 現{c_stay}"
            if can_move
            else f"⏳ 移動待ち ({_short_room(stay)})"
        )
        lbl_right = (
            f"➡️ 右 {_short_room(right)} 報{r_right.reward} 定{r_right.capacity} 現{c_right}"
            if can_move
            else f"⏳ 移動待ち ({_short_room(right)})"
        )
        self.add_item(
            ActionButton(lbl_left, discord.ButtonStyle.primary, 0, self._move(rules.MOVE_LEFT), disabled=not can_move)
        )
        self.add_item(
            ActionButton(lbl_stay, discord.ButtonStyle.secondary, 0, self._move(rules.MOVE_STAY), disabled=not can_move)
        )
        self.add_item(
            ActionButton(lbl_right, discord.ButtonStyle.primary, 0, self._move(rules.MOVE_RIGHT), disabled=not can_move)
        )
        if game.phase == rules.PHASE_RAISE_RESPONSE and game.raise_by == rules.ROLE_GUARD:
            self.add_item(
                ActionButton(f"✅ コール（{game.bet_rate * 2}倍）", discord.ButtonStyle.success, 1, self._respond(True))
            )
            self.add_item(ActionButton("🏳️ フォールド", discord.ButtonStyle.danger, 1, self._respond(False)))
            self.add_item(ActionButton("❓ ルール", discord.ButtonStyle.secondary, 1, self._show_guide))
            return
        reserved = rules.ROLE_HIDER in game.raise_reservations
        can_reserve = (
            self.match.stage == engine.STAGE_PLAYING
            and game.phase in (rules.PHASE_MOVE, rules.PHASE_GUARD)
            and game.turn < rules.MAX_TURNS
            and not reserved
            and game.bet_rate * 2 <= rules.MAX_BET_RATE
        )
        lbl = "✅ 倍プッシュ予約済" if reserved else f"💰 次T倍プッシュ予約 ({game.bet_rate * 2}倍)"
        self.add_item(
            ActionButton(lbl, discord.ButtonStyle.danger, 1, self._reserve_double_bet, disabled=not can_reserve)
        )
        self.add_item(ActionButton("❓ ルール", discord.ButtonStyle.secondary, 1, self._show_guide))

    def _move(self, move_kind: str) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.hider_id:
                return await _say(interaction, "潜伏者専用の操作です。")
            await interaction.response.defer()
            await _handle_result(interaction, await self.match.submit_hider_move(interaction.user.id, move_kind))

        return on_click

    async def _reserve_double_bet(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.match.hider_id:
            return await _say(interaction, "潜伏者専用の操作です。")
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.reserve_double_bet(interaction.user.id))

    def _respond(self, call: bool) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.hider_id:
                return await _say(interaction, "潜伏者専用の操作です。")
            await interaction.response.defer()
            await _handle_result(interaction, await self.match.respond_raise(interaction.user.id, call))

        return on_click

    async def _show_guide(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=guide_embed(), ephemeral=True)


# --------------------------- 共有チャンネル操作パネル --------------------------- #
class LobbyView(discord.ui.View):
    """対戦募集中の View（参加 / 取消）。"""

    def __init__(self, match: ManhuntMatch, post: "MatchPost") -> None:
        super().__init__(timeout=match.join_seconds + 30)
        self.match = match
        self.post = post

    @discord.ui.button(label="⚔️ 対戦を受ける", style=discord.ButtonStyle.success)
    async def join_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.defer()
        name = getattr(interaction.user, "display_name", "") or ""
        err, assigned = await self.match.join(interaction.user.id, name)
        if isinstance(err, BeginFailure):
            await ui.reply_error(interaction, err.text, title=err.title)
        elif err:
            await _say(interaction, err)
        elif assigned == rules.ROLE_HIDER:
            await self.match.mark_hider_ready(interaction.user.id)
            hview = self.post.ensure_hider_view()
            hembed = hider_embed(self.match)
            hfile = _attach_manhunt_png(hembed, self.match, for_hider=True)
            msg = await ui.followup_with_file(
                interaction,
                embed=hembed,
                view=hview,
                file=hfile,
                ephemeral=True,
                wait=True,
            )
            await ui.pre_edit_message(msg, embed=hembed, view=hview)
            self.post.hider_message = msg
            await self.post.notify_host_matched(getattr(interaction, "channel", None), host_is_hider=False)
        else:
            opened = await self.post.auto_open_host_hider_panel()
            await self.post.notify_host_matched(getattr(interaction, "channel", None), host_is_hider=True)
            note = (
                "🕶️ あなたは **黒服（捜査官）** です！ 試合を開始しました。"
                if opened
                else "🕶️ あなたは **黒服（捜査官）** です！ 潜伏者が開始するのを待っています。"
            )
            await _say(interaction, note)

    @discord.ui.button(label="🚪 募集を取り消す", style=discord.ButtonStyle.secondary)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.cancel_lobby(interaction.user.id))

    @discord.ui.button(label="❓ ルール", style=discord.ButtonStyle.secondary)
    async def guide_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.send_message(embed=guide_embed(), ephemeral=True)


class PublicMatchView(discord.ui.View):
    """共有チャンネルの操作 View（黒服操作・レイズ応答・潜伏者パネル再表示・過去ログ）。"""

    def __init__(self, match: ManhuntMatch, post: "MatchPost") -> None:
        super().__init__(timeout=600)
        self.match = match
        self.post = post
        self.sync()

    def sync(self) -> None:
        self.clear_items()
        game = self.match.game
        if self.match.finished or game is None:
            return
        if self.match.stage == engine.STAGE_AWAITING_HIDER:
            self.add_item(
                ActionButton("🎭 潜伏者パネルを開いて開始", discord.ButtonStyle.primary, 0, self._open_hider_panel)
            )
            return
        can_mod = (
            game.phase == rules.PHASE_GUARD and not game.capacity_mod_used_this_turn and game.turn < rules.MAX_TURNS
        )
        can_shoot = (
            game.phase == rules.PHASE_GUARD and game.bullets > 0 and game.shots_this_turn < rules.MAX_SHOTS_PER_TURN
        )
        reserved = rules.ROLE_GUARD in game.raise_reservations
        can_reserve = (
            game.phase in (rules.PHASE_MOVE, rules.PHASE_GUARD)
            and game.turn < rules.MAX_TURNS
            and not reserved
            and game.bet_rate * 2 <= rules.MAX_BET_RATE
        )
        can_end = game.phase == rules.PHASE_GUARD
        self.add_item(
            ActionButton("🔧 定員操作", discord.ButtonStyle.primary, 0, self._open_modify_cap, disabled=not can_mod)
        )
        self.add_item(ActionButton("🎯 狙撃", discord.ButtonStyle.danger, 0, self._open_shoot, disabled=not can_shoot))
        raise_lbl = "✅ 倍プッシュ予約済" if reserved else "💰 次T倍プッシュ予約"
        self.add_item(
            ActionButton(raise_lbl, discord.ButtonStyle.danger, 0, self._reserve_double_bet, disabled=not can_reserve)
        )
        self.add_item(
            ActionButton("⏭️ ターン終了", discord.ButtonStyle.success, 0, self._end_turn, disabled=not can_end)
        )
        self._add_row1_items(game)

    def _add_row1_items(self, game: rules.ManhuntGame) -> None:
        if game.phase == rules.PHASE_RAISE_RESPONSE and game.raise_by == rules.ROLE_HIDER:
            self.add_item(
                ActionButton(f"✅ コール（{game.bet_rate * 2}倍）", discord.ButtonStyle.success, 1, self._respond(True))
            )
            self.add_item(ActionButton("🏳️ フォールド", discord.ButtonStyle.danger, 1, self._respond(False)))
        self.add_item(ActionButton("🎭 潜伏者パネル", discord.ButtonStyle.primary, 1, self._open_hider_panel))
        self.add_item(ActionButton("📜 過去ログ", discord.ButtonStyle.secondary, 1, self._show_history))
        self.add_item(ActionButton("❓ ルール", discord.ButtonStyle.secondary, 1, self._show_guide))

    async def _require_guard(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.match.guard_id:
            await _say(interaction, "この操作は黒服（捜査官）専用です。")
            return False
        return True

    async def _open_modify_cap(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        game = self.match.game
        if game is None or game.phase != rules.PHASE_GUARD:
            return await _say(interaction, "定員操作は黒服フェーズ中のみ行えます。")
        if game.turn >= rules.MAX_TURNS:
            return await _say(interaction, "最終ターンのため、次ターンの定員操作はできません。")
        if game.capacity_mod_used_this_turn:
            return await _say(interaction, "このターンはすでに定員操作を使用済みです。")
        await ui.send_pre_edited(
            interaction,
            "次ターンに適用する部屋定員の変更（±1）を選んでください。",
            view=ModifyCapacityView(self.match),
            ephemeral=True,
        )

    async def _open_shoot(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        game = self.match.game
        if game is None or game.phase != rules.PHASE_GUARD:
            return await _say(interaction, "狙撃は黒服フェーズ中のみ行えます。")
        if game.shots_this_turn >= rules.MAX_SHOTS_PER_TURN:
            return await _say(
                interaction, f"このターンはすでに発砲済みです（1ターン最大{rules.MAX_SHOTS_PER_TURN}発）。"
            )
        if game.bullets <= 0:
            return await _say(interaction, "残弾がありません。")
        await ui.send_pre_edited(
            interaction,
            f"狙撃対象を選択してください（残弾 {game.bullets}/{rules.BULLETS}）。",
            view=ShootUnitView(self.match),
            ephemeral=True,
        )

    async def _reserve_double_bet(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.reserve_double_bet(interaction.user.id))

    def _respond(self, call: bool) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if not await self._require_guard(interaction):
                return
            await interaction.response.defer()
            await _handle_result(interaction, await self.match.respond_raise(interaction.user.id, call))

        return on_click

    async def _end_turn(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.end_turn(interaction.user.id))

    async def _open_hider_panel(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.match.hider_id:
            if interaction.user.id == self.match.guard_id:
                return await _say(interaction, "あなたは **🕶️ 黒服** です。公開パネルで操作してください。")
            return await _say(interaction, "このパネルは潜伏者本人だけが閲覧できます。")
        await interaction.response.defer()
        await self.match.mark_hider_ready(interaction.user.id)
        hview = self.post.ensure_hider_view()
        hembed = hider_embed(self.match)
        hfile = _attach_manhunt_png(hembed, self.match, for_hider=True)
        msg = await ui.followup_with_file(
            interaction,
            embed=hembed,
            view=hview,
            file=hfile,
            ephemeral=True,
            wait=True,
        )
        await ui.pre_edit_message(msg, embed=hembed, view=hview)
        self.post.hider_message = msg

    async def _show_history(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=history_embed(self.match), ephemeral=True)

    async def _show_guide(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=guide_embed(), ephemeral=True)


def _manhunt_bytes(match: ManhuntMatch, *, for_hider: bool = False) -> bytes | None:
    if match.game is None or match.stage not in (engine.STAGE_AWAITING_HIDER, engine.STAGE_PLAYING, engine.STAGE_DONE):
        return None
    hider_unit = match.game.hider_unit if for_hider else None
    return render_manhunt_board(
        match.game,
        bet=match.base_bet,
        hider_unit=hider_unit,
        headline=match.status_line,
        animated=(not match.finished),
    )


def _attach_manhunt_png(emb: discord.Embed, match: ManhuntMatch, *, for_hider: bool = False) -> discord.File | None:
    img_bytes = _manhunt_bytes(match, for_hider=for_hider)
    fname = "manhunt_hider.webp" if for_hider else "manhunt_board.webp"
    return ui.attach_embed_image(emb, img_bytes, fname)


# --------------------------- 投稿管理 --------------------------- #
class MatchPost:
    """試合状態の変化に追従して公開メッセージと潜伏者用 Ephemeral パネルを同期更新する。"""

    def __init__(self, match: ManhuntMatch) -> None:
        self.match = match
        self.message: discord.Message | None = None
        self.lobby: LobbyView = LobbyView(match, self)
        self.public_view: PublicMatchView | None = None
        self.hider_view: HiderConsoleView | None = None
        self.hider_message: Any = None
        self.host_message: Any = None
        self._last_public_img: bytes | None = None
        self._last_hider_img: bytes | None = None

    async def auto_open_host_hider_panel(self) -> bool:
        """募集主が潜伏者になった際、先出し Ephemeral を専用パネルへ自動昇格させる（#435）。"""
        if self.host_message is None or self.match.hider_id != self.match.host_id:
            return False
        self.hider_message = self.host_message
        self.host_message = None
        try:
            await self.match.mark_hider_ready(self.match.host_id)
            hembed = hider_embed(self.match)
            hfile = _attach_manhunt_png(hembed, self.match, for_hider=True)
            await ui.edit_message_with_file(self.hider_message, embed=hembed, view=self.ensure_hider_view(), file=hfile)
            return True
        except discord.HTTPException as exc:
            _log.warning("募集主の潜伏者パネル自動オープンに失敗（フォールバックへ）: %r", exc)
            self.hider_message = None
            return False

    async def notify_host_matched(self, channel: Any, *, host_is_hider: bool) -> None:
        """マッチング成立時に募集主へ短時間自動削除のメンション通知を送る（#436）。"""
        if not host_is_hider and self.host_message is not None:
            try:
                await self.host_message.edit(
                    embed=ui.embed(
                        "🕶️ あなたは黒服です",
                        "対戦相手が参加しました！共有チャンネルの公開パネルで操作してください。",
                        ui.INFO,
                    ),
                    view=None,
                )
            except discord.HTTPException:
                pass
            self.host_message = None
        if channel is None or not hasattr(channel, "send"):
            return
        try:
            role_txt = "🎭 **潜伏者**" if host_is_hider else "🕶️ **黒服**"
            await channel.send(
                f"<@{self.match.host_id}> 対戦相手が見つかりました！（あなたは {role_txt} です）",
                allowed_mentions=discord.AllowedMentions(users=True),
                delete_after=10,
            )
        except discord.HTTPException:
            pass

    def ensure_hider_view(self) -> HiderConsoleView:
        if self.hider_view is None:
            self.hider_view = HiderConsoleView(self.match)
        else:
            self.hider_view.sync()
        return self.hider_view

    def view(self) -> discord.ui.View | None:
        if self.match.stage == engine.STAGE_LOBBY:
            return self.lobby
        self.lobby.stop()
        if self.match.stage in (engine.STAGE_AWAITING_HIDER, engine.STAGE_PLAYING):
            if self.public_view is None:
                self.public_view = PublicMatchView(self.match, self)
            self.public_view.sync()
            return self.public_view
        if self.public_view is not None:
            self.public_view.stop()
        return None

    async def __call__(self, match: ManhuntMatch) -> None:
        if self.message is not None:
            try:
                pemb = public_embed(match)
                pbytes = _manhunt_bytes(match, for_hider=False)
                if pbytes is not None and pbytes == self._last_public_img:
                    ui.keep_embed_image(pemb, "manhunt_board.webp")
                    pfile = None
                    keep_p = True
                else:
                    self._last_public_img = pbytes
                    pfile = ui.attach_embed_image(pemb, pbytes, "manhunt_board.webp")
                    keep_p = False
                await ui.edit_message_with_file(
                    self.message, embed=pemb, view=self.view(), file=pfile, keep_attachment=keep_p
                )
            except discord.HTTPException as exc:
                _log.warning("黒服狙撃の公開パネル更新に失敗: %r", exc)
        if self.hider_message is not None:
            try:
                hv = self.ensure_hider_view() if not match.finished else None
                if hv is None and self.hider_view is not None:
                    self.hider_view.stop()
                hemb = hider_embed(match)
                hbytes = _manhunt_bytes(match, for_hider=True)
                if hbytes is not None and hbytes == self._last_hider_img:
                    ui.keep_embed_image(hemb, "manhunt_hider.webp")
                    hfile = None
                    keep_h = True
                else:
                    self._last_hider_img = hbytes
                    hfile = ui.attach_embed_image(hemb, hbytes, "manhunt_hider.webp")
                    keep_h = False
                await ui.edit_message_with_file(
                    self.hider_message, embed=hemb, view=hv, file=hfile, keep_attachment=keep_h
                )
            except discord.HTTPException as exc:
                _log.warning("黒服狙撃の潜伏者パネル更新に失敗: %r", exc)
        if match.finished and self.host_message is not None and self.host_message is not self.hider_message:
            try:
                await self.host_message.edit(
                    embed=ui.embed("🚪 募集終了", match.status_line or "対戦募集は終了しました。", ui.INFO),
                    view=None,
                )
            except discord.HTTPException:
                pass
            self.host_message = None


async def open_match(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    bet: int,
    preferred_role: str = "random",
    join_seconds: int | None = None,
) -> ManhuntMatch | None:
    """対戦募集を開始し、募集主の賭け金を預かって公開募集パネルを投稿する（#435: 募集主 Ephemeral 先出し対応）。"""
    if join_seconds not in rules.JOIN_CHOICES:
        join_seconds = rules.JOIN_SECONDS
    closes_at = deps.casino.clock.now().timestamp() + join_seconds
    ctx = await start_game(interaction, deps, bet, engine.GAME)
    if ctx is None:
        return None
    match = ManhuntMatch(deps, ctx.guild_id, bet, interaction.user.id, closes_at, preferred_role, join_seconds)
    match.seat_host(ctx)
    post = MatchPost(match)
    channel = getattr(interaction, "channel", None)
    try:
        if channel is not None and hasattr(channel, "send"):
            try:
                lembed = lobby_embed(match)
                sent = await channel.send(embed=lembed, view=post.lobby)
                post.message = sent
                await ui.pre_edit_message(sent, embed=lembed, view=post.lobby)
                await interaction.response.send_message(embed=host_waiting_embed(match), ephemeral=True)
                post.host_message = await interaction.original_response()
            except discord.HTTPException:
                post.message = None
        if post.message is None:
            await ui.send_pre_edited(interaction, embed=lobby_embed(match), view=post.lobby)
            post.message = await interaction.original_response()
    except Exception:
        ctx.abort()
        raise
    match.listeners.append(post)
    engine.register(match, interaction.channel_id or 0)
    match.schedule_lobby_timeout()
    return match
