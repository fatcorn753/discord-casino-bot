"""オファー枠の対象・売買の向きを選ぶ画面（ピッカー）。"""

from typing import TYPE_CHECKING, Any

import discord

from cogs.kyosai.offer_format import _frame_result_note, format_target, half_board_lines, side_label
from cogs.kyosai.offer_modals import OfferEditModal, OfferFrameModal
from cogs.shared import ui
from domain import kyosai
from domain.ports.contracts import (
    OfferFrame,
    OfferSide,
    OfferTarget,
)
from services.kyosai import KyosaiService

if TYPE_CHECKING:
    from cogs.kyosai.offer_panel import OfferFramePanel


def _picked_target_user_id(user_select: discord.ui.UserSelect[Any], owner_id: int) -> int | None:
    member = user_select.values[0]
    if getattr(member, "bot", False) or member.id == owner_id:
        return None
    return member.id


class OfferTargetPickerView(ui.OwnerView):
    """枠追加時の対象・方式（定価/競り）選択（UserSelect / 全員公開 / 親から継承）。"""

    def __init__(
        self,
        panel: "OfferFramePanel",
        origin: discord.Interaction,
        parent: OfferFrame | None,
        side: OfferSide | None = None,
    ):
        super().__init__(
            panel.uid,
            timeout=120,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.panel, self.origin = panel, origin
        self.parent = parent
        self.side: OfferSide = side if side is not None else (parent.side if parent is not None else kyosai.SIDE_SELL)
        self.auction_mode: bool | None = None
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

        self._mode_buttons: list[tuple[bool | None, discord.ui.Button[OfferTargetPickerView]]] = []
        if parent is not None:
            m_inh: discord.ui.Button[OfferTargetPickerView] = discord.ui.Button(label="📎 親の方式を継承", row=2)
            m_inh.callback = self._make_mode(None)
            self.add_item(m_inh)
            self._mode_buttons.append((None, m_inh))
        m_fixed: discord.ui.Button[OfferTargetPickerView] = discord.ui.Button(label="🏷️ 定価", row=2)
        m_fixed.callback = self._make_mode(False)
        self.add_item(m_fixed)
        self._mode_buttons.append((False, m_fixed))
        m_auc: discord.ui.Button[OfferTargetPickerView] = discord.ui.Button(label="🔨 競り", row=2)
        m_auc.callback = self._make_mode(True)
        self.add_item(m_auc)
        self._mode_buttons.append((True, m_auc))
        self._sync_mode_buttons()

    def _sync_mode_buttons(self) -> None:
        effective = False if self.parent is None and self.auction_mode is None else self.auction_mode
        for val, btn in self._mode_buttons:
            btn.style = discord.ButtonStyle.primary if val == effective else discord.ButtonStyle.secondary

    def _make_mode(self, mode: bool | None):
        async def callback(interaction: discord.Interaction) -> None:
            self.auction_mode = mode
            self._sync_mode_buttons()
            await interaction.response.edit_message(view=self)

        return callback

    async def _on_pick_user(self, interaction: discord.Interaction) -> None:
        uid = _picked_target_user_id(self._user_select, self.panel.uid)
        if uid is None:
            await ui.reply_error(interaction, "自分や Bot は対象に選べません。", title="選べません")
            return
        await interaction.response.send_modal(
            OfferFrameModal(
                self.panel,
                self.origin,
                self.parent,
                kyosai.user_target(uid),
                auction=self.auction_mode,
                side=self.side,
            )
        )

    def _make_preset(self, target: OfferTarget | None):
        async def callback(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(
                OfferFrameModal(self.panel, self.origin, self.parent, target, auction=self.auction_mode, side=self.side)
            )

        return callback


def target_picker_embed(svc: KyosaiService, guild_id: int, uid: int, parent: OfferFrame | None, side: OfferSide):
    """枠を追加するときの画面（対象・方式の選び方と、反対側の今の枠＝半板）。"""
    if parent is None:
        heading = f"🌳 新しい{side_label(side)}枠の相手と方式を選んでください"
        if side == kyosai.SIDE_BAND:
            desc = (
                "特定ユーザー1名か「全員公開」を選び、方式（🏷️ 定価 / 🔨 競り）も選びます。"
                "バンドは単価を持たないまとめ枠で、それ自体では約定しません。🔨 競りにすると売り買い両方の競りになり、"
                "下に売りの競り・逆競り・即決の枠を並べられます。"
            )
        elif side == kyosai.SIDE_BAND_ABS:
            desc = (
                "特定ユーザー1名か「全員公開」を選び、方式（🏷️ 定価 / 🔨 競り）も選びます。"
                "絶対バンドは保有口数を決めた範囲に保つまとめ枠で、単価を持たず、それ自体では約定しません。"
                "🔨 競りにすると売り買い両方の競りになり、下に売りの競り・逆競り・即決の枠を並べられます。"
            )
        elif side == kyosai.SIDE_BUY:
            desc = (
                "特定ユーザー1名か「全員公開」を選び、方式（🏷️ 定価 / 🔨 競り）も選びます。"
                "🔨 競りにすると逆競りになり、売り手が希望売却単価を付けて競います。"
            )
        else:
            desc = "特定ユーザー1名か「全員公開」を選び、方式（🏷️ 定価 / 🔨 競り）も選びます。"
    else:
        heading = (
            f"➕ 枠 #{parent.id}（{side_label(parent.side)}）の子枠（{side_label(side)}）の対象・方式を選んでください"
        )
        mode_str = "🔨 競り" if parent.auction else "🏷️ 定価"
        desc = (
            f"親枠（{mode_str}・{_frame_result_note(parent)}・{format_target(parent.target)}）から対象や方式を継承できます。"
            "子枠は売り・買い・バンド・絶対バンドのどの向きにもできます。"
        )
    lines = [desc, "", *half_board_lines(svc, guild_id, uid, side)]
    return ui.embed(heading, "\n".join(lines))


class OfferSidePickerView(ui.OwnerView):
    """枠の追加で、売り（📤）・買い（📥）・バンド（⇄）・絶対バンド（📍）のどれにするかを選ぶ画面（ルートでも子枠でも 4 種選択）。

    選ぶと、反対側の今の枠（半板）を添えて対象選びへ進む。
    """

    def __init__(self, panel: "OfferFramePanel", origin: discord.Interaction, parent: OfferFrame | None = None):
        super().__init__(
            panel.uid,
            timeout=120,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.panel, self.origin, self.parent = panel, origin, parent
        choices: tuple[tuple[OfferSide, str, discord.ButtonStyle], ...] = (
            (kyosai.SIDE_SELL, "📤 売りオファー（口を売る）", discord.ButtonStyle.primary),
            (kyosai.SIDE_BUY, "📥 買いオファー（口を買う）", discord.ButtonStyle.success),
            (kyosai.SIDE_BAND, "⇄ バンド（売買の口数の範囲を決めるまとめ枠）", discord.ButtonStyle.secondary),
            (
                kyosai.SIDE_BAND_ABS,
                "📍 絶対バンド（保有口数の範囲を決めるまとめ枠）",
                discord.ButtonStyle.secondary,
            ),
        )
        for side, label, style in choices:
            btn: discord.ui.Button[OfferSidePickerView] = discord.ui.Button(label=label, style=style, row=0)
            btn.callback = self._make_side(side)
            self.add_item(btn)

    def _make_side(self, side: OfferSide):
        async def callback(interaction: discord.Interaction) -> None:
            gid = ui.guild_id_of(interaction)
            await interaction.response.edit_message(
                embed=target_picker_embed(self.panel.svc, gid, self.panel.uid, self.parent, side),
                view=OfferTargetPickerView(self.panel, self.origin, self.parent, side),
            )

        return callback


class OfferEditTargetView(ui.OwnerView):
    """枠編集時の対象・方式（定価/競り）変更またはそのまま編集への導線 View。"""

    def __init__(self, panel: "OfferFramePanel", origin: discord.Interaction, frame: OfferFrame):
        super().__init__(
            panel.uid,
            timeout=120,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.panel, self.origin = panel, origin
        self.frame = frame
        self.auction_mode: bool | None = None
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

        self._mode_buttons: list[tuple[bool, discord.ui.Button[OfferEditTargetView]]] = []
        m_fixed: discord.ui.Button[OfferEditTargetView] = discord.ui.Button(label="🏷️ 定価にする", row=2)
        m_fixed.callback = self._make_mode(False)
        self.add_item(m_fixed)
        self._mode_buttons.append((False, m_fixed))
        m_auc: discord.ui.Button[OfferEditTargetView] = discord.ui.Button(label="🔨 競りにする", row=2)
        m_auc.callback = self._make_mode(True)
        self.add_item(m_auc)
        self._mode_buttons.append((True, m_auc))
        self._sync_mode_buttons()

    def _sync_mode_buttons(self) -> None:
        effective = self.frame.auction if self.auction_mode is None else self.auction_mode
        for val, btn in self._mode_buttons:
            btn.style = discord.ButtonStyle.primary if val == effective else discord.ButtonStyle.secondary

    def _make_mode(self, mode: bool):
        async def callback(interaction: discord.Interaction) -> None:
            self.auction_mode = mode
            self._sync_mode_buttons()
            await interaction.response.edit_message(view=self)

        return callback

    async def _on_pick_user(self, interaction: discord.Interaction) -> None:
        uid = _picked_target_user_id(self._user_select, self.panel.uid)
        if uid is None:
            await ui.reply_error(interaction, "自分や Bot は対象に選べません。", title="選べません")
            return
        await interaction.response.send_modal(
            OfferEditModal(self.panel, self.origin, self.frame, kyosai.user_target(uid), auction=self.auction_mode)
        )

    def _make_preset(self, target: OfferTarget | None):
        async def callback(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(
                OfferEditModal(self.panel, self.origin, self.frame, target, auction=self.auction_mode)
            )

        return callback
