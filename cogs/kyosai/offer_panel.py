"""`/共済 オファー` の Composite オファー枠ツリー管理 UI（cogs/kyosai/cog.py から使う）。

出品者向けの枠作成（ルート／子枠）・編集・削除（配下含む）・競り（auction）切り替えを提供する（#193・#194）。
ルート枠は売り（📤）か買い（📥。定価だけ）を選び、選んだ直後の画面に反対側の今の枠（半板）を参考として出す（#234）。
追加・編集・削除・枠の選択が終わると、管理パネルを最新の状況で描き直す（更新ボタンはない。#241）。
追加・編集は本人だけに見える別の画面（ピッカー）からモーダルを開くので、パネルを開いた操作（origin）を持ち回り、
origin.edit_original_response でパネルを直す。
数字と継承ルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ。
"""

from collections.abc import Sequence
from typing import Any

import discord

from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.amount import optional_amount, reject_bad_amount
from cogs.shared.announce import announce_channel
from cogs.shared.messages import format_failure
from domain import kyosai
from domain.duration import parse_duration
from domain.errors import Failure, fail
from domain.ports.contracts import (
    KyosaiOfferBoardStatus,
    KyosaiOfferFill,
    OfferFrame,
    OfferFrameSaved,
    OfferSide,
    OfferTarget,
)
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


def side_label(side: OfferSide) -> str:
    """枠の向きの表示（📤 売り / 📥 買い）。"""
    return "📥 買い" if side == kyosai.SIDE_BUY else "📤 売り"


def _frame_mode_badge(frame: OfferFrame, parent_auction: bool) -> str:
    if frame.side == kyosai.SIDE_BUY:
        return "📥 買い・🏷️ 定価"
    if frame.auction:
        return "🔨 親競りへ統合" if parent_auction else "🔨 競り"
    return "⚡ 即決バイアウト" if parent_auction else "🏷️ 定価"


def _frame_state_label(frame: OfferFrame, eff: int, is_leaf: bool) -> str:
    if not is_leaf and not frame.auction:
        return "📁 親枠(非表示)"
    if frame.target.kind == kyosai.TARGET_PRIVATE:
        if frame.auction and not is_leaf:
            return "🔨 親競り盤(限定)"
        return "📝 下書き(非表示)"
    if eff <= 0:
        return "⚪ 残0（残高不足を含む）" if frame.side == kyosai.SIDE_BUY else "⚪ 売切/残0"
    return "🟢 公開中"


def _parent_auction_map(frames: Sequence[OfferFrame]) -> dict[int, bool]:
    out: dict[int, bool] = {}
    for f in frames:
        for c in f.children:
            out[c.id] = f.auction
        out.update(_parent_auction_map(f.children))
    return out


def _bid_status_note(frame: OfferFrame, st: KyosaiOfferBoardStatus | None) -> str:
    if st is None:
        return ""
    if st["bid_count"] > 0 and frame.auction:
        top = ui.pelica(st["top_unit_price"] or 0)
        return f"（入札 {st['bid_count']}件・最高 {top}・🔒変更不可）"
    if st["locked"]:
        return "（🔒配下に入札あり変更不可）"
    return ""


def _flatten_root(
    root: OfferFrame, seller_units: int, balance: int, now: float
) -> list[tuple[OfferFrame, int, int, bool]]:
    """ツリーを (枠, 深さ, 実効口数, 末端か) に展開する。買いの実効口数は、枠の残口数と「残高 // 単価」の小さいほう。"""
    if root.side != kyosai.SIDE_BUY:
        return root.flatten(seller_units, now)
    return [
        (f, depth, kyosai.buy_effective_units(eff, balance, f.unit_price), leaf)
        for f, depth, eff, leaf in root.flatten(kyosai.TOTAL_UNITS, now)
    ]


