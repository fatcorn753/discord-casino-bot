"""沼パチンコ筐体液晶（960×540）のラグジュアリー描画（Activity 準拠・Animated WebP 対応）。"""

import math
from collections.abc import Sequence

from PIL import Image, ImageDraw, ImageFilter

from cogs.shared.visual import (
    TEIAI_NOIR,
    Palette,
    draw_bloom_bar,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    draw_skin_mark,
    encode_animated_webp,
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
_LCD_BOX = (122, 130, _W - 122, 408)
_PIN_ROWS = 4
_BALL_COUNT = 5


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


def _draw_symbol_strip(img: Image.Image, skin: object, y: int = 140) -> None:
    """液晶の上端に、スキンの絵柄を並べる（この絵は演出の間ずっと残る。出目は明かさない）。"""
    symbols = list(dict.fromkeys((getattr(skin, "reel_symbols", None) or {}).values()))
    sprites = [s for s in (symbol_sprite(x, 28) for x in symbols) if s is not None]
    x = _W // 2 - (len(sprites) * 38 - 10) // 2
    for sprite in sprites:
        img.alpha_composite(sprite, (x, y))
        x += 38


def _blend_rgb(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


def _pin_positions() -> list[tuple[int, int]]:
    lx0, ly0, lx1, ly1 = _LCD_BOX
    w = lx1 - lx0
    pins: list[tuple[int, int]] = []
    top_y, bot_y = ly0 + 58, ly1 - 88
    row_step = (bot_y - top_y) / max(1, _PIN_ROWS - 1)
    for r in range(_PIN_ROWS):
        cols = 11 if r % 2 == 0 else 10
        pad = int(w * (0.09 if r % 2 == 0 else 0.13))
        col_step = (w - pad * 2) / max(1, cols - 1)
        py = int(top_y + r * row_step)
        for c in range(cols):
            px = int(lx0 + pad + c * col_step)
            if r == _PIN_ROWS - 1 and abs(px - _W // 2) < 42:
                continue
            pins.append((px, py))
    return pins


def _build_launch_board_static(p: Palette) -> tuple[Image.Image, list[tuple[int, int]]]:
    """Activity PachinkoBoardCanvas 準拠の沼釘盤面ベース層を生成する。"""
    lx0, ly0, lx1, ly1 = _LCD_BOX
    lw, lh = lx1 - lx0, ly1 - ly0
    c_center = _blend_rgb((23, 61, 49), p.bg_center, 0.35)
    c_edge = _blend_rgb((6, 16, 13), p.bg_edge, 0.45)
    board = luxury_backdrop(lw, lh, c_center, c_edge, grain=3).copy()
    bdraw = ImageDraw.Draw(board, "RGBA")
    for frac in (0.12, 0.24, 0.36, 0.48, 0.60, 0.72, 0.84):
        gx = int(lw * frac)
        bdraw.line([(gx, 0), (gx, lh)], fill=(*p.gold, 22), width=1)
    pins = _pin_positions()
    for px, py in pins:
        rx, ry = px - lx0, py - ly0
        bdraw.ellipse((rx - 5, ry - 5, rx + 5, ry + 5), fill=(92, 61, 13, 255), outline=(216, 174, 83, 255), width=1)
        bdraw.ellipse((rx - 3, ry - 3, rx + 3, ry + 3), fill=(246, 214, 118, 255))
        bdraw.ellipse((rx - 2, ry - 2, rx, ry), fill=(255, 252, 236, 255))
    mask = Image.new("L", (lw, lh), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, lw - 1, lh - 1), radius=10, fill=255)
    out = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    out.paste(board, (0, 0), mask)
    return out, pins


def _draw_launch_dynamic(
    frame: Image.Image,
    pins: Sequence[tuple[int, int]],
    k: int,
    n_frames: int,
    headline: str,
    p: Palette,
) -> None:
    """打ち出し玉・火花・START チャッカー発光の 1 フレームを描画する。"""
    lx0, ly0, lx1, ly1 = _LCD_BOX
    draw = ImageDraw.Draw(frame, "RGBA")
    cx, cy = _W // 2, ly1 - 40
    hit_flash = False
    for b in range(_BALL_COUNT):
        prog = ((k / n_frames) + b / _BALL_COUNT) % 1.0
        is_winner = b in (0, 2)
        start_x = cx + (b - 2) * 108
        drift = math.sin(prog * math.pi * 5 + b * 1.7) * (24 if is_winner else 38)
        bx = start_x + (cx - start_x) * (prog**1.35 if is_winner else prog * 0.45) + drift
        bx = max(lx0 + 26, min(lx1 - 26, bx))
        by = ly0 + 18 + (ly1 - ly0 - 28) * (prog**1.18)
        if is_winner and prog > 0.80:
            hit_flash = True
            continue
        col = (254, 240, 138) if is_winner else (226, 232, 240)
        for t_i in (2, 1):
            tp = max(0.0, prog - t_i * 0.045)
            tx = (
                start_x
                + (cx - start_x) * (tp**1.35 if is_winner else tp * 0.45)
                + math.sin(tp * math.pi * 5 + b * 1.7) * 26
            )
            ty = ly0 + 18 + (ly1 - ly0 - 28) * (tp**1.18)
            tr = 5 - t_i
            draw.ellipse((tx - tr, ty - tr, tx + tr, ty + tr), fill=(*col, 72))
        draw.ellipse((bx - 7, by - 7, bx + 7, by + 7), fill=(*col, 255), outline=(64, 54, 34, 220), width=1)
        draw.ellipse((bx - 3, by - 4, bx, by - 1), fill=(255, 255, 255, 255))

    if pins:
        sp_px, sp_py = pins[(k * 7) % len(pins)]
        draw.ellipse((sp_px - 6, sp_py - 6, sp_px + 6, sp_py + 6), fill=(254, 240, 138, 195))

    if hit_flash:
        hg = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
        ImageDraw.Draw(hg).rounded_rectangle((cx - 58, cy - 22, cx + 58, cy + 22), radius=10, fill=(253, 224, 71, 185))
        frame.alpha_composite(hg.filter(ImageFilter.GaussianBlur(radius=8)))
    fill_h = (254, 240, 138, 255) if hit_flash else (200, 150, 46, 255)
    draw.rounded_rectangle(
        (cx - 52, cy - 15, cx + 52, cy + 15), radius=7, fill=fill_h, outline=(255, 248, 214, 255), width=2
    )
    draw.text((cx, cy + 1), "START", font=sans(14, bold=True), fill=(22, 16, 4, 255), anchor="mm")
    txt = headline or "玉を打ち出し中…"
    tw = int(draw.textlength(txt, font=sans(15, bold=True)))
    draw_pill(
        draw,
        cx - (tw + 26) // 2,
        ly0 + 18,
        txt,
        sans(15, bold=True),
        bg=(10, 14, 14, 210),
        fg=p.gold_light,
        outline=(*p.gold, 170),
        pad_x=13,
        pad_y=3,
    )


def _draw_push_dynamic(
    frame: Image.Image,
    k: int,
    n_frames: int,
    p: Palette,
) -> None:
    """Activity .push-button-live 準拠の集中線＋立体深紅 PUSH!! ドーム＋金リングを描く。"""
    lx0, ly0, lx1, ly1 = _LCD_BOX
    cx, cy = _W // 2, 252
    aura = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    adraw = ImageDraw.Draw(aura)
    rot = (k / n_frames) * 30.0
    for i in range(12):
        a0 = rot + i * 30.0
        adraw.pieslice((cx - 320, cy - 320, cx + 320, cy + 320), start=a0, end=a0 + 10.0, fill=(244, 63, 94, 58))
    cropped = aura.crop(_LCD_BOX)
    frame.alpha_composite(cropped, (lx0, ly0))

    pulse = math.sin(k * math.tau / n_frames)
    r = int(66 + pulse * 4)
    glow = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((cx - r - 12, cy - r - 12, cx + r + 12, cy + r + 12), fill=(244, 63, 94, 185))
    frame.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=10)))

    draw = ImageDraw.Draw(frame, "RGBA")
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(159, 18, 57, 255), outline=(254, 205, 211, 255), width=4)
    draw.ellipse((cx - r + 10, cy - r + 8, cx + r - 10, cy + r - 18), fill=(225, 29, 72, 255))
    draw.ellipse((cx - r + 24, cy - r + 14, cx + r - 38, cy - 6), fill=(251, 113, 133, 215))
    start_deg = -90.0 + (k / n_frames) * 360.0
    draw.arc(
        (cx - r - 9, cy - r - 9, cx + r + 9, cy + r + 9),
        start=start_deg,
        end=start_deg + 250.0,
        fill=(253, 224, 71, 255),
        width=5,
    )

    draw_gold_text(
        frame,
        (cx, cy - 8),
        "PUSH!!",
        mincho(28),
        top_rgb=(255, 251, 235),
        mid_rgb=(255, 240, 210),
        bot_rgb=(254, 205, 211),
        anchor="mm",
    )
    draw.text((cx, cy + 28), "押せ！", font=sans(16, bold=True), fill=(254, 240, 138, 255), anchor="mm")
    draw.text((cx, 372), "運命の一撃 — ボタンを押せ", font=mincho(22), fill=p.gold_light, anchor="mm")


