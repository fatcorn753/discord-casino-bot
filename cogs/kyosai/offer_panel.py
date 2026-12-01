"""`/共済 オファー` の Composite オファー枠ツリー管理 UI（cogs/kyosai/cog.py から使う）。

出品者向けの枠作成（ルート／子枠）・編集・削除（配下含む）を提供する（#193）。
数字と継承ルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ。
"""

from collections.abc import Sequence
from typing import Any

import discord

from cogs.shared import approval_guard, ui
from cogs.shared.amount import optional_amount, reject_bad_amount
from cogs.shared.messages import format_failure
from domain import kyosai
from domain.duration import parse_duration
from domain.errors import Failure
from domain.ports.contracts import OfferFrame, OfferTarget
from domain.ports.repos import IGuildRepo
from services.kyosai import KyosaiService


def format_target(target: OfferTarget) -> str:
    """OfferTarget を表示用文字列に整形する。"""
    if target.kind == kyosai.TARGET_PRIVATE:
        return "🔒 非公開"
    if target.kind == kyosai.TARGET_PUBLIC:
        return "🌐 全員公開"
    return f"🎯 <@{target.user_id}>"


def _format_target_short(target: OfferTarget) -> str:
    if target.kind == kyosai.TARGET_PRIVATE:
        return "🔒非公開"
    if target.kind == kyosai.TARGET_PUBLIC:
        return "🌐全員"
    return f"🎯ユーザー({target.user_id})"


def _frame_state_label(frame: OfferFrame, eff: int, is_leaf: bool) -> str:
    if not is_leaf:
        return "📁 親枠(非表示)"
    if frame.target.kind == kyosai.TARGET_PRIVATE:
        return "📝 下書き(非表示)"
    if eff <= 0:
        return "⚪ 売切/残0"
    return "🟢 公開中"


def _tree_lines(frames: Sequence[OfferFrame], seller_units: int, now: float, selected_id: int | None) -> list[str]:
    lines: list[str] = []
    for root in frames:
        for frame, depth, eff, is_leaf in root.flatten(seller_units, now):
            mark = "👉 " if frame.id == selected_id else ""
            indent = "　" * depth
            state = _frame_state_label(frame, eff, is_leaf)
            eff_note = f"（実効 {eff:,}口）" if eff != frame.units else ""
            lines.append(
                f"{mark}{indent}• **#{frame.id}** [{state}] {frame.units:,}口{eff_note} × {ui.pelica(frame.unit_price)}"
                f" → {format_target(frame.target)}（<t:{int(frame.expiration)}:R>）"
            )
    return lines


def _flatten_active(
    frames: Sequence[OfferFrame], seller_units: int, now: float
) -> list[tuple[OfferFrame, int, int, bool]]:
    out: list[tuple[OfferFrame, int, int, bool]] = []
    for root in frames:
        out.extend(root.flatten(seller_units, now))
    return out


def _find_frame_in(frame: OfferFrame, frame_id: int) -> OfferFrame | None:
    if frame.id == frame_id:
        return frame
    for child in frame.children:
        found = _find_frame_in(child, frame_id)
        if found is not None:
            return found
    return None


def _find_frame(frames: Sequence[OfferFrame], frame_id: int) -> OfferFrame | None:
    for root in frames:
        found = _find_frame_in(root, frame_id)
        if found is not None:
            return found
    return None


def _parse_optional_expiration(raw: str, now: float) -> tuple[bool, float | None, str | None]:
    text = raw.strip()
    if not text:
        return True, None, None
    try:
        minutes = parse_duration(text, default_unit="時間")
    except ValueError as exc:
        return False, None, str(exc)
    if minutes <= 0:
        return False, None, "有効期限は1分以上で指定してください。"
    return True, now + minutes * 60, None


