"""地下パチンコ筐体液晶（960×540）の結果の描画（Activity 準拠）。"""

from collections.abc import Sequence

from PIL import Image, ImageDraw, ImageFilter

from cogs.shared.visual import (
    TEIAI_NOIR,
    Palette,
    draw_bloom_bar,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_skin_mark,
    encode_webp,
    load_stage,
    luxury_backdrop,
    mincho,
    palette_for_skin,
    sans,
    skin_id_of,
    symbol_sprite,
    truncate_text,
)

_W, _H = 960, 540


def _digit_gradient(ch: str) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    if ch == "7":
        return (255, 251, 235), (253, 224, 71), (239, 68, 68)
    if ch in ("1", "3", "5"):
        return (253, 164, 175), (225, 29, 72), (253, 224, 71)
    return (224, 242, 254), (56, 189, 248), (2, 132, 199)


def _draw_reel_box(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    *,
    gold_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
    lit: bool,
) -> None:
    x0, y0, x1, y1 = box
    fill = (44, 32, 18, 255) if lit else (20, 17, 22, 255)
    sheen = (72, 54, 30, 255) if lit else (38, 34, 42, 255)
    outline = (*accent_rgb, 255) if lit else (*gold_rgb, 215)
    draw.rounded_rectangle((x0, y0, x1, y1), radius=14, fill=fill, outline=outline, width=4 if lit else 2)
    draw.rounded_rectangle((x0 + 5, y0 + 5, x1 - 5, y0 + 26), radius=9, fill=sheen)
    draw.rounded_rectangle(
        (x0 + 4, y0 + 4, x1 - 4, y1 - 4), radius=11, outline=(*gold_rgb, 255) if lit else (92, 82, 68, 255), width=1
    )
    ch = text[:1]
    keycap = ch.isdigit()
    sprite = None if keycap or text == "?" else symbol_sprite(text, 96)
    if sprite is not None:
        img.alpha_composite(sprite, ((x0 + x1) // 2 - 48, (y0 + y1) // 2 - 46))
        return
    if keycap:
        top_c, mid_c, bot_c = _digit_gradient(ch)
        if ch == "7":
            glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(glow).ellipse(
                ((x0 + x1) // 2 - 46, (y0 + y1) // 2 - 46, (x0 + x1) // 2 + 46, (y0 + y1) // 2 + 46),
                fill=(253, 224, 71, 68),
            )
            img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=12)))
        draw_gold_text(
            img,
            ((x0 + x1) // 2, (y0 + y1) // 2 + 2),
            ch,
            mincho(72),
            top_rgb=top_c,
            mid_rgb=mid_c,
            bot_rgb=bot_c,
            anchor="mm",
        )
        return
    draw.text(
        ((x0 + x1) // 2, (y0 + y1) // 2 + 2),
        ch,
        font=mincho(68),
        fill=(255, 244, 196) if lit else (232, 224, 210),
        anchor="mm",
    )


def _draw_neon_and_orbs(
    frame: Image.Image,
    led_col: tuple[int, int, int],
    orb_colors: Sequence[tuple[int, int, int]],
    gold_rgb: tuple[int, int, int],
) -> None:
    draw_bloom_bar(frame, (59, 82, 69, _H - 82), led_col, radius=5, glow_radius=12)
    draw_bloom_bar(frame, (_W - 69, 82, _W - 59, _H - 82), led_col, radius=5, glow_radius=12)
    bx0, by0, bx1, by1 = _W // 2 - 120, 74, _W // 2 + 120, 126
    orb_band = Image.new("RGBA", (bx1 - bx0, by1 - by0), (0, 0, 0, 0))
    ogdraw = ImageDraw.Draw(orb_band)
    for i, oc in enumerate(orb_colors):
        ox = (_W // 2 - 78 + i * 52) - bx0
        oy = 100 - by0
        if oc != (96, 98, 108):
            r = 14
            ogdraw.ellipse((ox - r, oy - r, ox + r, oy + r), fill=(*oc, 185))
    frame.alpha_composite(orb_band.filter(ImageFilter.GaussianBlur(radius=6)), (bx0, by0))
    draw = ImageDraw.Draw(frame, "RGBA")
    for i, oc in enumerate(orb_colors):
        ox = _W // 2 - 78 + i * 52
        draw.ellipse((ox - 10, 90, ox + 10, 110), fill=(*oc, 255), outline=(*gold_rgb, 215), width=2)
        draw.ellipse((ox - 5, 93, ox, 98), fill=(255, 255, 255, 255))


def _pachinko_shell_base(
    *,
    bet: int,
    sets: int,
    top_mult: int,
    skin: object,
) -> tuple[Image.Image, Palette, tuple[int, int, int], list[tuple[int, int, int]]]:
    p = palette_for_skin(skin_id_of(skin), default=TEIAI_NOIR)
    img = luxury_backdrop(_W, _H, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.05, corner_size=50)
    draw = ImageDraw.Draw(img, "RGBA")
    led_col = p.gold_light if top_mult >= 10 else p.accent
    cab_3d = load_stage("3d/pachinko_cabinet_3d.png", (_W, _H))
    if cab_3d is not None:
        img.alpha_composite(cab_3d, (0, 0))
    else:
        draw_panel(draw, (112, 124, _W - 112, 412), fill=(12, 10, 14, 238), outline=(*led_col, 220), radius=18, width=3)

    bet_txt = f"BET {bet:,}" + (f" × {sets}セット" if sets > 1 else "")
    draw_gold_text(
        img,
        (_W // 2, 26),
        "地下パチンコ",
        mincho(28),
        top_rgb=p.gold_light,
        mid_rgb=p.gold,
        bot_rgb=p.gold_dark,
        anchor="ma",
    )
    draw_skin_mark(img, skin, "地下パチンコ", mincho(28), (_W // 2, 46))
    draw.text((_W // 2, 62), bet_txt, font=sans(13, bold=True), fill=(*p.muted, 255), anchor="ma")

    orb_colors = [
        (228, 224, 216),
        (59, 130, 246),
        (239, 68, 68) if top_mult >= 10 else (96, 98, 108),
        (250, 204, 21) if top_mult >= 30 else (96, 98, 108),
    ]
    return img, p, led_col, orb_colors


def _draw_footer_plate(draw: ImageDraw.ImageDraw, p: Palette, top_mult: int, net: int) -> None:
    draw_panel(draw, (112, 434, _W - 112, 496), fill=p.panel_fill, outline=(*p.gold, 175), radius=12)
    nc = p.success if net > 0 else (p.danger if net < 0 else p.text)
    draw.text(
        (146, 465),
        f"最大倍率  +{top_mult}倍" if top_mult > 0 else "当たりなし",
        font=sans(18, bold=True),
        fill=p.gold_light,
        anchor="lm",
    )
    draw.text((_W - 146, 465), f"{net:+,} ペリカ", font=sans(26, bold=True), fill=nc, anchor="rm")


def render_pachinko_cabinet(
    *,
    bet: int,
    sets: int = 1,
    top_mult: int = 0,
    chains: int = 0,
    net: int = 0,
    headline: str = "",
    subline: str = "",
    reels: Sequence[str] = ("4️⃣", "2️⃣", "7️⃣"),
    skin: object = None,
) -> bytes:
    """地下パチンコ筐体の結果（800px WebP）。"""
    base, p, led_col, orb_colors = _pachinko_shell_base(bet=bet, sets=sets, top_mult=top_mult, skin=skin)
    _draw_footer_plate(ImageDraw.Draw(base, "RGBA"), p, top_mult, net)

    _draw_neon_and_orbs(base, led_col, orb_colors, p.gold)
    draw = ImageDraw.Draw(base, "RGBA")
    lit = top_mult >= 10
    for idx, val in enumerate(reels[:3]):
        rx0 = 186 + idx * 204
        _draw_reel_box(base, draw, (rx0, 152, rx0 + 180, 286), val, gold_rgb=p.gold, accent_rgb=led_col, lit=lit)
    main_txt = headline or (
        "激アツ確変"
        if top_mult >= 30
        else ("大当たり" if top_mult >= 10 else ("小当たり" if top_mult > 0 else "ハズレ"))
    )
    mid_c = (255, 214, 96) if top_mult >= 10 else (p.success if top_mult > 0 else p.muted)
    draw_gold_text(
        base,
        (_W // 2, 336),
        truncate_text(draw, main_txt, mincho(38), 660),
        mincho(38),
        top_rgb=(255, 250, 230),
        mid_rgb=mid_c,
        bot_rgb=(max(0, mid_c[0] - 58), max(0, mid_c[1] - 54), max(0, mid_c[2] - 44)),
        anchor="mm",
    )
    if subline or chains > 1:
        info = subline or f"{chains}連チャン ・ 最大 +{top_mult}倍"
        draw.text(
            (_W // 2, 382),
            truncate_text(draw, info, sans(16, bold=True), 640),
            font=sans(16, bold=True),
            fill=p.gold_light,
            anchor="mm",
        )
    return encode_webp(base)
