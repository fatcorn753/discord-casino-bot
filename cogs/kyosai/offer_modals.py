"""オファー枠の作成・編集モーダル。"""

from typing import TYPE_CHECKING

import discord

from cogs.kyosai.offer_format import (
    _frame_result_note,
    _parse_optional_expiration,
    _saved_tag,
    fills_note,
    format_target,
    side_label,
)
from cogs.shared import ui
from cogs.shared.amount import optional_amount, optional_signed_int, reject_bad_amount
from cogs.shared.messages import format_failure
from domain import kyosai
from domain.ports.contracts import (
    OfferFrame,
    OfferFrameSaved,
    OfferSide,
    OfferTarget,
)

if TYPE_CHECKING:
    from cogs.kyosai.offer_panel import OfferFramePanel


class OfferFrameModal(discord.ui.Modal):
    """ルート枠または子枠の新規作成入力モーダル（全種3欄。空欄で継承・自動算出）。

    - 📤 売り: 売り口数（空欄で上限／親委譲）・単価・期限
    - 📥 買い: 買い口数（空欄で親委譲）・単価・期限
    - ⇄ バンド: 下限 L・上限 U（符号付き整数・必須）・期限（単価なし）
    - 📍 絶対バンド: 下限 H_min・上限 H_max（0以上の整数・必須）・期限（単価なし。#238）
    """

    def __init__(
        self,
        panel: "OfferFramePanel",
        origin: discord.Interaction,
        parent: OfferFrame | None,
        target: OfferTarget | None,
        *,
        auction: bool | None = None,
        side: OfferSide | None = None,
    ):
        resolved_side = side if side is not None else (parent.side if parent is not None else kyosai.SIDE_SELL)
        resolved_auc = parent.auction if auction is None and parent is not None else bool(auction)
        title = (
            f"➕ {side_label(resolved_side)}枠を追加"
            if parent is None
            else f"➕ 枠 #{parent.id} に{side_label(resolved_side)}子枠を追加"
        )
        super().__init__(title=title)
        self.panel, self.origin = panel, origin
        self.parent = parent
        self.target = target
        self.auction = auction
        self.side: OfferSide = resolved_side
        dur_label = (
            f"有効期限（例: 12時間 / 3日。空欄で{kyosai.OFFER_HOURS}時間）"
            if parent is None
            else "有効期限（例: 12時間 / 3日。空欄で親から継承）"
        )
        self.duration: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
            label=dur_label, required=False, max_length=20
        )
        if resolved_side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
            if resolved_side == kyosai.SIDE_BAND_ABS:
                lower_label = "最小の保有口数（0以上。例: 100。必須）"
                upper_label = f"最大の保有口数（最小以上・{kyosai.TOTAL_UNITS:,}以下。必須）"
            else:
                lower_label = "下限 L（符号付き整数。例: -20・0・+10。必須）"
                upper_label = "上限 U（符号付き整数。L 以上。必須）"
            self.lower: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
                label=lower_label, required=True, max_length=12
            )
            self.upper: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
                label=upper_label, required=True, max_length=12
            )
            self.add_item(self.lower)
            self.add_item(self.upper)
        else:
            buy = resolved_side == kyosai.SIDE_BUY
            units_label = (
                "買い口数（空欄で上の枠に従う）"
                if buy and parent is not None
                else ("買い口数（空欄で総口数いっぱい）" if buy else "売り口数（空欄で上限か上の枠に従う）")
            )
            self.units: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
                label=units_label, required=False, max_length=10
            )
            if buy and resolved_auc:  # 逆競り（買い枠の競り。#239）: 単価は買い手の提示上限
                price_label = (
                    "買い提示上限単価（ペリカ/口・0で無償・必須）"
                    if parent is None
                    else "買い提示上限単価（空欄で自動算出・継承）"
                )
            elif parent is None:
                price_label = (
                    "最低開始単価（ペリカ/口・0で無償・必須）" if resolved_auc else "単価（ペリカ/口・0で無償・必須）"
                )
            else:
                price_label = "最低開始単価（空欄で自動算出・継承）" if resolved_auc else "単価（空欄で自動算出・継承）"
            self.unit_price: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
                label=price_label, required=parent is None, max_length=12
            )
            self.add_item(self.units)
            self.add_item(self.unit_price)
        self.add_item(self.duration)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        min_delta: int | None = None
        max_delta: int | None = None
        unit_price: int | None = None
        if self.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
            ok_l, low = optional_signed_int(self.lower.value or "")
            ok_u, up = optional_signed_int(self.upper.value or "")
            if not ok_l or not ok_u:
                await reject_bad_amount(interaction)
                return
            min_delta, max_delta = low, up
        else:
            ok_u, units = optional_amount(self.units.value or "")
            ok_p, unit_price = optional_amount(self.unit_price.value or "")
            if not ok_u or not ok_p:
                await reject_bad_amount(interaction)
                return
            if self.side == kyosai.SIDE_BUY:
                max_delta = units
            else:
                min_delta = -units if units is not None else None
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
            min_delta=min_delta,
            max_delta=max_delta,
            unit_price=unit_price,
            target=self.target,
            expiration=expiration,
            auction=self.auction,
            side=self.side,
        )
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="追加できません")
            return
        assert isinstance(result, OfferFrameSaved)
        frame = result.frame
        await interaction.response.edit_message(  # ピッカーの画面を、結果の知らせに置き換えて閉じる
            embed=ui.ok_embed(
                "➕ オファー枠を追加しました",
                f"枠 **#{frame.id}**（{_saved_tag(frame)}）を作成しました（{_frame_result_note(frame)}・"
                f"{format_target(frame.target)}・期限 <t:{int(frame.expiration)}:R>）。"
                f"{fills_note(result.fills)}",
            ),
            view=None,
        )
        await self.panel.redraw_origin(self.origin, selected_id=parent_id)
        await self.panel.announce_public_auction(interaction, frame)