def offer_panel_embed(svc: KyosaiService, guild_id: int, uid: int, selected_id: int | None = None) -> discord.Embed:
    """`/共済 オファー` の管理パネル Embed を組み立てる。"""
    s = svc.status(guild_id, uid)
    frames = svc.offer_frames(guild_id, uid)
    now = svc.now_ts()
    sel_text = "🌳 ルート（新規ルート枠）" if selected_id is None else f"枠 **#{selected_id}**"
    header = [
        f"保有口数: **{s['units']:,}口**　現在の操作対象: {sel_text}",
        "取引状態: "
        + ("🔒 **停止中**（準備率が低いか、破産猶予中の人がいます）" if s["locked"] else "🟢 作成・編集・購入できます"),
    ]
    tree = _tree_lines(frames, s["units"], now, selected_id)
    if tree:
        body = [*header, "", "**あなたのオファー枠ツリー**", *tree]
    else:
        body = [*header, "", "まだオファー枠はありません。「➕ 追加」からルート枠を作成できます。"]
    embed = ui.embed("📋 共済オファー枠の管理", "\n".join(body))
    embed.set_footer(
        text="保有口数はロックされません（複数枠の並立・他取引と競争型）。非公開枠・子枠を持つ親枠は買い手に出ず、子枠が0件になると元の公開設定に戻ります。"
    )
    return embed


class OfferFrameModal(discord.ui.Modal):
    """ルート枠または子枠の新規作成入力モーダル（空欄で継承・自動算出）。"""

    def __init__(self, panel: "OfferFramePanel", parent: OfferFrame | None, target: OfferTarget | None):
        title = "➕ ルート枠を追加" if parent is None else f"➕ 枠 #{parent.id} に子枠を追加"
        super().__init__(title=title)
        self.panel = panel
        self.parent = parent
        self.target = target
        self.units: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
            label="口数（空欄で上限いっぱい）",
            required=False,
            max_length=10,
        )
        price_label = "単価（ペリカ/口・0で無償・必須）" if parent is None else "単価（空欄で自動算出・継承）"
        self.unit_price: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
            label=price_label,
            required=parent is None,
            max_length=12,
        )
        dur_label = (
            f"有効期限（例: 12時間 / 3日。空欄で{kyosai.OFFER_HOURS}時間）"
            if parent is None
            else "有効期限（例: 12時間 / 3日。空欄で親から継承）"
        )
        self.duration: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
            label=dur_label,
            required=False,
            max_length=20,
        )
        self.add_item(self.units)
        self.add_item(self.unit_price)
        self.add_item(self.duration)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok_u, units = optional_amount(self.units.value or "")
        ok_p, unit_price = optional_amount(self.unit_price.value or "")
        if not ok_u or not ok_p:
            await reject_bad_amount(interaction)
            return
        ok_e, expiration, err_msg = _parse_optional_expiration(self.duration.value or "", self.panel.svc.now_ts())
        if not ok_e:
            await ui.reply_error(
                interaction, err_msg or "有効期限が正しくありません。", title="有効期限が正しくありません"
            )
            return
        parent_id = self.parent.id if self.parent is not None else None
        ok, result = self.panel.svc.create_offer_frame(
            ui.guild_id_of(interaction),
            interaction.user.id,
            parent_id=parent_id,
            units=units,
            unit_price=unit_price,
            target=self.target,
            expiration=expiration,
        )
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="追加できません")
            return
        assert not isinstance(result, Failure)
        await ui.reply_ok(
            interaction,
            f"枠 **#{result.id}** を作成しました（**{result.units:,}口**・単価 {ui.pelica(result.unit_price)}・"
            f"{format_target(result.target)}・期限 <t:{int(result.expiration)}:R>）。",
            title="➕ オファー枠を追加しました",
        )


