"""`/共済 オファー` の Composite オファー枠ツリー管理 UI（cogs/kyosai/cog.py から使う）。

出品者向けの枠作成（ルート／子枠）・編集・削除（配下含む）・競り（auction）切り替えを提供する（#193・#194）。
ルート枠は売り（📤）・買い（📥。定価か逆競り）・バンド（⇄）・絶対バンド（📍。#238）から選び、
選んだ直後の画面に反対側の今の枠（半板）を参考として出す（#234・#239）。
追加・編集・削除・枠の選択が終わると、管理パネルを最新の状況で描き直す（更新ボタンはない。#241）。
追加・編集は本人だけに見える別の画面（ピッカー）からモーダルを開くので、パネルを開いた操作（origin）を持ち回り、
origin.edit_original_response でパネルを直す。
数字と継承ルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ。
"""

from collections.abc import Sequence
from typing import Any

import discord

from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.amount import optional_amount, optional_signed_int, reject_bad_amount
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
    """OfferTarget を表示用文字列に整形する（全員公開はツリー表示では省略するので、ここは個人宛てのみ使う場面用）。"""
    if target.kind == kyosai.TARGET_PUBLIC:
        return "🌐 全員公開"
    return f"🎯 <@{target.user_id}>"


def _format_target_short(target: OfferTarget) -> str:
    if target.kind == kyosai.TARGET_PUBLIC:
        return "🌐全員"
    return f"🎯ユーザー({target.user_id})"


def side_label(side: OfferSide) -> str:
    """枠の向きの表示（📤 売り / 📥 買い / ⇄ バンド / 📍 絶対バンド）。"""
    if side == kyosai.SIDE_BUY:
        return "📥 買い"
    if side == kyosai.SIDE_BAND:
        return "⇄ バンド"
    if side == kyosai.SIDE_BAND_ABS:
        return "📍 絶対バンド"
    return "📤 売り"


def _side_badge(frame: OfferFrame) -> str:
    """ツリー1行の向きバッジ（競りなら 🔨 を添える）。"""
    base = {
        "sell": "📤 売り",
        "buy": "📥 買い",
        "band": "⇄ バンド",
        "band_abs": "📍 絶対バンド",
    }[frame.side]
    return f"{base} 🔨" if frame.auction else base


def _signed(n: int) -> str:
    """符号付き表示（0 は符号なし。[-8..+32] や [0..0] のように）。"""
    return str(n) if n == 0 else f"{n:+d}"


def _band_setting(frame: OfferFrame) -> str:
    """設定区間の表示。相対バンドは符号付き [L..U]、絶対バンドは保有口数の絶対区間なので符号なし [H_min..H_max]（#238）。"""
    if frame.side == kyosai.SIDE_BAND_ABS:
        lo = "?" if frame.min_delta is None else str(frame.min_delta)
        hi = "?" if frame.max_delta is None else str(frame.max_delta)
        return f"[{lo}..{hi}]"
    lo = "?" if frame.min_delta is None else _signed(frame.min_delta)
    hi = "?" if frame.max_delta is None else _signed(frame.max_delta)
    return f"[{lo}..{hi}]"


def _frame_units_part(frame: OfferFrame, eff_sell: int, eff_buy: int, owner_holdings: int) -> str:
    """枠の口数まわりの表示部分（現在 / 設定（実効））。実効 0 口なら ⚪ **実効 0口**。

    band_abs は net_delta の代わりに現在保有口数 H を表示する（#238）:
    `250口 / [100..300]（実効 [-150..+50]）`、バンド内なら `（⚪ **実効 [0..0]**）`。
    """
    if frame.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
        eff = f"[{-eff_sell}..+{eff_buy}]" if (eff_sell > 0 or eff_buy > 0) else "[0..0]"
        eff_part = f"⚪ **実効 {eff}**" if eff_sell <= 0 and eff_buy <= 0 else f"実効 {eff}"
        if frame.side == kyosai.SIDE_BAND_ABS:
            return f"{owner_holdings}口 / {_band_setting(frame)}（{eff_part}）"
        return f"{_signed(frame.net_delta)}口 / {_band_setting(frame)}（{eff_part}）"
    if frame.side == kyosai.SIDE_BUY:
        dealt, cap = frame.net_delta, frame.max_delta
        head = "親委譲" if cap is None else f"{dealt}/{cap}口"
        eff = eff_buy
    else:
        dealt = -frame.net_delta
        cap = -frame.min_delta if frame.min_delta is not None else None
        head = "親委譲" if cap is None else f"{dealt}/{cap}口"
        eff = eff_sell
    eff_part = "⚪ **実効 0口**" if eff <= 0 else f"実効 {eff:,}口"
    return f"{head}（{eff_part}）"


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
    root: OfferFrame, owner_units: int, owner_cash: int, now: float, sell_holdings: int | None = None
) -> list[tuple[OfferFrame, int, int, int, bool]]:
    """ツリーを (枠, 深さ, 実効売り口数, 実効買い口数, 末端か) に展開する（#239: sell_holdings は譲渡可能口数）。"""
    return root.flatten(
        owner_units, now, total_units=kyosai.TOTAL_UNITS, owner_cash=owner_cash, sell_holdings=sell_holdings
    )