def _draw_neon_and_orbs(
    frame: Image.Image,
    led_col: tuple[int, int, int],
    orb_colors: Sequence[tuple[int, int, int]],
    gold_rgb: tuple[int, int, int],
    *,
    orb_pulse: int = 0,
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
            r = 14 + orb_pulse
            ogdraw.ellipse((ox - r, oy - r, ox + r, oy + r), fill=(*oc, 185))
    frame.alpha_composite(orb_band.filter(ImageFilter.GaussianBlur(radius=6)), (bx0, by0))
    draw = ImageDraw.Draw(frame, "RGBA")
    for i, oc in enumerate(orb_colors):
        ox = _W // 2 - 78 + i * 52
        draw.ellipse((ox - 10, 90, ox + 10, 110), fill=(*oc, 255), outline=(*gold_rgb, 215), width=2)
        draw.ellipse((ox - 5, 93, ox, 98), fill=(255, 255, 255, 255))


def _pachinko_shell_base(
    *,
    stage: str,
    bet: int,
    sets: int,
    top_mult: int,
    skin: object,
) -> tuple[Image.Image, Palette, tuple[int, int, int], list[tuple[int, int, int]]]:
    p = palette_for_skin(skin_id_of(skin), default=TEIAI_NOIR)
    img = luxury_backdrop(_W, _H, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.05, corner_size=50)
    draw = ImageDraw.Draw(img, "RGBA")
    led_col = p.danger if stage == "push" else (p.gold_light if top_mult >= 10 else p.accent)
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
        (59, 130, 246) if stage != "launch" else (96, 98, 108),
        (239, 68, 68) if (stage == "push" or top_mult >= 10) else (96, 98, 108),
        (250, 204, 21) if (stage == "push" or top_mult >= 30) else (96, 98, 108),
    ]
    return img, p, led_col, orb_colors


