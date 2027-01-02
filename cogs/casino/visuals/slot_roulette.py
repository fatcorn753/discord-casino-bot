"""スロット筐体（960×540）とヨーロピアンルーレット盤（960×540）の描画。"""

import math
from collections.abc import Sequence
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

from cogs.shared.visual import (
    TEIAI_NOIR,
    Palette,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    draw_skin_mark,
    encode_animated_webp,
    encode_webp,
    load_sprite,
    load_stage,
    luxury_backdrop,
    mincho,
    palette_for_skin,
    paste_alpha,
    sans,
    skin_id_of,
    symbol_sprite,
    truncate_text,
)
from domain.games import roulette, slot

_W, _H = 960, 540

# Activity config.json の slotPayouts / slotLinePalette と統一
_SLOT_PAYOUTS: tuple[tuple[str, str], ...] = (
    ("7️⃣", "×100"),
    ("💎", "×20"),
    ("🔔", "×6"),
    ("🍇", "×3.5"),
    ("🍋", "×2"),
    ("🍒", "×1.2"),
)
_SLOT_LINE_PALETTE: tuple[tuple[int, int, int], ...] = (
    (253, 224, 71),
    (56, 189, 248),
    (251, 113, 133),
    (52, 211, 153),
    (192, 132, 252),
    (251, 146, 60),
    (244, 114, 182),
    (34, 211, 238),
)

# 標準ヨーロピアンルーレットのホイール順（時計回り、0 が真上）
_WHEEL_ORDER: tuple[int, ...] = (
    0,
    32,
    15,
    19,
    4,
    21,
    2,
    25,
    17,
    34,
    6,
    27,
    13,
    36,
    11,
    30,
    8,
    23,
    10,
    5,
    24,
    16,
    33,
    1,
    20,
    14,
    31,
    9,
    22,
    18,
    29,
    7,
    28,
    12,
    35,
    3,
    26,
)

_CELL_W, _CELL_H, _GAP_X, _GAP_Y = 186, 96, 18, 12
_BX0, _BY0, _BX1, _BY1 = 166, 92, _W - 166, 428
_GRID_X, _GRID_Y = _BX0 + 18, _BY0 + 12