def _tree_lines(
    frames: Sequence[OfferFrame],
    seller_units: int,
    balance: int,
    now: float,
    selected_id: int | None,
    statuses: dict[int, KyosaiOfferBoardStatus],
) -> list[str]:
    parent_auc = _parent_auction_map(frames)
    lines: list[str] = []
    for root in frames:
        for frame, depth, eff, is_leaf in _flatten_root(root, seller_units, balance, now):
            mark = "👉 " if frame.id == selected_id else ""
            indent = "　" * depth
            mode = _frame_mode_badge(frame, parent_auc.get(frame.id, False))
            state = _frame_state_label(frame, eff, is_leaf)
            eff_note = f"（実効 {eff:,}口）" if eff != frame.units else ""
            price_head = "最低単価" if frame.auction else "単価"
            bid_note = _bid_status_note(frame, statuses.get(frame.id))
            lines.append(
                f"{mark}{indent}• **#{frame.id}** [{mode} / {state}] {frame.units:,}口{eff_note} × "
                f"{price_head} {ui.pelica(frame.unit_price)} → {format_target(frame.target)}"
                f"（<t:{int(frame.expiration)}:R>）{bid_note}"
            )
    return lines


def _flatten_active(
    frames: Sequence[OfferFrame], seller_units: int, balance: int, now: float
) -> list[tuple[OfferFrame, int, int, bool]]:
    out: list[tuple[OfferFrame, int, int, bool]] = []
    for root in frames:
        out.extend(_flatten_root(root, seller_units, balance, now))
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
    statuses = svc.offer_board_statuses(guild_id, uid)
    now = svc.now_ts()
    sel_text = "🌳 ルート（新規ルート枠）" if selected_id is None else f"枠 **#{selected_id}**"
    header = [
        f"保有口数: **{s['units']:,}口**　現在の操作対象: {sel_text}",
        "取引状態: "
        + (
            "🔒 **停止中**（準備率が低いか、破産猶予中の人がいます）"
            if s["locked"]
            else "🟢 作成・編集・購入・入札できます"
        ),
    ]
    tree = _tree_lines(frames, s["units"], s["balance"], now, selected_id, statuses)
    if tree:
        body = [*header, "", "**あなたのオファー枠ツリー**", *tree]
    else:
        body = [
            *header,
            "",
            "まだオファー枠はありません。「➕ 追加」から、売り（📤）か買い（📥）のルート枠を作成できます。",
        ]
    embed = ui.embed("📋 共済オファー枠の管理", "\n".join(body))
    embed.set_footer(
        text="保有口数も残高もロックされません（完全競争型）。買いオファーは定価だけで、実効口数は残高 ÷ 単価で縮みます。"
        "全員公開の定価どうしで買い単価が売り単価以上になると、先に出ていた枠の単価で自動で約定します。"
        "1件でも入札が付いた競り枠は編集・手動削除できません。"
    )
    return embed


def half_board_lines(svc: KyosaiService, guild_id: int, uid: int, side: OfferSide, limit: int = 10) -> list[str]:
    """枠を作る人に参考として見せる、反対側の今の枠（半板）。売りを作るなら買い枠、買いを作るなら売り枠。"""
    if side == kyosai.SIDE_SELL:
        buys = svc.sellable_offers(guild_id, uid)
        head = "**📥 いま出ている買いオファー**（高い順・あなた宛てが先）"
        lines = [
            f"・#{o['id']} {'🎯' if o['target_kind'] == kyosai.TARGET_USER else '🌐'} 単価 {ui.pelica(o['unit_price'])}"
            f" × 最大 {o['effective_units']:,}口（<@{o['buyer']}>）"
            for o in buys[:limit]
        ]
    else:
        sells = svc.buyable_offers(guild_id, uid)
        head = "**📤 いま出ている売りオファー**（安い順・あなた宛てが先）"
        lines = [
            f"・#{o['id']} {'🎯' if o['target_kind'] == kyosai.TARGET_USER else '🌐'}"
            f"{' 🔨競り 最低' if o['auction'] else ''} 単価 {ui.pelica(o['unit_price'])}"
            f" × 最大 {o['effective_units']:,}口（<@{o['seller']}>）"
            for o in sells[:limit]
        ]
    if not lines:
        return [head, "（いまはありません）"]
    return [head, *lines]


