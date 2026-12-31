"""テキサスホールデム卓（960×560）と専用手札パネル（760×300）の描画。"""

from collections.abc import Mapping, Sequence

from PIL import Image, ImageDraw

from cogs.shared.visual import (
    VELVET_EMERALD,
    draw_chip_stack,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    encode_webp,
    load_sprite,
    load_stage,
    luxury_backdrop,
    mincho,
    normalize_suit,
    paste_card_with_shadow,
    render_card_back,
    render_playing_card,
    sans,
    truncate_text,
)
from domain.games import poker as rules

_TW, _TH = 960, 560
_HW, _HH = 760, 300

# 2〜6 席の楕円周囲座標 (cx, cy)
_SEAT_LAYOUTS: dict[int, tuple[tuple[int, int], ...]] = {
    2: ((480, 96), (480, 466)),
    3: ((220, 128), (740, 128), (480, 466)),
    4: ((210, 126), (750, 126), (750, 444), (210, 444)),
    5: ((205, 118), (480, 84), (755, 118), (745, 444), (215, 444)),
    6: ((196, 120), (480, 82), (764, 120), (764, 442), (480, 478), (196, 442)),
}


def _card_sprite(card: rules.Card, w: int, h: int, *, highlight: bool = False) -> Image.Image:
    rank, suit = card
    return render_playing_card(rules.RANK_LABEL[rank], normalize_suit(suit), width=w, height=h, highlight=highlight)


def _draw_seat_plate(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    center: tuple[int, int],
    *,
    name: str,
    stack: int,
    total_bet: int,
    folded: bool,
    all_in: bool,
    active: bool,
    winner: bool,
    show_cards: Sequence[rules.Card],
    hand_label: str,
) -> None:
    p = VELVET_EMERALD
    pw, ph = 256, 88
    cx, cy = center
    x0, y0 = cx - pw // 2, cy - ph // 2
    x1, y1 = x0 + pw, y0 + ph

    if winner:
        outline = (255, 226, 112, 255)
        fill = (48, 36, 14, 240)
        bw = 3
    elif active:
        outline = (*p.gold_light, 255)
        fill = (20, 42, 34, 242)
        bw = 3
    elif all_in:
        outline = (*p.danger, 240)
        fill = (46, 14, 22, 236)
        bw = 2
    elif folded:
        outline = (110, 116, 120, 140)
        fill = (18, 22, 22, 190)
        bw = 1
    else:
        outline = (*p.gold, 150)
        fill = p.panel_fill
        bw = 1

    draw_panel(draw, (x0, y0, x1, y1), fill=fill, outline=outline, radius=12, width=bw)

    if winner:
        img.alpha_composite(load_sprite("crown_gold.png", (24, 24)), (x0 + 10, y0 - 14))

    name_col = (154, 158, 162, 220) if folded else (248, 244, 232, 255)
    f_name = sans(15, bold=True)
    text_max_w = 154 if show_cards else 166
    draw.text((x0 + 12, y0 + 10), truncate_text(draw, name, f_name, 128), font=f_name, fill=name_col)

    status_txt = "FOLD" if folded else ("ALL-IN" if all_in else ("TURN" if active else ""))
    if status_txt:
        # Activity .poker-seat-badge 準拠（WIN=金, ALL-IN=#fb7185, FOLD=#cbd5e1）
        if all_in:
            s_bg, s_fg, s_ol = (136, 20, 48, 228), (254, 205, 211, 255), (251, 113, 133, 240)
        elif active:
            s_bg, s_fg, s_ol = (112, 82, 20, 230), (254, 240, 138, 255), (253, 224, 71, 240)
        else:
            s_bg, s_fg, s_ol = (56, 62, 72, 215), (203, 213, 225, 255), (148, 163, 184, 180)
        sw = int(draw.textlength(status_txt, font=sans(10, bold=True)))
        draw_pill(
            draw,
            x1 - sw - 22,
            y0 + 7,
            status_txt,
            sans(10, bold=True),
            bg=s_bg,
            fg=s_fg,
            outline=s_ol,
            pad_x=7,
            pad_y=2,
        )
    elif winner:
        sw = int(draw.textlength("WIN", font=sans(10, bold=True)))
        draw_pill(
            draw,
            x1 - sw - 22,
            y0 + 7,
            "WIN",
            sans(10, bold=True),
            bg=(118, 86, 16, 235),
            fg=(254, 240, 138, 255),
            outline=(253, 224, 71, 245),
            pad_x=7,
            pad_y=2,
        )

    draw.text(
        (x0 + 12, y0 + 35), f"{stack:,} P", font=sans(19, bold=True), fill=p.gold_light if not folded else name_col
    )
    sub = hand_label if hand_label else (f"BET {total_bet:,}" if total_bet > 0 else "WAIT")
    draw.text(
        (x0 + 12, y0 + 62),
        truncate_text(draw, sub, sans(12, bold=True), text_max_w),
        font=sans(12, bold=True),
        fill=(198, 204, 198, 230),
    )

    if show_cards:
        cw, ch = 38, 52
        base_x = x1 - 50 if len(show_cards) == 1 else x1 - 76
        for idx, c in enumerate(show_cards[:2]):
            paste_card_with_shadow(img, _card_sprite(c, cw, ch, highlight=winner), (base_x + idx * 28, y0 + 30))


