"""`/共済 オファー` の Composite オファー枠ツリー管理 UI（cogs/kyosai/cog.py から使う）。

出品者向けの枠作成（ルート／子枠）・編集・削除（配下含む）・競り（auction）切り替えを提供する（#193・#194）。
ルート枠は売り（📤）・買い（📥。定価か逆競り）・バンド（⇄）・絶対バンド（📍。#238）から選び、
選んだ直後の画面に反対側の今の枠（半板）を参考として出す（#234・#239）。
追加・編集・削除・枠の選択が終わると、管理パネルを最新の状況で描き直す（更新ボタンはない。#241）。
追加・編集は本人だけに見える別の画面（ピッカー）からモーダルを開くので、パネルを開いた操作（origin）を持ち回り、
origin.edit_original_response でパネルを直す。
数字と継承ルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ。
"""

from typing import Any

import discord

from cogs.kyosai.offer_format import (
    _band_setting,
    _find_frame,
    _flatten_active,
    _format_target_short,
    _frame_result_note,
    _saved_tag,
    format_target,
    offer_panel_embed,
)
from cogs.kyosai.offer_pickers import OfferEditTargetView, OfferSidePickerView
from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.announce import announce_channel
from cogs.shared.messages import format_failure
from domain import kyosai
from domain.errors import Failure, fail
from domain.ports.contracts import (
    OfferFrame,
)
from domain.ports.repos import IGuildRepo
from services.kyosai import KyosaiService