def fills_note(fills: Sequence[KyosaiOfferFill]) -> str:
    """自動で約定した分の説明（なければ空文字）。"""
    if not fills:
        return ""
    lines = [
        f"・枠 #{f['maker_frame_id']} と **{f['units']:,}口** × 単価 {ui.pelica(f['unit_price'])}"
        f"（総額 {ui.pelica(f['total'])}・売り手の手数料 {ui.pelica(f['fee'])}）"
        for f in fills
    ]
    return "\n⚡ 交差した公開の枠と自動で約定しました（先に出ていた枠の単価）:\n" + "\n".join(lines)


def _saved_tag(frame: OfferFrame) -> str:
    if frame.side == kyosai.SIDE_BUY:
        return "📥 買い・🏷️ 定価"
    return "📤 売り・🔨 競り" if frame.auction else "📤 売り・🏷️ 定価"


def _price_head(frame: OfferFrame) -> str:
    return "最低単価" if frame.auction else "単価"


class OfferFrameModal(discord.ui.Modal):
    """ルート枠または子枠の新規作成入力モーダル（空欄で継承・自動算出）。"""

    def __init__(
        self,
        panel: "OfferFramePanel",
        origin: discord.Interaction,
        parent: OfferFrame | None,
        target: OfferTarget | None,
        *,
        auction: bool | None = None,
        side: OfferSide = kyosai.SIDE_SELL,
    ):
        resolved_side = parent.side if parent is not None else side
        resolved_auc = parent.auction if auction is None and parent is not None else bool(auction)
        kind_word = "買い" if resolved_side == kyosai.SIDE_BUY else ("競り" if resolved_auc else "")
        title = f"➕ {kind_word}ルート枠を追加" if parent is None else f"➕ 枠 #{parent.id} に{kind_word}子枠を追加"
        super().__init__(title=title)
        self.panel, self.origin = panel, origin
        self.parent = parent
        self.target = target
        self.auction = auction
        self.side: OfferSide = resolved_side
        buy_root = parent is None and resolved_side == kyosai.SIDE_BUY
        self.units: discord.ui.TextInput[OfferFrameModal] = discord.ui.TextInput(
            label="買いたい口数（必須）" if buy_root else "口数（空欄で上限いっぱい）",
            required=buy_root,
            max_length=10,
        )
        if parent is None:
            price_label = (
                "最低開始単価（ペリカ/口・0で無償・必須）" if resolved_auc else "単価（ペリカ/口・0で無償・必須）"
            )
        else:
            price_label = "最低開始単価（空欄で自動算出・継承）" if resolved_auc else "単価（空欄で自動算出・継承）"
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
            auction=self.auction,
            side=self.side if self.parent is None else None,
        )
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="追加できません")
            return
        assert isinstance(result, OfferFrameSaved)
        frame = result.frame
        await interaction.response.edit_message(  # ピッカーの画面を、結果の知らせに置き換えて閉じる
            embed=ui.ok_embed(
                "➕ オファー枠を追加しました",
                f"枠 **#{frame.id}**（{_saved_tag(frame)}）を作成しました（残り **{frame.units:,}口**・{_price_head(frame)} "
                f"{ui.pelica(frame.unit_price)}・{format_target(frame.target)}・期限 <t:{int(frame.expiration)}:R>）。"
                f"{fills_note(result.fills)}",
            ),
            view=None,
        )
        await self.panel.redraw_origin(self.origin, selected_id=parent_id)
        await self.panel.announce_public_auction(interaction, frame)