class OfferEditModal(discord.ui.Modal):
    """選択中のオファー枠の口数・単価・有効期限を編集するモーダル。"""

    def __init__(self, panel: "OfferFramePanel", frame: OfferFrame, target: OfferTarget | None):
        super().__init__(title=f"✏️ 枠 #{frame.id} を編集")
        self.panel = panel
        self.frame = frame
        self.target = target
        self.units: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
            label="口数（空欄でそのまま）",
            default=str(frame.units) if frame.units > 0 else "",
            required=False,
            max_length=10,
        )
        self.unit_price: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
            label="単価（ペリカ/口・空欄でそのまま）",
            default=str(frame.unit_price),
            required=False,
            max_length=12,
        )
        self.duration: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
            label="新しい期限（今から。空欄で変更なし）",
            required=False,
            max_length=20,
        )
        self.add_item(self.units)
        self.add_item(self.unit_price)
        self.add_item(self.duration)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok_u, units = optional_amount(self.units.value or "")
        ok_p, unit_price = optional_amount(self.unit_price.value or "")
        if not ok_u or not ok_p:
            await reject_bad_amount(interaction)
            return
        ok_e, expiration, err_msg = _parse_optional_expiration(self.duration.value or "", self.panel.svc.now_ts())
        if not ok_e:
            await ui.reply_error(
                interaction, err_msg or "有効期限が正しくありません。", title="有効期限が正しくありません"
            )
            return
        ok, result = self.panel.svc.edit_offer_frame(
            ui.guild_id_of(interaction),
            interaction.user.id,
            self.frame.id,
            units=units,
            unit_price=unit_price,
            target=self.target,
            expiration=expiration,
        )
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="編集できません")
            return
        assert not isinstance(result, Failure)
        await ui.reply_ok(
            interaction,
            f"枠 **#{result.id}** を更新しました（**{result.units:,}口**・単価 {ui.pelica(result.unit_price)}・"
            f"{format_target(result.target)}・期限 <t:{int(result.expiration)}:R>）。",
            title="✏️ オファー枠を更新しました",
        )


def _picked_target_user_id(user_select: discord.ui.UserSelect[Any], owner_id: int) -> int | None:
    member = user_select.values[0]
    if getattr(member, "bot", False) or member.id == owner_id:
        return None
    return member.id