class OfferFramePanel(ui.OwnerView):
    """`/共済 オファー` のツリー操作パネル（Select + 追加・編集・削除）。"""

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
        flat = _flatten_active(frames, s["units"], s["balance"], now, sell_holdings=s["transferable"])
        valid_ids = {f.id for f, _, _, _, _ in flat}
        self.selected_id: int | None = selected_id if selected_id in valid_ids else None

        options = [
            discord.SelectOption(
                label="🌳 いちばん上（新しい枠を作る）",
                value="root",
                default=self.selected_id is None,
            )
        ]
        for frame, depth, eff_sell, eff_buy, _ in flat[: kyosai.OFFER_MAX_FRAMES_PER_USER]:
            indent = "  " * min(depth, 3)
            side_icon = {"sell": "📤", "buy": "📥", "band": "⇄", "band_abs": "📍"}[frame.side]
            mode_icon = "🔨" if frame.auction else "🏷️"
            if frame.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
                spec = _band_setting(frame)
                eff = f"実効 [{-eff_sell}..+{eff_buy}]"
            else:
                spec = f"@{frame.unit_price or 0:,}"
                eff = f"{eff_buy:,}口" if frame.side == kyosai.SIDE_BUY else f"{eff_sell:,}口"
            label = f"{indent}{side_icon}{mode_icon}#{frame.id} {spec} {eff} {_format_target_short(frame.target)}"
            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=str(frame.id),
                    default=frame.id == self.selected_id,
                )
            )
        select: discord.ui.Select[Any] = discord.ui.Select(
            placeholder="操作する枠を選ぶ",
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

    async def announce_public_auction(self, interaction: discord.Interaction, frame: OfferFrame) -> None:
        if not frame.auction or frame.target.kind != kyosai.TARGET_PUBLIC or interaction.guild is None:
            return
        channel = announce_channel(interaction.guild, self._guild_repo)
        if channel is None:
            return
        gid = ui.guild_id_of(interaction)
        if frame.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
            cap_note = f"バンド {_band_setting(frame)}"
            price_note = ""
            head = f"<@{frame.seller}> が共済の口の売り買い両方の競り（バンド）を出しました（枠 **#{frame.id}**・{cap_note}・"
            action = (
                "`/共済 板` の「📥 買う板」の売りの競りから「単価 × 希望口数」で買い入札、"
                "「📤 売る板」の逆競りから「希望売却単価 × 希望口数」で売り入札できます。"
            )
        elif frame.side == kyosai.SIDE_BUY:  # 逆競り（#239）: 売り手が希望売却単価を付けて競う
            cap = frame.max_delta
            cap_note = f"**{cap:,}口** を買い上げ" if cap is not None else "上の枠に従う口数を買い上げ"
            price_note = f"買い提示上限単価 {ui.pelica(frame.unit_price or 0)}・"
            head = f"<@{frame.seller}> が共済の口の買い上げを逆競りに出しました（枠 **#{frame.id}**・{cap_note}・"
            action = (
                "`/共済 板` の「📤 売る板」でこの逆競り枠を選ぶと開く売り入札画面から、"
                "「希望売却単価 × 希望口数」で入札できます（安い希望売却単価ほど優先されます）。"
            )
        else:
            cap = -frame.min_delta if frame.min_delta is not None else None
            cap_note = f"**{cap:,}口**" if cap is not None else "上の枠に従う口数"
            price_note = f"最低開始単価 {ui.pelica(frame.unit_price or 0)}・"
            head = f"<@{frame.seller}> が共済の口を競りに出しました（枠 **#{frame.id}**・{cap_note}・"
            action = "`/共済 板` の「📥 買う板」で競り枠を選ぶと開く入札画面から「単価 × 希望口数」で入札できます。"
        embed = ui.embed(
            "🔨 共済オファー競り開始",
            f"{head}{price_note}締切 <t:{int(frame.expiration)}:R>）。\n{action}",
        )
        try:
            await ui.send_channel(channel, embed=embed)
        except discord.HTTPException as exc:
            logthrottle.warn(("kyosai", gid), f"共済オファー競りの告知を投稿できません: guild={gid}: {exc!r}")

    def _rebuild(self) -> "OfferFramePanel":
        return OfferFramePanel(self.svc, self._guild_repo, self.uid, self.guild_id, selected_id=self.selected_id)

    async def redraw_origin(self, origin: discord.Interaction, *, selected_id: int | None) -> None:
        """ピッカー（別の ephemeral 画面）から出たモーダルの送信のあとに、元の管理パネルを描き直す。

        origin はパネルのボタンを押した操作。そのとき defer だけしているので、元の応答＝パネルのメッセージになる。
        パネルを開いてから時間が経つと直せないことがあるが、操作自体は済んでいるので記録だけ残す。
        """
        rebuilt = OfferFramePanel(self.svc, self._guild_repo, self.uid, self.guild_id, selected_id=selected_id)
        try:
            await origin.edit_original_response(
                embed=offer_panel_embed(self.svc, self.guild_id, self.uid, rebuilt.selected_id), view=rebuilt
            )
        except discord.HTTPException as exc:
            logthrottle.warn(
                ("kyosai-offer-panel", self.guild_id), f"共済オファーのパネルを描き直せません: uid={self.uid}: {exc!r}"
            )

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
        await interaction.response.defer()  # パネルは変えず、枠を作ったあとで元のパネルを描き直せるようにする
        # ルートでも子枠でも、まず向き（売り / 買い / バンド）の3択ピッカーを出す
        heading = (
            "🌳 新しい枠の向きを選んでください"
            if parent is None
            else f"➕ 枠 #{parent.id} に追加する子枠の向きを選んでください"
        )
        desc = (
            "📤 売りは口を売る枠（定価 / 競り）、📥 買いは口を買う枠（定価 / 🔨 逆競り）、"
            "⇄ バンドは売買の口数の範囲、📍 絶対バンドは保有口数の範囲を決めるまとめ枠"
            "（どちらも単価を持たず、それ自体では約定しません）です。\n"
            "選ぶと、反対側でいま出ている枠（半板）を参考に見ながら、対象を選べます。"
        )
        picker_embed = ui.embed(heading, desc)
        picker_view = OfferSidePickerView(self, interaction, parent)
        msg = await interaction.followup.send(embed=picker_embed, view=picker_view, ephemeral=True, wait=True)
        await ui.pre_edit_message(msg, embed=picker_embed, view=picker_view)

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
        st = self.svc.offer_board_statuses(gid, self.uid).get(frame.id)
        if st is not None and st["locked"]:
            await ui.reply_error(interaction, format_failure(fail("kyosai_frame_has_bids")), title="編集できません")
            return
        mode_str = _saved_tag(frame)
        await interaction.response.defer()  # パネルは変えず、枠を直したあとで元のパネルを描き直せるようにする
        edit_embed = ui.embed(
            f"✏️ 枠 #{frame.id} の公開対象・方式・条件を編集",
            f"現在: **{mode_str}**・{_frame_result_note(frame)}・{format_target(frame.target)}。\n"
            "方式（定価/競り）と相手を選び、「対象そのまま編集」等で設定上限・単価・有効期限を変更できます。",
        )
        edit_view = OfferEditTargetView(self, interaction, frame)
        msg = await interaction.followup.send(embed=edit_embed, view=edit_view, ephemeral=True, wait=True)
        await ui.pre_edit_message(msg, embed=edit_embed, view=edit_view)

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