class OfferEditModal(discord.ui.Modal):
    """選択中のオファー枠の口数・単価・有効期限を編集するモーダル。"""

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
        self.units: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
            label="口数（空欄でそのまま）",
            default=str(frame.units) if frame.units > 0 else "",
            required=False,
            max_length=10,
        )
        price_label = (
            "最低開始単価（ペリカ/口・空欄でそのまま）" if resolved_auc else "単価（ペリカ/口・空欄でそのまま）"
        )
        self.unit_price: discord.ui.TextInput[OfferEditModal] = discord.ui.TextInput(
            label=price_label,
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
                f"枠 **#{frame.id}**（{_saved_tag(frame)}）を更新しました（残り **{frame.units:,}口**・{_price_head(frame)} "
                f"{ui.pelica(frame.unit_price)}・{format_target(frame.target)}・期限 <t:{int(frame.expiration)}:R>）。"
                f"{fills_note(result.fills)}",
            ),
            view=None,
        )
        await self.panel.redraw_origin(self.origin, selected_id=frame.id)
        was_pub_auc = self.frame.auction and self.frame.target.kind == kyosai.TARGET_PUBLIC
        if not was_pub_auc:
            await self.panel.announce_public_auction(interaction, frame)


def _picked_target_user_id(user_select: discord.ui.UserSelect[Any], owner_id: int) -> int | None:
    member = user_select.values[0]
    if getattr(member, "bot", False) or member.id == owner_id:
        return None
    return member.id