def _tree_lines(
    frames: Sequence[OfferFrame],
    owner_units: int,
    owner_cash: int,
    now: float,
    selected_id: int | None,
    statuses: dict[int, KyosaiOfferBoardStatus],
    sell_holdings: int | None = None,
) -> list[str]:
    lines: list[str] = []
    for root in frames:
        for frame, depth, eff_sell, eff_buy, is_leaf in _flatten_root(
            root, owner_units, owner_cash, now, sell_holdings
        ):
            mark = "👉 " if frame.id == selected_id else ""
            indent = "　" * depth
            hidden = "📁 親枠 " if not is_leaf and not frame.auction else ""
            units_part = _frame_units_part(frame, eff_sell, eff_buy, owner_units)
            if frame.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
                price_part = ""
            else:
                price_part = f"@{ui.pelica(frame.unit_price or 0)}"
            target_part = f"→ 🎯 <@{frame.target.user_id}>" if frame.target.kind == kyosai.TARGET_USER else ""
            bid_note = _bid_status_note(frame, statuses.get(frame.id))
            lines.append(
                f"{mark}{indent}• **#{frame.id}** [{_side_badge(frame)}] {hidden}{units_part}"
                f"{price_part}（<t:{int(frame.expiration)}:R>）{target_part}{bid_note}"
            )
    return lines


def _flatten_active(
    frames: Sequence[OfferFrame], owner_units: int, owner_cash: int, now: float, sell_holdings: int | None = None
) -> list[tuple[OfferFrame, int, int, int, bool]]:
    out: list[tuple[OfferFrame, int, int, int, bool]] = []
    for root in frames:
        out.extend(_flatten_root(root, owner_units, owner_cash, now, sell_holdings))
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
    lock_note = f"（🔒 売り入札ロック中 {s['locked_units']:,}口）" if s["locked_units"] > 0 else ""
    header = [
        f"保有口数: **{s['units']:,}口**　譲渡可能 **{s['transferable']:,}口**{lock_note}　現在の操作対象: {sel_text}",
        "取引状態: "
        + (
            "🔒 **停止中**（準備率が低いか、破産猶予中の人がいます）"
            if s["locked"]
            else "🟢 作成・編集・購入・入札できます"
        ),
    ]
    tree = _tree_lines(frames, s["units"], s["balance"], now, selected_id, statuses, s["transferable"])
    if tree:
        body = [*header, "", "**あなたのオファー枠ツリー**", *tree]
    else:
        body = [
            *header,
            "",
            "まだオファー枠はありません。「➕ 追加」から、売り（📤）・買い（📥）・バンド（⇄）・絶対バンド（📍）のルート枠を作成できます。",
        ]
    embed = ui.embed("📋 共済オファー枠の管理", "\n".join(body))
    embed.set_footer(
        text="保有口数も残高もロックされません（完全競争型）。枠は符号付き相対バンド [L, U] と累積 net_delta で管理し、"
        "実効口数はチェーン全祖先の区間と保有口数・残高で動的に縮みます。📍 絶対バンド [H_min, H_max] は保有口数 H を直接制約し、"
        "バンド外に出ると戻す方向だけが自動で開きます（点指定 [T..T] は自動リバランス）。買いオファーは定価または逆競り（売り手が希望売却単価を付けて競う）です。"
        "全員公開の定価どうしで買い単価が売り単価以上になると、先に出ていた枠の単価で自動で約定します。"
        "1件でも入札が付いた競り枠は編集・手動削除できません。"
    )
    return embed


def half_board_lines(svc: KyosaiService, guild_id: int, uid: int, side: OfferSide, limit: int = 10) -> list[str]:
    """枠を作る人に参考として見せる、反対側の今の枠（半板）。売りを作るなら買い枠、買いを作るなら売り枠、バンドなら両方。"""
    if side == kyosai.SIDE_SELL:
        return _half_board_buys(svc, guild_id, uid, limit)
    if side == kyosai.SIDE_BUY:
        return _half_board_sells(svc, guild_id, uid, limit)
    return [
        *_half_board_sells(svc, guild_id, uid, limit),
        "",
        *_half_board_buys(svc, guild_id, uid, limit),
    ]  # band / band_abs は両方