def render_poker_table(
    board: Sequence[rules.Card],
    pot: int,
    street_label: str,
    seats: Sequence[Mapping[str, object]],
    *,
    hand_tag: str = "",
    showdown: bool = False,
    winners: Sequence[int] = (),
) -> bytes:
    """楕円形ハイローラーポーカー卓（2〜6席）を描画する。"""
    p = VELVET_EMERALD
    img = luxury_backdrop(_TW, _TH, (18, 56, 44), (7, 16, 14), grain=7).copy()
    draw_luxury_frame(img, p, margin=12, watermark_opacity=0.0, corner_size=48)
    draw = ImageDraw.Draw(img, "RGBA")

    # 3D PBR マホガニー＆ベルベット楕円テーブル（欠損時はフラット楕円へフォールバック）
    table_3d = load_stage("3d/poker_table_3d.png", (_TW, _TH))
    if table_3d is not None:
        img.alpha_composite(table_3d, (0, 0))
    else:
        draw.ellipse((66, 144, _TW - 66, _TH - 122), fill=(52, 26, 18, 255), outline=(*p.gold, 210), width=4)
        draw.ellipse((84, 162, _TW - 84, _TH - 140), fill=(16, 72, 54, 255), outline=(*p.gold, 130), width=2)
        draw.ellipse((98, 176, _TW - 98, _TH - 154), outline=(*p.gold, 70), width=1)

    # 上部タイトル（小）
    title_txt = f"TEXAS HOLD'EM  •  {hand_tag}  •  {street_label}" if hand_tag else f"TEXAS HOLD'EM  •  {street_label}"
    draw.text((_TW // 2, 26), title_txt, font=sans(13, bold=True), fill=(*p.gold_light, 220), anchor="ma")

    # 中央5枚の場札
    cw, ch, gap = 74, 104, 12
    total_w = cw * 5 + gap * 4
    sx = (_TW - total_w) // 2
    sy = 216
    for i in range(5):
        px = sx + i * (cw + gap)
        if i < len(board):
            paste_card_with_shadow(img, _card_sprite(board[i], cw, ch, highlight=showdown), (px, sy))
        else:
            paste_card_with_shadow(img, render_card_back(cw, ch), (px, sy))

    # ポットチップ＆額
    draw_chip_stack(img, (_TW // 2 - 96, 362), 4, sprite="chip_gold.png", size=34)
    pot_txt = f"POT  {pot:,} P"
    pw_txt = int(draw.textlength(pot_txt, font=sans(19, bold=True)))
    draw_pill(
        draw,
        _TW // 2 - (pw_txt + 30) // 2 + 12,
        340,
        pot_txt,
        sans(19, bold=True),
        bg=(10, 22, 18, 232),
        fg=p.gold_light,
        outline=(*p.gold, 215),
        pad_x=15,
        pad_y=5,
    )

    n = max(2, min(6, len(seats)))
    layout = _SEAT_LAYOUTS[n]
    win_set = set(winners)
    for idx, seat in enumerate(seats[:6]):
        uid = int(str(seat.get("uid", 0)))
        raw_hole = seat.get("hole")
        show_cards: Sequence[rules.Card] = raw_hole if showdown and isinstance(raw_hole, Sequence) else ()
        _draw_seat_plate(
            img,
            draw,
            layout[idx],
            name=str(seat.get("name", "")),
            stack=int(str(seat.get("stack", 0))),
            total_bet=int(str(seat.get("total_bet", 0))),
            folded=bool(seat.get("folded", False)),
            all_in=bool(seat.get("all_in", False)),
            active=bool(seat.get("active", False)),
            winner=uid in win_set,
            show_cards=show_cards,
            hand_label=str(seat.get("hand_label", "")),
        )

    return encode_webp(img)


def render_poker_hand(
    hole: Sequence[rules.Card],
    board: Sequence[rules.Card],
    *,
    stack: int,
    total_bet: int,
    hand_name: str,
    hint: str,
    best_five: Sequence[rules.Card] = (),
) -> bytes:
    """参加者専用 Ephemeral パネル向けの手札・役ハイライト画像（760×300）。"""
    p = VELVET_EMERALD
    img = luxury_backdrop(_HW, _HH, p.bg_center, p.bg_edge, grain=6).copy()
    draw_luxury_frame(img, p, margin=12, watermark_opacity=0.05, corner_size=44)
    draw = ImageDraw.Draw(img, "RGBA")

    draw_gold_text(img, (38, 28), "YOUR HAND", mincho(20), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark)
    best_set = set(best_five)
    for idx, c in enumerate(hole[:2]):
        is_hi = c in best_set
        paste_card_with_shadow(
            img,
            _card_sprite(c, 108, 152, highlight=is_hi),
            (46 + idx * 114, 72),
            angle=-4.0 if idx == 0 else 4.0,
            glow=(248, 214, 108, 140) if is_hi else None,
        )

    # 右パネル: 現在の役 & 場札ミニ & 持ちペリカ
    draw_panel(draw, (300, 34, _HW - 34, _HH - 34), fill=p.panel_fill, outline=(*p.gold, 150), radius=12)
    draw.text((324, 52), "CURRENT HAND", font=sans(12, bold=True), fill=(*p.muted, 255))
    draw_gold_text(
        img,
        (324, 72),
        hand_name or "プリフロップ",
        mincho(30),
        top_rgb=p.gold_light,
        mid_rgb=p.gold,
        bot_rgb=p.gold_dark,
    )
    if hint:
        draw.text((324, 114), truncate_text(draw, hint, sans(14), 380), font=sans(14), fill=(228, 232, 224, 240))

    if board:
        for idx, c in enumerate(board[:5]):
            paste_card_with_shadow(img, _card_sprite(c, 50, 70, highlight=c in best_set), (324 + idx * 58, 144))

    draw.text((324, 228), f"持ちペリカ  {stack:,} P", font=sans(17, bold=True), fill=p.gold_light)
    draw.text((_HW - 52, 230), f"掛金計 {total_bet:,}", font=sans(14, bold=True), fill=(*p.muted, 255), anchor="ra")
    return encode_webp(img)