def _draw_footer_plate(draw: ImageDraw.ImageDraw, p: Palette, top_mult: int, net: int | None) -> None:
    draw_panel(draw, (112, 434, _W - 112, 496), fill=p.panel_fill, outline=(*p.gold, 175), radius=12)
    if net is not None:
        nc = p.success if net > 0 else (p.danger if net < 0 else p.text)
        draw.text(
            (146, 465),
            f"最大倍率  +{top_mult}倍" if top_mult > 0 else "当たりなし",
            font=sans(18, bold=True),
            fill=p.gold_light,
            anchor="lm",
        )
        draw.text((_W - 146, 465), f"{net:+,} ペリカ", font=sans(26, bold=True), fill=nc, anchor="rm")
        return
    draw_pill(
        draw,
        _W // 2 - 74,
        449,
        "100発 打ち出し中",
        sans(15, bold=True),
        bg=(48, 32, 16, 228),
        fg=p.gold_light,
        outline=(*p.gold, 185),
        pad_x=18,
        pad_y=5,
    )


def render_pachinko_cabinet(
    *,
    stage: str,
    bet: int,
    sets: int = 1,
    top_mult: int = 0,
    chains: int = 0,
    net: int | None = None,
    headline: str = "",
    subline: str = "",
    reels: Sequence[str] = ("4️⃣", "2️⃣", "7️⃣"),
    skin: object = None,
    animated: bool = False,
) -> bytes:
    """沼パチンコ筐体（800px WebP）。

    launch (12 コマ) と push (10 コマ) は animated=True で滑らかな Animated WebP を返す。
    """
    base, p, led_col, orb_colors = _pachinko_shell_base(stage=stage, bet=bet, sets=sets, top_mult=top_mult, skin=skin)
    _draw_footer_plate(ImageDraw.Draw(base, "RGBA"), p, top_mult, net)

    if stage == "launch":
        board_bg, pins = _build_launch_board_static(p)
        base.alpha_composite(board_bg, _LCD_BOX[:2])
        _draw_symbol_strip(base, skin, y=134)
        if not animated:
            _draw_neon_and_orbs(base, led_col, orb_colors, p.gold)
            _draw_launch_dynamic(base, pins, 2, 12, headline, p)
            return encode_webp(base)
        frames: list[Image.Image] = []
        for k in range(12):
            frame = base.copy()
            pulse = 1 if (k // 3) % 2 else 0
            c_scale = 0.85 + 0.15 * math.sin(k * math.tau / 12.0)
            led_k = (int(led_col[0] * c_scale), int(led_col[1] * c_scale), int(led_col[2] * c_scale))
            _draw_neon_and_orbs(frame, led_k, orb_colors, p.gold, orb_pulse=pulse)
            _draw_launch_dynamic(frame, pins, k, 12, headline, p)
            frames.append(frame)
        return encode_animated_webp(frames, duration_ms=90, loop=0, quality=78, method=2)

    if stage == "push":
        _draw_symbol_strip(base, skin, y=134)
        if not animated:
            _draw_neon_and_orbs(base, led_col, orb_colors, p.gold)
            _draw_push_dynamic(base, 0, 10, p)
            return encode_webp(base)
        frames = []
        for k in range(10):
            frame = base.copy()
            lit = 0.72 + 0.28 * abs(math.sin(k * math.pi / 5.0))
            led_k = (min(255, int(led_col[0] * lit)), min(255, int(led_col[1] * lit)), min(255, int(led_col[2] * lit)))
            _draw_neon_and_orbs(frame, led_k, orb_colors, p.gold, orb_pulse=k % 2)
            _draw_push_dynamic(frame, k, 10, p)
            frames.append(frame)
        return encode_animated_webp(frames, duration_ms=90, loop=0, quality=78, method=2)

    # result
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