class OfferEditModal(discord.ui.Modal):
    """選択中のオファー枠の編集モーダル。初期値は残口数ではなく設定上限（-L / +U / L と U）。全種3欄。"""

    def __init__(
        self,
        panel: "OfferFramePanel",
        origin: discord.Interaction,
        frame: OfferFrame,
        target: OfferTarget | None,
        *,
        auction: bool | None = None,
    ):
        super().__init__(title=f"✏️ 枠 #{frame.id} を編集")
        self.panel, self.origin = panel, origin
        self.frame = frame
        self.target = target
        self.auction = auction
        resolved_auc = frame.auction if auction is None else auction
        self.duration: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
            label="新しい期限（今から。空欄で変更なし）", required=False, max_length=20
        )
        if frame.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
            if frame.side == kyosai.SIDE_BAND_ABS:
                lower_label = "最小の保有口数（0以上。空欄でそのまま）"
                upper_label = f"最大の保有口数（最小以上・{kyosai.TOTAL_UNITS:,}以下。空欄でそのまま）"
            else:
                lower_label = "下限 L（符号付き整数。空欄でそのまま）"
                upper_label = "上限 U（符号付き整数。空欄でそのまま）"
            self.lower: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
                label=lower_label,
                default="" if frame.min_delta is None else str(frame.min_delta),
                required=False,
                max_length=12,
            )
            self.upper: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
                label=upper_label,
                default="" if frame.max_delta is None else str(frame.max_delta),
                required=False,
                max_length=12,
            )
            self.add_item(self.lower)
            self.add_item(self.upper)
        else:
            buy = frame.side == kyosai.SIDE_BUY
            if buy:
                default_units = "" if frame.max_delta is None else str(frame.max_delta)
            else:
                default_units = "" if frame.min_delta is None else str(-frame.min_delta)
            self.units: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
                label=("買い口数（空欄でそのまま）" if buy else "売り口数（空欄でそのまま）"),
                default=default_units,
                required=False,
                max_length=10,
            )
            if buy and resolved_auc:
                price_label = "買い提示上限単価（ペリカ/口・空欄でそのまま）"
            else:
                price_label = (
                    "最低開始単価（ペリカ/口・空欄でそのまま）" if resolved_auc else "単価（ペリカ/口・空欄でそのまま）"
                )
            self.unit_price: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
                label=price_label,
                default="" if frame.unit_price is None else str(frame.unit_price),
                required=False,
                max_length=12,
            )
            self.add_item(self.units)
            self.add_item(self.unit_price)
        self.add_item(self.duration)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        min_delta: int | None = None
        max_delta: int | None = None
        unit_price: int | None = None
        if self.frame.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
            ok_l, low = optional_signed_int(self.lower.value or "")
            ok_u, up = optional_signed_int(self.upper.value or "")
            if not ok_l or not ok_u:
                await reject_bad_amount(interaction)
                return
            min_delta, max_delta = low, up
        else:
            ok_u, units = optional_amount(self.units.value or "")
            ok_p, unit_price = optional_amount(self.unit_price.value or "")
            if not ok_u or not ok_p:
                await reject_bad_amount(interaction)
                return
            if self.frame.side == kyosai.SIDE_BUY:
                max_delta = units
            else:
                min_delta = -units if units is not None else None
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
            min_delta=min_delta,
            max_delta=max_delta,
            unit_price=unit_price,
            target=self.target,
            expiration=expiration,
            auction=self.auction,
        )
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="編集できません")
            return
        assert isinstance(result, OfferFrameSaved)
        frame = result.frame
        await interaction.response.edit_message(  # ピッカーの画面を、結果の知らせに置き換えて閉じる
            embed=ui.ok_embed(
                "✏️ オファー枠を更新しました",
                f"枠 **#{frame.id}**（{_saved_tag(frame)}）を更新しました（{_frame_result_note(frame)}・"
                f"{format_target(frame.target)}・期限 <t:{int(frame.expiration)}:R>）。"
                f"{fills_note(result.fills)}",
            ),
            view=None,
        )
        await self.panel.redraw_origin(self.origin, selected_id=frame.id)
        was_pub_auc = self.frame.auction and self.frame.target.kind == kyosai.TARGET_PUBLIC
        if not was_pub_auc:
            await self.panel.announce_public_auction(interaction, frame)
