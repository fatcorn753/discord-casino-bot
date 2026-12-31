"""ブラックジャック卓（960×540）のラグジュアリー PNG 描画。"""

from collections.abc import Sequence

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from cogs.shared.visual import (
    VELVET_EMERALD,
    Palette,
    draw_chip_stack,
    draw_divider,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    draw_skin_mark,
    encode_webp,
    load_stage,
    luxury_backdrop,
    mincho,
    normalize_suit,
    palette_for_skin,
    paste_card_with_shadow,
    render_card_back,
    render_playing_card,
    sans,
    skin_id_of,
)
from domain.games import blackjack as bj_rules

_W, _H = 960, 540

_OUTCOME_META: dict[str, tuple[str, tuple[int, int, int, int], tuple[int, int, int]]] = {
    "blackjack": ("NATURAL BLACKJACK", (92, 62, 12, 240), (255, 232, 126)),
    "win": ("VICTORY", (16, 78, 52, 238), (110, 236, 178)),
    "push": ("PUSH  —  DRAW", (42, 48, 62, 235), (226, 232, 240)),
    "lose": ("DEFEAT", (96, 20, 32, 238), (252, 165, 175)),
    "bust": ("BUST", (108, 18, 28, 242), (252, 152, 164)),
}


def _draw_hand(
    img: Image.Image,
    cards: Sequence[tuple[str, str]],
    center_x: int,
    top_y: int,
    *,
    hide_second: bool = False,
    highlight: bool = False,
) -> None:
    cw, ch = 96, 134
    n = len(cards)
    if n == 0:
        return
    step = (cw + 18) if n <= 3 else min(86, max(44, (640 - cw) // max(1, n - 1)))
    total_w = cw + step * (n - 1)
    start_x = center_x - total_w // 2
    for idx, (rank, suit) in enumerate(cards):
        angle = (idx - (n - 1) / 2.0) * 2.2 if n <= 5 else 0.0
        px = start_x + idx * step
        py = top_y + abs(idx - (n - 1) / 2.0) * 3.0
        if hide_second and idx == 1:
            sprite = render_card_back(cw, ch)
        else:
            sprite = render_playing_card(rank, normalize_suit(suit), width=cw, height=ch, highlight=highlight)
        glow = (248, 214, 108, 130) if highlight else None
        paste_card_with_shadow(img, sprite, (px, int(py)), angle=angle, glow=glow)


def _draw_total_badge(
    draw: ImageDraw.ImageDraw, center_x: int, y: int, label: str, total_text: str, *, accent: tuple[int, int, int]
) -> None:
    txt = f"{label}  {total_text}"
    f = sans(15, bold=True)
    tw = int(draw.textlength(txt, font=f))
    draw_pill(
        draw,
        center_x - (tw + 26) // 2,
        y,
        txt,
        f,
        bg=(10, 22, 18, 228),
        fg=(248, 244, 232, 255),
        outline=(*accent, 215),
        pad_x=13,
        pad_y=4,
    )


def _table_surface(palette: Palette) -> Image.Image:
    """卓の下地。スキンの色があるときは、3D の卓の陰影を残したまま、その色に染める。"""
    stage = load_stage("3d/stage_blackjack_3d.jpg", (_W, _H))
    if stage is None:
        return luxury_backdrop(_W, _H, palette.bg_center, palette.bg_edge, grain=7).copy()
    if palette is VELVET_EMERALD:
        return stage.copy()
    r, g, b = palette.bg_center
    light = (min(255, r * 2), min(255, g * 2), min(255, b * 2))
    shade = ImageOps.autocontrast(stage.convert("L"), cutoff=1)
    return ImageOps.colorize(shade, black=palette.bg_edge, mid=palette.bg_center, white=light).convert("RGBA")


def render_blackjack_table(
    dealer_cards: Sequence[tuple[str, str]],
    player_cards: Sequence[tuple[str, str]],
    bet: int,
    *,
    reveal_dealer: bool = False,
    doubled: bool = False,
    outcome: str | None = None,
    net: int | None = None,
    skin: object = None,
) -> bytes:
    """ブラックジャック卓を描画する。"""
    p = palette_for_skin(skin_id_of(skin), default=VELVET_EMERALD)
    img = _table_surface(p)
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.065, corner_size=54)
    draw = ImageDraw.Draw(img, "RGBA")

    # 卓上アーチ風装飾ライン（ディーラー背後の控えめな飾り）＋タイトル可読性用ソフトシャドウ
    draw.arc((180, -140, _W - 180, 175), start=18, end=162, fill=(*p.gold, 56), width=2)
    title_bg = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    ImageDraw.Draw(title_bg).rounded_rectangle((_W // 2 - 170, 22, _W // 2 + 170, 72), radius=24, fill=(4, 10, 8, 175))
    img.alpha_composite(title_bg.filter(ImageFilter.GaussianBlur(radius=10)))
    draw_gold_text(
        img,
        (_W // 2, 28),
        "BLACKJACK",
        mincho(26),
        top_rgb=p.gold_light,
        mid_rgb=p.gold,
        bot_rgb=p.gold_dark,
        anchor="ma",
    )
    draw_skin_mark(img, skin, "BLACKJACK", mincho(26), (_W // 2, 44), size=30)
    draw.text(
        (_W // 2, 60),
        "PAYS 3 TO 2   •   DEALER STANDS ON ALL 17",
        font=sans(12, bold=True),
        fill=(226, 206, 152, 195),
        anchor="ma",
    )

    # ディーラー領域
    dealer_total = str(bj_rules.value(dealer_cards)) if reveal_dealer else "?"
    dealer_accent = p.danger if reveal_dealer and bj_rules.value(dealer_cards) > 21 else p.gold
    _draw_total_badge(draw, _W // 2, 76, "DEALER", dealer_total, accent=dealer_accent)
    _draw_hand(img, dealer_cards, _W // 2, 108, hide_second=not reveal_dealer)

    # 中央セパレータ & 賭け金チップ山
    draw_divider(draw, 110, _W - 110, 276, (*p.gold, 110))
    chip_count = 2 if bet < 1000 else (4 if bet < 10000 else 6)
    draw_chip_stack(img, (124, 388), chip_count, sprite="chip_gold.png" if bet >= 5000 else "chip_crimson.png", size=44)
    draw_panel(draw, (64, 424, 186, 480), fill=p.panel_fill, outline=(*p.gold, 170), radius=10)
    draw.text((125, 434), "BET", font=sans(11, bold=True), fill=(*p.muted, 255), anchor="ma")
    draw.text((125, 452), f"{bet:,}", font=sans(19, bold=True), fill=p.gold_light, anchor="ma")
    if doubled:
        draw_pill(
            draw,
            _W - 186,
            436,
            "DOUBLE DOWN",
            sans(12, bold=True),
            bg=(104, 72, 18, 232),
            fg=(255, 240, 178, 255),
            outline=(*p.gold, 230),
            pad_x=12,
            pad_y=5,
        )

    # プレイヤー領域
    player_val = bj_rules.value(player_cards)
    won = outcome in ("win", "blackjack")
    _draw_hand(img, player_cards, _W // 2, 326, highlight=won)
    p_accent = p.danger if player_val > 21 else (p.success if won else p.gold)
    _draw_total_badge(draw, _W // 2, 478, "YOU", str(player_val), accent=p_accent)

    # 決着リボン
    if outcome and outcome in _OUTCOME_META:
        label, bg_col, fg_rgb = _OUTCOME_META[outcome]
        draw.rectangle((0, 250, _W, 304), fill=(8, 12, 10, 212))
        draw.line([(0, 250), (_W, 250)], fill=(*fg_rgb, 210), width=2)
        draw.line([(0, 304), (_W, 304)], fill=(*fg_rgb, 210), width=2)
        draw_gold_text(
            img,
            (_W // 2, 277),
            label,
            mincho(28),
            top_rgb=(255, 250, 232),
            mid_rgb=fg_rgb,
            bot_rgb=(max(0, fg_rgb[0] - 60), max(0, fg_rgb[1] - 60), max(0, fg_rgb[2] - 50)),
            anchor="mm",
        )
        if net is not None:
            net_s = f"{net:+,} ペリカ"
            nw = int(draw.textlength(net_s, font=sans(16, bold=True)))
            draw_pill(
                draw,
                _W - nw - 68,
                260,
                net_s,
                sans(16, bold=True),
                bg=bg_col,
                fg=(255, 250, 240, 255),
                outline=(*fg_rgb, 220),
                pad_x=14,
                pad_y=5,
            )

    return encode_webp(img)