def _draw_slot_payout_strip(img: Image.Image, draw: ImageDraw.ImageDraw, table: dict[str, str], p: Palette) -> None:
    """Activity の配当一覧バー（7️⃣×100〜🍒×1.2）を筐体上部へ描画する。"""
    item_w = 88
    total_w = item_w * len(_SLOT_PAYOUTS) + 20
    sx0 = (_W - total_w) // 2
    sy0, sy1 = 53, 81
    draw.rounded_rectangle(
        (sx0, sy0, sx0 + total_w, sy1),
        radius=14,
        fill=(10, 8, 8, 224),
        outline=(*p.gold, 118),
        width=1,
    )
    f_pay = sans(12, bold=True)
    x = sx0 + 16
    for sym, mult_txt in _SLOT_PAYOUTS:
        high = mult_txt in ("×100", "×20")
        if high:
            draw.rounded_rectangle((x - 4, sy0 + 4, x + 70, sy1 - 4), radius=9, fill=(92, 68, 14, 185))
        mapped = table.get(sym, sym)
        sprite = symbol_sprite(mapped, 19) or load_sprite("slot_icons/seven.png", (19, 19))
        img.alpha_composite(sprite, (x, sy0 + 4))
        draw.text(
            (x + 24, (sy0 + sy1) // 2), mult_txt, font=f_pay, fill=(254, 240, 138) if high else p.muted, anchor="lm"
        )
        x += item_w


def _draw_slot_winning_lines(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    winning_lines: Sequence[tuple[int, int, int]],
    centers: dict[int, tuple[int, int]],
) -> None:
    """Activity の slotLinePalette に準拠した Bloom 発光・細実線レーザー・ノードリングを描画する。"""
    lit_cells = {idx for line in winning_lines for idx in line}
    dim_layer = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    ddraw = ImageDraw.Draw(dim_layer)
    for idx in range(slot.SIZE * slot.SIZE):
        if idx in lit_cells:
            continue
        r, c = divmod(idx, slot.SIZE)
        cx0 = _GRID_X + c * (_CELL_W + _GAP_X)
        cy0 = _GRID_Y + r * (_CELL_H + _GAP_Y)
        ddraw.rounded_rectangle((cx0, cy0, cx0 + _CELL_W, cy0 + _CELL_H), radius=10, fill=(8, 6, 10, 142))
    img.alpha_composite(dim_layer)

    bloom = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(bloom)
    for idx in lit_cells:
        r, c = divmod(idx, slot.SIZE)
        cx0 = _GRID_X + c * (_CELL_W + _GAP_X)
        cy0 = _GRID_Y + r * (_CELL_H + _GAP_Y)
        bdraw.rounded_rectangle(
            (cx0 - 4, cy0 - 4, cx0 + _CELL_W + 4, cy0 + _CELL_H + 4),
            radius=12,
            outline=(255, 214, 72, 235),
            width=7,
        )
    for line_i, (i0, i1, i2) in enumerate(winning_lines):
        col = _SLOT_LINE_PALETTE[line_i % len(_SLOT_LINE_PALETTE)]
        bdraw.line([centers[i0], centers[i1], centers[i2]], fill=(*col, 115), width=8)
    img.alpha_composite(bloom.filter(ImageFilter.GaussianBlur(radius=5)))

    for idx in lit_cells:
        r, c = divmod(idx, slot.SIZE)
        cx0 = _GRID_X + c * (_CELL_W + _GAP_X)
        cy0 = _GRID_Y + r * (_CELL_H + _GAP_Y)
        draw.rounded_rectangle(
            (cx0 - 3, cy0 - 3, cx0 + _CELL_W + 3, cy0 + _CELL_H + 3),
            radius=11,
            outline=(255, 243, 176, 255),
            width=3,
        )
    for line_i, (i0, i1, i2) in enumerate(winning_lines):
        col = _SLOT_LINE_PALETTE[line_i % len(_SLOT_LINE_PALETTE)]
        draw.line([centers[i0], centers[i1], centers[i2]], fill=(*col, 220), width=2)
        for pt_idx in (i0, i1, i2):
            px, py = centers[pt_idx]
            draw.ellipse((px - 14, py - 14, px + 14, py + 14), outline=(*col, 210), width=2)


def _slot_base_canvas(
    grid: Sequence[str],
    *,
    stopped_cols: int,
    skin: object,
    bet: int,
    net: int | None,
    label: str,
    winning_lines: Sequence[tuple[int, int, int]],
    jackpot: bool,
    animated_spin: bool,
) -> tuple[Image.Image, dict[str, str], Palette]:
    sid = skin_id_of(skin)
    p = palette_for_skin(sid, default=TEIAI_NOIR)
    table = dict(getattr(skin, "reel_symbols", None) or {}) if skin is not None else {}

    img = luxury_backdrop(_W, _H, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.04, corner_size=50)
    draw = ImageDraw.Draw(img, "RGBA")

    title = "帝愛スロット — JACKPOT" if jackpot else "帝愛地下スロット"
    draw_gold_text(
        img, (_W // 2, 16), title, mincho(26), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark, anchor="ma"
    )
    draw_skin_mark(img, skin, title, mincho(26), (_W // 2, 32), size=26)
    if bet:
        draw_pill(
            draw,
            56,
            24,
            f"BET {bet:,} P",
            sans(12, bold=True),
            bg=p.panel_fill,
            fg=p.gold_light,
            outline=(*p.gold, 165),
            pad_x=11,
            pad_y=3,
        )
    _draw_slot_payout_strip(img, draw, table, p)

    cab_3d = load_stage("3d/slot_cabinet_3d.png", (_W, _H))
    if cab_3d is not None:
        img.alpha_composite(cab_3d, (0, 0))
    else:
        draw_panel(
            draw,
            (_BX0 - 10, _BY0 - 10, _BX1 + 10, _BY1 + 10),
            fill=(36, 20, 14, 255),
            outline=(*p.gold, 230),
            radius=18,
            width=3,
        )
        draw.rounded_rectangle(
            (_BX0, _BY0, _BX1, _BY1), radius=12, fill=(14, 12, 14, 255), outline=(*p.gold_dark, 200), width=2
        )

    centers: dict[int, tuple[int, int]] = {}
    spin_icon = load_sprite("slot_icons/spin.png", (76, 76))
    for idx in range(slot.SIZE * slot.SIZE):
        row, col = divmod(idx, slot.SIZE)
        cx0 = _GRID_X + col * (_CELL_W + _GAP_X)
        cy0 = _GRID_Y + row * (_CELL_H + _GAP_Y)
        centers[idx] = (cx0 + _CELL_W // 2, cy0 + _CELL_H // 2)
        if cab_3d is None:
            draw.rounded_rectangle(
                (cx0, cy0, cx0 + _CELL_W, cy0 + _CELL_H),
                radius=10,
                fill=(246, 239, 224, 255),
                outline=(*p.gold, 220),
                width=2,
            )
        if col < stopped_cols and idx < len(grid):
            sym = table.get(grid[idx], grid[idx])
            sprite = symbol_sprite(sym, 78) or load_sprite("slot_icons/seven.png", (78, 78))
            img.alpha_composite(sprite, (cx0 + (_CELL_W - 78) // 2, cy0 + (_CELL_H - 78) // 2))
        elif not animated_spin:
            img.alpha_composite(spin_icon, (cx0 + (_CELL_W - 76) // 2, cy0 + (_CELL_H - 76) // 2))

    if winning_lines and stopped_cols >= slot.SIZE:
        _draw_slot_winning_lines(img, draw, winning_lines, centers)

    draw_panel(draw, (140, 448, _W - 140, 502), fill=p.panel_fill, outline=(*p.gold, 175), radius=12)
    status_txt = label or ("回転中…" if stopped_cols < 3 else "ハズレ")
    draw.text(
        (168, 475), truncate_text(draw, status_txt, mincho(21), 430), font=mincho(21), fill=p.gold_light, anchor="lm"
    )
    if net is not None:
        nc = p.success if net > 0 else (p.danger if net < 0 else p.text)
        draw.text((_W - 168, 475), f"{net:+,} ペリカ", font=sans(22, bold=True), fill=nc, anchor="rm")
    elif bet:
        draw.text((_W - 168, 475), "8 LINES", font=sans(16, bold=True), fill=(*p.muted, 255), anchor="rm")

    return img, table, p


def _draw_spinning_reel_cell(
    frame: Image.Image,
    sprites: Sequence[Image.Image],
    cx0: int,
    cy0: int,
    phase: float,
) -> None:
    """セル内クリップで 2 枚の絵柄が滑らかに縦スクロールする回転表現を重ねる。"""
    pad = 6
    cw, ch = _CELL_W - pad * 2, _CELL_H - pad * 2
    cell = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    n = len(sprites)
    pos = phase % n
    base_i = int(pos)
    frac = pos - base_i
    spr_w, spr_h = sprites[0].size
    x = (cw - spr_w) // 2
    y_curr = int((ch - spr_h) // 2 + frac * ch)
    y_prev = y_curr - ch
    cell.alpha_composite(sprites[base_i % n], (x, y_curr))
    cell.alpha_composite(sprites[(base_i + 1) % n], (x, y_prev))
    frame.alpha_composite(cell, (cx0 + pad, cy0 + pad))


def render_slot_machine(
    grid: Sequence[str],
    *,
    stopped_cols: int = 3,
    skin: object = None,
    bet: int = 0,
    net: int | None = None,
    label: str = "",
    winning_lines: Sequence[tuple[int, int, int]] = (),
    jackpot: bool = False,
    animated: bool = False,
) -> bytes:
    """マホガニー＆真鍮ベゼルの 3×3 スロット筐体（800px WebP）。

    animated=True かつ未停止列があるとき、12 コマの縦スクロール回転 Animated WebP を返す。
    """
    spin_anim = animated and stopped_cols < slot.SIZE
    base, table, p = _slot_base_canvas(
        grid,
        stopped_cols=stopped_cols,
        skin=skin,
        bet=bet,
        net=net,
        label=label,
        winning_lines=winning_lines,
        jackpot=jackpot,
        animated_spin=spin_anim,
    )
    if not spin_anim:
        return encode_webp(base)

    sprites = [
        symbol_sprite(table.get(sym, sym), 72) or load_sprite("slot_icons/seven.png", (72, 72)) for sym in slot.SYMBOLS
    ]
    n_syms = len(sprites)
    unstopped = [(row, col) for row in range(slot.SIZE) for col in range(stopped_cols, slot.SIZE)]
    frames: list[Image.Image] = []
    for k in range(12):
        frame = base.copy()
        for row, col in unstopped:
            cx0 = _GRID_X + col * (_CELL_W + _GAP_X)
            cy0 = _GRID_Y + row * (_CELL_H + _GAP_Y)
            phase = (k / 12.0) * n_syms + row + col * 2.0
            _draw_spinning_reel_cell(frame, sprites, cx0, cy0, phase)
        # 回転中インジケーターの微光ドット
        fdraw = ImageDraw.Draw(frame, "RGBA")
        pulse = 160 + int(80 * math.sin(k * math.tau / 12.0))
        fdraw.ellipse((152, 471, 160, 479), fill=(*p.gold_light, pulse))
        frames.append(frame)
    return encode_animated_webp(frames, duration_ms=80, loop=0, quality=78, method=2)


@lru_cache(maxsize=2)
def _roulette_wheel_base(size: int = 396) -> Image.Image:
    """37 ポケット・ヨーロピアンルーレットの静的盤面ベースを 2x スーパーサンプリング生成。"""
    s = size * 2
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    cx = cy = s // 2
    outer_r = s // 2 - 14
    draw.ellipse((cx - outer_r - 8, cy - outer_r + 2, cx + outer_r + 8, cy + outer_r + 14), fill=(0, 0, 0, 145))
    draw.ellipse(
        (cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r),
        fill=(62, 30, 18, 255),
        outline=(218, 178, 86, 255),
        width=8,
    )
    bowl_r = int(outer_r * 0.90)
    draw.ellipse(
        (cx - bowl_r, cy - bowl_r, cx + bowl_r, cy + bowl_r),
        fill=(26, 18, 14, 255),
        outline=(168, 126, 46, 220),
        width=4,
    )

    seg_r = int(outer_r * 0.80)
    inner_r = int(outer_r * 0.56)
    step = 360.0 / 37.0
    for idx, num in enumerate(_WHEEL_ORDER):
        a0 = -90.0 - step / 2.0 + idx * step
        a1 = a0 + step
        if num == 0:
            col = (22, 124, 68, 255)
        elif num in roulette.RED:
            col = (164, 26, 44, 255)
        else:
            col = (24, 24, 28, 255)
        draw.pieslice(
            (cx - seg_r, cy - seg_r, cx + seg_r, cy + seg_r),
            start=a0,
            end=a1,
            fill=col,
            outline=(218, 182, 96, 220),
            width=2,
        )
        mid_ang = math.radians((a0 + a1) / 2.0)
        tx = cx + math.cos(mid_ang) * (seg_r * 0.86)
        ty = cy + math.sin(mid_ang) * (seg_r * 0.86)
        draw.text((tx, ty), str(num), font=sans(20, bold=True), fill=(250, 246, 236, 255), anchor="mm")

    draw.ellipse(
        (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
        fill=(46, 24, 16, 255),
        outline=(224, 186, 92, 245),
        width=5,
    )
    hub_r = int(inner_r * 0.42)
    draw.ellipse(
        (cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r),
        fill=(198, 156, 62, 255),
        outline=(255, 242, 194, 255),
        width=4,
    )
    for k in range(4):
        ang = math.radians(k * 90 + 45)
        x1 = cx + math.cos(ang) * int(inner_r * 0.78)
        y1 = cy + math.sin(ang) * int(inner_r * 0.78)
        draw.line([(cx, cy), (x1, y1)], fill=(238, 202, 108, 255), width=10)
        draw.ellipse((x1 - 12, y1 - 12, x1 + 12, y1 + 12), fill=(252, 234, 174, 255))
    return img.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=2)
def _numbered_wheel_disc(wheel_sz: int = 424) -> tuple[Image.Image, float, float]:
    """3D ホイール＋37 数字を合成した回転用ディスクをキャッシュする。"""
    wheel_3d = load_stage("3d/roulette_wheel_3d.png", (wheel_sz, wheel_sz))
    if wheel_3d is None:
        return _roulette_wheel_base(396), 126.0, 156.0
    disc = wheel_3d.copy()
    draw = ImageDraw.Draw(disc, "RGBA")
    cx = cy = wheel_sz // 2
    scale = wheel_sz / 512.0
    num_r = 186.0 * scale
    step = 360.0 / 37.0
    f_num = sans(12, bold=True)
    for idx_n, num in enumerate(_WHEEL_ORDER):
        mid_ang = math.radians(-90.0 + idx_n * step)
        tx = cx + math.cos(mid_ang) * num_r
        ty = cy + math.sin(mid_ang) * num_r
        draw.text((tx + 1, ty + 1), str(num), font=f_num, fill=(0, 0, 0, 210), anchor="mm")
        draw.text((tx, ty), str(num), font=f_num, fill=(255, 252, 244, 255), anchor="mm")
    return disc, 156.0 * scale, 216.0 * scale


def _draw_wheel_pointer(draw: ImageDraw.ImageDraw, cx: int, top_y: int) -> None:
    """Activity と揃えた 12 時位置の金色ポインター三角を描画する。"""
    pts_sh = [(cx - 10, top_y - 6), (cx + 10, top_y - 6), (cx, top_y + 16)]
    pts = [(cx - 10, top_y - 8), (cx + 10, top_y - 8), (cx, top_y + 14)]
    draw.polygon(pts_sh, fill=(0, 0, 0, 180))
    draw.polygon(pts, fill=(253, 224, 71, 255), outline=(92, 62, 12, 255))


def _draw_roulette_ball(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    ball_3d: Image.Image | None,
    cx: int,
    cy: int,
    radius: float,
    ang_rad: float,
    *,
    highlight: bool = False,
    opacity: float = 1.0,
) -> None:
    bx = cx + math.cos(ang_rad) * radius
    by = cy + math.sin(ang_rad) * radius
    if highlight:
        ring = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse((bx - 16, by - 16, bx + 16, by + 16), outline=(255, 224, 96, 245), width=4)
        img.alpha_composite(ring.filter(ImageFilter.GaussianBlur(radius=3)))
        draw.ellipse((bx - 14, by - 14, bx + 14, by + 14), outline=(255, 242, 168, 255), width=2)
    if ball_3d is not None:
        paste_alpha(img, ball_3d, (int(bx) - 10, int(by) - 10), opacity=opacity)
    else:
        a = int(255 * opacity)
        draw.ellipse((bx - 9, by - 9, bx + 9, by + 9), fill=(255, 253, 248, a), outline=(140, 128, 108, a), width=2)


def _roulette_base_canvas(
    bet_label: str,
    bet: int,
    *,
    result: int | None,
    won: bool | None,
    net: int | None,
    skin: object,
) -> tuple[Image.Image, int, int, int, int]:
    p = palette_for_skin(skin_id_of(skin), default=TEIAI_NOIR)
    img = luxury_backdrop(_W, _H, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.04, corner_size=50)
    draw = ImageDraw.Draw(img, "RGBA")

    wheel_sz = 424
    wx, wy = 60, 58
    sh = Image.new("RGBA", (wheel_sz + 24, wheel_sz + 24), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse((18, 24, sh.width - 18, sh.height - 12), fill=(0, 0, 0, 175))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(radius=9)), (wx - 12, wy - 12))

    # 右パネル: 賭け内容・出目メダリオン・収支
    draw_panel(draw, (518, 66, _W - 46, _H - 66), fill=p.panel_fill, outline=(*p.gold, 180), radius=14)
    draw_gold_text(
        img, (716, 98), "ROULETTE", mincho(28), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark, anchor="ma"
    )
    draw_skin_mark(img, skin, "ROULETTE", mincho(28), (716, 118))
    draw.text(
        (716, 140),
        f"賭け: {truncate_text(draw, bet_label, sans(16, bold=True), 340)}",
        font=sans(16, bold=True),
        fill=p.text,
        anchor="ma",
    )
    draw.text((716, 168), f"BET {bet:,} ペリカ", font=sans(15, bold=True), fill=(*p.muted, 255), anchor="ma")

    mx, my, mr = 716, 276, 66
    if result is not None:
        color_name = roulette.color_of(result)
        mc = (
            (22, 132, 72, 255)
            if color_name == "緑"
            else ((172, 28, 44, 255) if color_name == "赤" else (24, 24, 28, 255))
        )
        draw.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=mc, outline=(*p.gold_light, 240), width=5)
        draw.text((mx, my - 6), str(result), font=mincho(48), fill=(255, 250, 240), anchor="mm")
        draw.text((mx, my + 34), color_name, font=sans(14, bold=True), fill=(246, 232, 198), anchor="mm")
    else:
        draw.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=(26, 22, 24, 235), outline=(*p.gold, 160), width=3)
        draw.text((mx, my), "回転中", font=mincho(24), fill=p.gold_light, anchor="mm")

    if won is not None and net is not None:
        tag = "的中！" if won else "ハズレ"
        fg = p.success if won else p.danger
        pill_txt = f"{tag}   {net:+,} P"
        ptw = int(draw.textlength(pill_txt, font=sans(19, bold=True)))
        draw_pill(
            draw,
            716 - (ptw + 44) // 2,
            372,
            pill_txt,
            sans(19, bold=True),
            bg=(16, 68, 48, 235) if won else (102, 22, 34, 235),
            fg=(255, 250, 242, 255),
            outline=(*fg, 230),
            pad_x=22,
            pad_y=7,
        )
    return img, wx, wy, wheel_sz, 396


def render_roulette_wheel(
    bet_label: str,
    bet: int,
    *,
    result: int | None = None,
    won: bool | None = None,
    net: int | None = None,
    skin: object = None,
    animated: bool = False,
) -> bytes:
    """ヨーロピアンルーレット盤（800px WebP）。回転中は animated=True で盤面＋球逆回転の 12 コマを返す。"""
    base, wx, wy, wheel_sz, fallback_sz = _roulette_base_canvas(
        bet_label, bet, result=result, won=won, net=net, skin=skin
    )
    disc, ball_pocket_r, ball_orbit_r = _numbered_wheel_disc(wheel_sz)
    is_3d = disc.size[0] == wheel_sz
    draw_x, draw_y = (wx, wy) if is_3d else (74, 72)
    disc_sz = wheel_sz if is_3d else fallback_sz
    cx, cy = draw_x + disc_sz // 2, draw_y + disc_sz // 2
    ball_3d = load_stage("3d/roulette_ball_3d.png", (20, 20))

    if result is None and animated:
        # 外周ポケット数字を鮮明に保ちつつ、中央ターレットを時計回り・玉を反時計回り＋残像で回転させる
        base.alpha_composite(disc, (draw_x, draw_y))
        r_in = int(disc_sz * 0.255)
        inner_mask = Image.new("L", disc.size, 0)
        mid = disc_sz // 2
        ImageDraw.Draw(inner_mask).ellipse((mid - r_in, mid - r_in, mid + r_in, mid + r_in), fill=255)
        frames: list[Image.Image] = []
        for k in range(12):
            frame = base.copy()
            rot_in = disc.rotate(-k * 30.0, resample=Image.Resampling.BILINEAR, expand=False)
            frame.paste(rot_in, (draw_x, draw_y), inner_mask)
            fdraw = ImageDraw.Draw(frame, "RGBA")
            ang = math.radians(-90.0 - k * 30.0)
            _draw_roulette_ball(frame, fdraw, ball_3d, cx, cy, ball_orbit_r, ang + math.radians(16), opacity=0.25)
            _draw_roulette_ball(frame, fdraw, ball_3d, cx, cy, ball_orbit_r, ang + math.radians(8), opacity=0.5)
            _draw_roulette_ball(frame, fdraw, ball_3d, cx, cy, ball_orbit_r, ang)
            _draw_wheel_pointer(fdraw, cx, draw_y - 2)
            frames.append(frame)
        return encode_animated_webp(frames, duration_ms=85, loop=0, quality=76, method=2)

    base.alpha_composite(disc, (draw_x, draw_y))
    draw = ImageDraw.Draw(base, "RGBA")
    step = 360.0 / 37.0
    target_num = result if result is not None else 0
    idx = _WHEEL_ORDER.index(target_num) if target_num in _WHEEL_ORDER else 0
    ang = math.radians(-90.0 + idx * step if result is not None else -38.0)
    ball_r = ball_pocket_r if result is not None else ball_orbit_r
    _draw_roulette_ball(base, draw, ball_3d, cx, cy, ball_r, ang, highlight=result is not None)
    _draw_wheel_pointer(draw, cx, draw_y - 2)
    return encode_webp(base)