class OfferTargetPickerView(ui.OwnerView):
    """枠追加時の対象・方式（定価/競り）選択（UserSelect / 全員公開 / 非公開 / 親から継承）。"""

    def __init__(
        self,
        panel: "OfferFramePanel",
        origin: discord.Interaction,
        parent: OfferFrame | None,
        side: OfferSide = kyosai.SIDE_SELL,
    ):
        super().__init__(
            panel.uid,
            timeout=120,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.panel, self.origin = panel, origin
        self.parent = parent
        self.side: OfferSide = parent.side if parent is not None else side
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
        priv_btn: discord.ui.Button[OfferTargetPickerView] = discord.ui.Button(
            label="🔒 非公開（下書き）", style=discord.ButtonStyle.secondary, row=1
        )
        priv_btn.callback = self._make_preset(kyosai.PRIVATE_TARGET)
        self.add_item(priv_btn)

        self._mode_buttons: list[tuple[bool | None, discord.ui.Button[OfferTargetPickerView]]] = []
        if self.side == kyosai.SIDE_BUY:
            return  # 買いオファーは定価だけなので、方式（定価/競り）の切替は出さない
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
        heading = f"🌳 新しい{side_label(side)}ルート枠の対象・方式を選んでください"
        if side == kyosai.SIDE_BUY:
            desc = "特定ユーザー1名・「全員公開」・「非公開（下書き）」を選びます（買いオファーは 🏷️ 定価だけです）。"
        else:
            desc = "特定ユーザー1名・「全員公開」・「非公開（下書き）」と、方式（🏷️ 定価 / 🔨 競り）を選びます。"
    else:
        heading = f"➕ 枠 #{parent.id}（{side_label(parent.side)}）の子枠の対象・方式を選んでください"
        mode_str = "🔨 競り" if parent.auction else "🏷️ 定価"
        desc = (
            f"親枠（{mode_str}・{parent.units:,}口・単価 {ui.pelica(parent.unit_price)}・"
            f"{format_target(parent.target)}）から対象や方式を継承できます。子枠は親と同じ向きになります。"
        )
    lines = [desc, "", *half_board_lines(svc, guild_id, uid, side)]
    return ui.embed(heading, "\n".join(lines))


class OfferSidePickerView(ui.OwnerView):
    """ルート枠の追加で、売り（📤）か買い（📥）かを選ぶ画面。選ぶと、反対側の今の枠（半板）を添えて対象選びへ進む。"""

    def __init__(self, panel: "OfferFramePanel", origin: discord.Interaction):
        super().__init__(
            panel.uid,
            timeout=120,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.panel, self.origin = panel, origin
        choices: tuple[tuple[OfferSide, str, discord.ButtonStyle], ...] = (
            (kyosai.SIDE_SELL, "📤 売りオファー（口を売る）", discord.ButtonStyle.primary),
            (kyosai.SIDE_BUY, "📥 買いオファー（口を買う）", discord.ButtonStyle.success),
        )
        for side, label, style in choices:
            btn: discord.ui.Button[OfferSidePickerView] = discord.ui.Button(label=label, style=style, row=0)
            btn.callback = self._make_side(side)
            self.add_item(btn)

    def _make_side(self, side: OfferSide):
        async def callback(interaction: discord.Interaction) -> None:
            gid = ui.guild_id_of(interaction)
            await interaction.response.edit_message(
                embed=target_picker_embed(self.panel.svc, gid, self.panel.uid, None, side),
                view=OfferTargetPickerView(self.panel, self.origin, None, side),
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
        priv_btn: discord.ui.Button[OfferEditTargetView] = discord.ui.Button(
            label="🔒 非公開にして編集", style=discord.ButtonStyle.secondary, row=1
        )
        priv_btn.callback = self._make_preset(kyosai.PRIVATE_TARGET)
        self.add_item(priv_btn)

        self._mode_buttons: list[tuple[bool, discord.ui.Button[OfferEditTargetView]]] = []
        if frame.side == kyosai.SIDE_BUY:
            return  # 買いオファーは定価だけ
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
        flat = _flatten_active(frames, s["units"], s["balance"], now)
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
            side_icon = "📥" if frame.side == kyosai.SIDE_BUY else "📤"
            mode_icon = "🔨" if frame.auction else "🏷️"
            label = (
                f"{indent}{side_icon}{mode_icon}#{frame.id} {eff:,}口 @{frame.unit_price:,} "
                f"{_format_target_short(frame.target)}"
            )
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

    async def announce_public_auction(self, interaction: discord.Interaction, frame: OfferFrame) -> None:
        if not frame.auction or frame.target.kind != kyosai.TARGET_PUBLIC or interaction.guild is None:
            return
        channel = announce_channel(interaction.guild, self._guild_repo)
        if channel is None:
            return
        gid = ui.guild_id_of(interaction)
        embed = ui.embed(
            "🔨 共済オファー競り開始",
            f"<@{frame.seller}> が共済の口を競りに出しました（枠 **#{frame.id}**・**{frame.units:,}口**・"
            f"最低開始単価 {ui.pelica(frame.unit_price)}・締切 <t:{int(frame.expiration)}:R>）。\n"
            "`/共済 状況` のパネルの「🔨 競りに入札」から「単価 × 希望口数」で入札できます。",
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
        if parent is None:
            await interaction.followup.send(
                embed=ui.embed(
                    "🌳 新しいルート枠の向きを選んでください",
                    "📤 売りオファーは口を売る枠（定価 / 競り）、📥 買いオファーは口を買う枠（定価だけ）です。\n"
                    "選ぶと、反対側でいま出ている枠（半板）を参考に見ながら、対象を選べます。",
                ),
                view=OfferSidePickerView(self, interaction),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            embed=target_picker_embed(self.svc, gid, self.uid, parent, parent.side),
            view=OfferTargetPickerView(self, interaction, parent),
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
        st = self.svc.offer_board_statuses(gid, self.uid).get(frame.id)
        if st is not None and st["locked"]:
            await ui.reply_error(interaction, format_failure(fail("kyosai_frame_has_bids")), title="編集できません")
            return
        mode_str = _saved_tag(frame)
        await interaction.response.defer()  # パネルは変えず、枠を直したあとで元のパネルを描き直せるようにする
        await interaction.followup.send(
            embed=ui.embed(
                f"✏️ 枠 #{frame.id} の公開対象・方式・条件を編集",
                f"現在: **{mode_str}**・**{frame.units:,}口**・単価 {ui.pelica(frame.unit_price)}・{format_target(frame.target)}。\n"
                "方式（定価/競り）と相手を選び、「対象そのまま編集」等で口数・単価・有効期限を変更できます。",
            ),
            view=OfferEditTargetView(self, interaction, frame),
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
