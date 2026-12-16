"""オファー枠パネルの文字づくり（枠の見出し・ツリー表示・半板・約定の注記・パネルの埋め込み）。"""

from collections.abc import Sequence

import discord

from cogs.shared import ui
from domain import kyosai
from domain.duration import parse_duration
from domain.ports.contracts import (
    KyosaiOfferBoardStatus,
    KyosaiOfferFill,
    OfferFrame,
    OfferSide,
    OfferTarget,
)
from services.kyosai import KyosaiService


def format_target(target: OfferTarget) -> str:
    """OfferTarget を表示用文字列に整形する（全員公開はツリー表示では省略するので、ここは個人宛てのみ使う場面用）。"""
    if target.kind == kyosai.TARGET_PUBLIC:
        return "🌐 全員公開"
    return f"🎯 <@{target.user_id}>"


def _format_target_short(target: OfferTarget) -> str:
    """選択肢の文字（メンションが効かないので、相手の ID は出さない）。"""
    if target.kind == kyosai.TARGET_PUBLIC:
        return "🌐全員"
    return "🎯1人向け"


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
    sel_text = "🌳 いちばん上（新しい枠を作る）" if selected_id is None else f"枠 **#{selected_id}**"
    lock_note = f"（🔒 売り入札ロック中 {s['locked_units']:,}口）" if s["locked_units"] > 0 else ""
    header = [
        f"保有口数: **{s['units']:,}口**　譲渡可能 **{s['transferable']:,}口**{lock_note}　現在の操作対象: {sel_text}",
        "取引状態: "
        + ("🔒 **停止中**（帝愛銀行の準備率が低下しています）" if s["locked"] else "🟢 作成・編集・購入・入札できます"),
    ]
    tree = _tree_lines(frames, s["units"], s["balance"], now, selected_id, statuses, s["transferable"])
    if tree:
        body = [*header, "", "**あなたのオファー枠ツリー**", *tree]
    else:
        body = [
            *header,
            "",
            "まだオファー枠はありません。「➕ 追加」から、売り（📤）・買い（📥）・バンド（⇄）・絶対バンド（📍）の枠を作れます。",
        ]
    embed = ui.embed("📋 共済オファー枠の管理", "\n".join(body))
    embed.set_footer(
        text="枠を出しても、口も残高も押さえません。売買できる口数は、上の枠の範囲・いまの保有口数・残高で決まります。"
        "📍 絶対バンドは保有口数を決めた範囲に保ち、外れると戻す向きの売買だけが開きます。"
        "全員公開の定価どうしで買い単価が売り単価以上になると、先に出ていた枠の単価で自動で約定します。"
        "入札が1件でも付いた競り枠は、編集・削除できません。"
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
        "\n⚡ 交差した公開の枠と自動で約定しました（作ったとき・編集したときは先の枠の単価、あとから重なったときは両方の単価の中間）:\n"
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
        return f"バンド {_band_setting(frame)}（これまでの売買 {_signed(frame.net_delta)}口）"
    if frame.side == kyosai.SIDE_BAND_ABS:
        return f"絶対バンド {_band_setting(frame)}（保有口数をこの範囲に保つ）"
    if frame.side == kyosai.SIDE_BUY:
        cap = "上の枠に従う" if frame.max_delta is None else f"+{frame.max_delta:,}口まで"
        head = "買い提示上限単価" if frame.auction else "単価"
        return f"買い上限 {cap}（これまで {_signed(frame.net_delta)}口）・{head} {ui.pelica(frame.unit_price or 0)}"
    cap = "上の枠に従う" if frame.min_delta is None else f"-{(-frame.min_delta):,}口まで"
    head = "最低開始単価" if frame.auction else "単価"
    return f"売り上限 {cap}（これまで {_signed(frame.net_delta)}口）・{head} {ui.pelica(frame.unit_price or 0)}"