class OfferTargetPickerView(ui.OwnerView):
    """枠追加時の対象選択（UserSelect / 全員公開 / 非公開 / 親から継承）。"""

    def __init__(self, panel: "OfferFramePanel", parent: OfferFrame | None):
        super().__init__(
            panel.uid,
            timeout=120,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.panel = panel
        self.parent = parent
        user_select: discord.ui.UserSelect[OfferTargetPickerView] = discord.ui.UserSelect(
            placeholder="特定ユーザーを選ぶ（1名）",
            min_values=1,
            max_values=1,
            row=0,
        )
        user_select.callback = self._on_pick_user
        self.add_item(user_select)
        self._user_select = user_select
        if parent is not None:
            inherit_btn: discord.ui.Button[OfferTargetPickerView] = discord.ui.Button(
                label="📎 親から継承", style=discord.ButtonStyle.primary, row=1
            )
            inherit_btn.callback = self._make_preset(None)
            self.add_item(inherit_btn)
        pub_btn: discord.ui.Button[OfferTargetPickerView] = discord.ui.Button(
            label="🌐 全員公開", style=discord.ButtonStyle.success, row=1
        )
        pub_btn.callback = self._make_preset(kyosai.PUBLIC_TARGET)
        self.add_item(pub_btn)
        priv_btn: discord.ui.Button[OfferTargetPickerView] = discord.ui.Button(
            label="🔒 非公開（下書き）", style=discord.ButtonStyle.secondary, row=1
        )
        priv_btn.callback = self._make_preset(kyosai.PRIVATE_TARGET)
        self.add_item(priv_btn)

    async def _on_pick_user(self, interaction: discord.Interaction) -> None:
        uid = _picked_target_user_id(self._user_select, self.panel.uid)
        if uid is None:
            await ui.reply_error(interaction, "自分や Bot は対象に選べません。", title="選べません")
            return
        await interaction.response.send_modal(OfferFrameModal(self.panel, self.parent, kyosai.user_target(uid)))

    def _make_preset(self, target: OfferTarget | None):
        async def callback(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(OfferFrameModal(self.panel, self.parent, target))

        return callback


class OfferEditTargetView(ui.OwnerView):
    """枠編集時の対象変更またはそのまま編集への導線 View。"""

    def __init__(self, panel: "OfferFramePanel", frame: OfferFrame):
        super().__init__(
            panel.uid,
            timeout=120,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.panel = panel
        self.frame = frame
        user_select: discord.ui.UserSelect[OfferEditTargetView] = discord.ui.UserSelect(
            placeholder="相手を変更する（特定ユーザー1名）",
            min_values=1,
            max_values=1,
            row=0,
        )
        user_select.callback = self._on_pick_user
        self.add_item(user_select)
        self._user_select = user_select
        keep_btn: discord.ui.Button[OfferEditTargetView] = discord.ui.Button(
            label="✏️ 対象そのまま編集", style=discord.ButtonStyle.primary, row=1
        )
        keep_btn.callback = self._make_preset(None)
        self.add_item(keep_btn)
        pub_btn: discord.ui.Button[OfferEditTargetView] = discord.ui.Button(
            label="🌐 全員公開にして編集", style=discord.ButtonStyle.success, row=1
        )
        pub_btn.callback = self._make_preset(kyosai.PUBLIC_TARGET)
        self.add_item(pub_btn)
        priv_btn: discord.ui.Button[OfferEditTargetView] = discord.ui.Button(
            label="🔒 非公開にして編集", style=discord.ButtonStyle.secondary, row=1
        )
        priv_btn.callback = self._make_preset(kyosai.PRIVATE_TARGET)
        self.add_item(priv_btn)

    async def _on_pick_user(self, interaction: discord.Interaction) -> None:
        uid = _picked_target_user_id(self._user_select, self.panel.uid)
        if uid is None:
            await ui.reply_error(interaction, "自分や Bot は対象に選べません。", title="選べません")
            return
        await interaction.response.send_modal(OfferEditModal(self.panel, self.frame, kyosai.user_target(uid)))

    def _make_preset(self, target: OfferTarget | None):
        async def callback(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(OfferEditModal(self.panel, self.frame, target))

        return callback


class OfferFramePanel(ui.OwnerView):
    """`/共済 オファー` のツリー操作パネル（Select + 追加・編集・削除・更新）。"""

    def __init__(
        self,
        svc: KyosaiService,
        guild_repo: IGuildRepo,
        uid: int,
        guild_id: int,
        *,
        selected_id: int | None = None,
    ):
        super().__init__(
            uid,
            timeout=300,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.svc = svc
        self._guild_repo = guild_repo
        self.uid = uid
        self.guild_id = guild_id
        s = svc.status(guild_id, uid)
        frames = svc.offer_frames(guild_id, uid)
        now = svc.now_ts()
        flat = _flatten_active(frames, s["units"], now)
        valid_ids = {f.id for f, _, _, _ in flat}
        self.selected_id: int | None = selected_id if selected_id in valid_ids else None

        options = [
            discord.SelectOption(
                label="🌳 ルート（新しいルート枠を作る）",
                value="root",
                default=self.selected_id is None,
            )
        ]
        for frame, depth, eff, _ in flat[: kyosai.OFFER_MAX_FRAMES_PER_USER]:
            indent = "  " * min(depth, 3)
            label = f"{indent}#{frame.id} {eff:,}口 @{frame.unit_price:,} {_format_target_short(frame.target)}"
            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=str(frame.id),
                    default=frame.id == self.selected_id,
                )
            )
        select: discord.ui.Select[Any] = discord.ui.Select(
            placeholder="操作対象の枠（またはルート）を選ぶ",
            options=options,
            row=0,
        )
        select.callback = self._on_pick_frame
        self.add_item(select)
        self._select = select

        add_btn = discord.ui.Button(label="➕ 追加", style=discord.ButtonStyle.success, row=1)
        add_btn.callback = self._on_add
        self.add_item(add_btn)

        edit_btn = discord.ui.Button(
            label="✏️ 編集", style=discord.ButtonStyle.primary, disabled=self.selected_id is None, row=1
        )
        edit_btn.callback = self._on_edit
        self.add_item(edit_btn)

        del_btn = discord.ui.Button(
            label="🗑️ 削除", style=discord.ButtonStyle.danger, disabled=self.selected_id is None, row=1
        )
        del_btn.callback = self._on_delete
        self.add_item(del_btn)

        refresh_btn = discord.ui.Button(label="🔄 更新", style=discord.ButtonStyle.secondary, row=1)
        refresh_btn.callback = self._on_refresh
        self.add_item(refresh_btn)

    def _rebuild(self) -> "OfferFramePanel":
        return OfferFramePanel(self.svc, self._guild_repo, self.uid, self.guild_id, selected_id=self.selected_id)

    async def _redraw(self, interaction: discord.Interaction, *, note: str | None = None) -> None:
        gid = ui.guild_id_of(interaction)
        rebuilt = self._rebuild()
        await interaction.response.edit_message(
            embed=offer_panel_embed(self.svc, gid, self.uid, rebuilt.selected_id),
            view=rebuilt,
        )
        if note is not None:
            await interaction.followup.send(note, ephemeral=True)

    async def _on_pick_frame(self, interaction: discord.Interaction) -> None:
        picked = ui.selected_values(interaction)[0]
        self.selected_id = None if picked == "root" else int(picked)
        await self._redraw(interaction)

    async def _on_add(self, interaction: discord.Interaction) -> None:
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        gid = ui.guild_id_of(interaction)
        frames = self.svc.offer_frames(gid, self.uid)
        parent = _find_frame(frames, self.selected_id) if self.selected_id is not None else None
        if self.selected_id is not None and parent is None:
            await ui.reply_error(
                interaction, "選択中の枠が見つかりません（期限切れか削除済みです）。", title="追加できません"
            )
            return
        heading = (
            "🌳 新しいルート枠の対象を選んでください"
            if parent is None
            else f"➕ 枠 #{parent.id} の子枠の対象を選んでください"
        )
        desc = (
            "特定ユーザーを1名選ぶか、下のボタンから「全員公開」または「非公開（下書き）」を選びます。"
            if parent is None
            else f"親枠（{parent.units:,}口・単価 {ui.pelica(parent.unit_price)}・{format_target(parent.target)}）から"
            "「📎 親から継承」も選べます。"
        )
        await interaction.response.send_message(
            embed=ui.embed(heading, desc),
            view=OfferTargetPickerView(self, parent),
            ephemeral=True,
        )

    async def _on_edit(self, interaction: discord.Interaction) -> None:
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        if self.selected_id is None:
            await ui.reply_error(interaction, "先に編集する枠を選択肢から選んでください。", title="選んでください")
            return
        gid = ui.guild_id_of(interaction)
        frame = _find_frame(self.svc.offer_frames(gid, self.uid), self.selected_id)
        if frame is None:
            await ui.reply_error(interaction, "そのオファー枠は見つかりません。", title="編集できません")
            return
        await interaction.response.send_message(
            embed=ui.embed(
                f"✏️ 枠 #{frame.id} の公開対象・条件を編集",
                f"現在: **{frame.units:,}口**・単価 {ui.pelica(frame.unit_price)}・{format_target(frame.target)}。\n"
                "相手を変えるか、「対象そのまま編集」で口数・単価・有効期限を変更できます。",
            ),
            view=OfferEditTargetView(self, frame),
            ephemeral=True,
        )

    async def _on_delete(self, interaction: discord.Interaction) -> None:
        if self.selected_id is None:
            await ui.reply_error(interaction, "先に削除する枠を選択肢から選んでください。", title="選んでください")
            return
        target_id = self.selected_id
        ok, result = self.svc.delete_offer_frame(ui.guild_id_of(interaction), interaction.user.id, target_id)
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="削除できません")
            return
        assert not isinstance(result, Failure)
        self.selected_id = None
        await self._redraw(interaction, note=f"枠 #{target_id}（配下含め {result}件）を削除しました。")

    async def _on_refresh(self, interaction: discord.Interaction) -> None:
        await self._redraw(interaction)