def _half_board_mark(target_kind: str) -> str:
    """半板の行の宛先マーク。全員公開の 🌐 表記は省略し、自分宛ての枠にだけ 🎯 を付ける（#237）。"""
    return "🎯 " if target_kind == kyosai.TARGET_USER else ""


def _half_board_sells(svc: KyosaiService, guild_id: int, uid: int, limit: int) -> list[str]:
    sells = svc.buyable_offers(guild_id, uid)
    head = "**📤 いま出ている売りオファー**（完全に単価の安い順。同単価は古い枠から）"
    lines = [
        f"・{_half_board_mark(o['target_kind'])}#{o['id']}"
        f"{' 🔨競り 最低' if o['auction'] else ''} 単価 {ui.pelica(o['unit_price'])}"
        f" × 最大 {o['effective_units']:,}口（<@{o['seller']}>）"
        for o in sells[:limit]
    ]
    if not lines:
        return [head, "（いまはありません）"]
    return [head, *lines]


def _half_board_buys(svc: KyosaiService, guild_id: int, uid: int, limit: int) -> list[str]:
    buys = svc.sellable_offers(guild_id, uid)
    head = "**📥 いま出ている買いオファー**（完全に単価の高い順。同単価は古い枠から）"
    lines = [
        f"・{_half_board_mark(o['target_kind'])}#{o['id']}"
        f"{' 🔨逆競り 買い上限' if o['auction'] else ' 単価'} {ui.pelica(o['unit_price'])}"
        f" × 最大 {o['effective_units']:,}口（<@{o['buyer']}>）"
        for o in buys[:limit]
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
    return (
        "\n⚡ 交差した公開の枠と自動で約定しました（作成・編集時の即時交差は先の枠の単価・事後交差は幾何平均）:\n"
        + "\n".join(lines)
    )


def _saved_tag(frame: OfferFrame) -> str:
    if frame.side == kyosai.SIDE_BAND:
        return "⇄ バンド"
    if frame.side == kyosai.SIDE_BAND_ABS:
        return "📍 絶対バンド"
    if frame.side == kyosai.SIDE_BUY:
        return "📥 買い・🔨 逆競り" if frame.auction else "📥 買い・🏷️ 定価"
    return "📤 売り・🔨 競り" if frame.auction else "📤 売り・🏷️ 定価"


def _frame_result_note(frame: OfferFrame) -> str:
    """作成・編集の結果画面での枠の設定上限の説明（残口数ではなく設定上限を出す）。"""
    if frame.side == kyosai.SIDE_BAND:
        return f"バンド {_band_setting(frame)}（累積 {_signed(frame.net_delta)}口）"
    if frame.side == kyosai.SIDE_BAND_ABS:
        return f"絶対バンド {_band_setting(frame)}（保有口数をこの範囲に保つ。点指定 [T..T] なら自動リバランス）"
    if frame.side == kyosai.SIDE_BUY:
        cap = "親委譲" if frame.max_delta is None else f"+{frame.max_delta:,}口まで"
        head = "買い提示上限単価" if frame.auction else "単価"
        return f"買い上限 {cap}（累積 {_signed(frame.net_delta)}口）・{head} {ui.pelica(frame.unit_price or 0)}"
    cap = "親委譲" if frame.min_delta is None else f"-{(-frame.min_delta):,}口まで"
    head = "最低開始単価" if frame.auction else "単価"
    return f"売り上限 {cap}（累積 {_signed(frame.net_delta)}口）・{head} {ui.pelica(frame.unit_price or 0)}"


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
            f"➕ {side_label(resolved_side)}ルート枠を追加"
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
                lower_label = "下限 H_min（0以上の整数。例: 100。必須）"
                upper_label = f"上限 H_max（H_min 以上・{kyosai.TOTAL_UNITS:,}以下。必須）"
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
                "買い口数（空欄で親委譲）"
                if buy and parent is not None
                else ("買い口数（空欄で総口数いっぱい）" if buy else "売り口数（空欄で上限／親委譲）")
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
                lower_label = "下限 H_min（0以上の整数。空欄でそのまま）"
                upper_label = f"上限 H_max（H_min 以上・{kyosai.TOTAL_UNITS:,}以下。空欄でそのまま）"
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
        if self.side == kyosai.SIDE_BAND_ABS:
            return  # 絶対バンドは競り不可（#238）のため方式（定価/競り）の切替は出さない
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
        if side == kyosai.SIDE_BAND:
            desc = (
                "特定ユーザー1名か「全員公開」を選び、方式（🏷️ 定価 / 🔨 競り）も選びます。"
                "バンドは単価を持たない親コンテナで直接約定しません。🔨 競りにすると両建ての band 競り盤になり、"
                "配下に売り競り子・逆競り子・バイアウト子を並べられます（#239 Phase B）。"
            )
        elif side == kyosai.SIDE_BAND_ABS:
            desc = (
                "特定ユーザー1名か「全員公開」を選びます。絶対バンドは保有口数 H の絶対区間 [H_min, H_max] を制約する"
                "単価なしの親コンテナで、直接約定しません（競りも不可）。"
            )
        elif side == kyosai.SIDE_BUY:
            desc = (
                "特定ユーザー1名か「全員公開」を選び、方式（🏷️ 定価 / 🔨 競り）も選びます。"
                "🔨 競りにすると逆競りになり、売り手が希望売却単価を付けて競います（#239）。"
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
            (kyosai.SIDE_BAND, "⇄ バンド（符号付き相対区間の親コンテナ）", discord.ButtonStyle.secondary),
            (
                kyosai.SIDE_BAND_ABS,
                "📍 絶対バンド（保有口数の絶対区間 [H_min, H_max] の親コンテナ）",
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
        if frame.side == kyosai.SIDE_BAND_ABS:
            return  # 絶対バンドは競り不可（#238）のため方式（定価/競り）の切替は出さない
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
        flat = _flatten_active(frames, s["units"], s["balance"], now, sell_holdings=s["transferable"])
        valid_ids = {f.id for f, _, _, _, _ in flat}
        self.selected_id: int | None = selected_id if selected_id in valid_ids else None

        options = [
            discord.SelectOption(
                label="🌳 ルート（新しいルート枠を作る）",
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
        if frame.side in (kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
            cap_note = f"バンド {_band_setting(frame)}"
            price_note = ""
            head = f"<@{frame.seller}> が共済の口の両建てバンド競り盤を出しました（枠 **#{frame.id}**・{cap_note}・"
            action = (
                "`/共済 状況` の「📥 買う板」の売り競り子から「単価 × 希望口数」で買い入札、"
                "「📤 売る板」の逆競り子から「希望売却単価 × 希望口数」で売り入札できます（#239 Phase B）。"
            )
        elif frame.side == kyosai.SIDE_BUY:  # 逆競り（#239）: 売り手が希望売却単価を付けて競う
            cap = frame.max_delta
            cap_note = f"**{cap:,}口** を買い上げ" if cap is not None else "親委譲の口数を買い上げ"
            price_note = f"買い提示上限単価 {ui.pelica(frame.unit_price or 0)}・"
            head = f"<@{frame.seller}> が共済の口の買い上げを逆競りに出しました（枠 **#{frame.id}**・{cap_note}・"
            action = (
                "`/共済 板` の「📤 売る板」でこの逆競り枠を選ぶと開く売り入札画面から、"
                "「希望売却単価 × 希望口数」で入札できます（安い希望売却単価ほど優先されます）。"
            )
        else:
            cap = -frame.min_delta if frame.min_delta is not None else None
            cap_note = f"**{cap:,}口**" if cap is not None else "親委譲の口数"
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
            "🌳 新しいルート枠の向きを選んでください"
            if parent is None
            else f"➕ 枠 #{parent.id} に追加する子枠の向きを選んでください"
        )
        desc = (
            "📤 売りは口を売る枠（定価 / 競り）、📥 買いは口を買う枠（定価 / 🔨 逆競り）、"
            "⇄ バンドは符号付き相対区間 [L, U] の親コンテナ、📍 絶対バンドは保有口数の絶対区間 [H_min, H_max] の親コンテナ"
            "（ともに単価なし・直接約定しない）です。\n"
            "選ぶと、反対側でいま出ている枠（半板）を参考に見ながら、対象を選べます。"
        )
        await interaction.followup.send(
            embed=ui.embed(heading, desc),
            view=OfferSidePickerView(self, interaction, parent),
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
                f"現在: **{mode_str}**・{_frame_result_note(frame)}・{format_target(frame.target)}。\n"
                "方式（定価/競り）と相手を選び、「対象そのまま編集」等で設定上限・単価・有効期限を変更できます。",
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
