"""スロット筐体（960×540）とヨーロピアンルーレット盤（960×540）の描画。"""

import math
from collections.abc import Sequence
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

from cogs.shared.visual import (
    TEIAI_NOIR,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    encode_animated_webp,
    encode_webp,
    load_sprite,
    load_stage,
    luxury_backdrop,
    mincho,
    palette_for_skin,
    sans,
    skin_id_of,
    truncate_text,
)
from domain.games import roulette, slot

_W, _H = 960, 540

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

_SYMBOL_ICON: dict[str, str] = {
    "🍒": "slot_icons/cherry.png",
    "🍋": "slot_icons/lemon.png",
    "🍇": "slot_icons/grape.png",
    "🔔": "slot_icons/bell.png",
    "💎": "slot_icons/diamond.png",
    "7️⃣": "slot_icons/seven.png",
    "🥜": "slot_icons/peanut.png",
    "🍢": "slot_icons/yakitori.png",
    "🍻": "slot_icons/cheers.png",
    "🥩": "slot_icons/steak.png",
    "🎟️": "slot_icons/ticket.png",
    "🍺": "slot_icons/beer.png",
}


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
) -> bytes:
    """マホガニー＆真鍮ベゼルの 3×3 スロット筐体（960×540）を描画する。"""
    sid = skin_id_of(skin)
    p = palette_for_skin(sid, default=TEIAI_NOIR)
    table = dict(getattr(skin, "reel_symbols", None) or {}) if skin is not None else {}

    img = luxury_backdrop(_W, _H, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.04, corner_size=50)
    draw = ImageDraw.Draw(img, "RGBA")

    title = "帝愛スロット — JACKPOT" if jackpot else "帝愛地下スロット"
    draw_gold_text(
        img, (_W // 2, 26), title, mincho(28), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark, anchor="ma"
    )
    if bet:
        draw.text(
            (_W // 2, 62),
            f"BET {bet:,} ペリカ  •  8 LINES",
            font=sans(13, bold=True),
            fill=(*p.muted, 255),
            anchor="ma",
        )

    # 3D PBR 筐体ベゼル＆曲面ドラム（欠損時はフラット枠へフォールバック）
    bx0, by0, bx1, by1 = 166, 92, _W - 166, 428
    cab_3d = load_stage("3d/slot_cabinet_3d.png", (_W, _H))
    if cab_3d is not None:
        img.alpha_composite(cab_3d, (0, 0))
    else:
        draw_panel(
            draw,
            (bx0 - 10, by0 - 10, bx1 + 10, by1 + 10),
            fill=(36, 20, 14, 255),
            outline=(*p.gold, 230),
            radius=18,
            width=3,
        )
        draw.rounded_rectangle(
            (bx0, by0, bx1, by1), radius=12, fill=(14, 12, 14, 255), outline=(*p.gold_dark, 200), width=2
        )

    cw, ch, gap_x, gap_y = 186, 96, 18, 12
    grid_x = bx0 + 18
    grid_y = by0 + 12
    centers: dict[int, tuple[int, int]] = {}
    spin_icon = load_sprite("slot_icons/spin.png", (76, 76))

    for row in range(slot.SIZE):
        for col in range(slot.SIZE):
            idx = row * slot.SIZE + col
            cx0 = grid_x + col * (cw + gap_x)
            cy0 = grid_y + row * (ch + gap_y)
            centers[idx] = (cx0 + cw // 2, cy0 + ch // 2)
            if cab_3d is None:
                draw.rounded_rectangle(
                    (cx0, cy0, cx0 + cw, cy0 + ch),
                    radius=10,
                    fill=(246, 239, 224, 255),
                    outline=(*p.gold, 220),
                    width=2,
                )
            if col < stopped_cols and idx < len(grid):
                sym = table.get(grid[idx], grid[idx])
                icon_path = _SYMBOL_ICON.get(sym, _SYMBOL_ICON.get(grid[idx], "slot_icons/seven.png"))
                sprite = load_sprite(icon_path, (78, 78))
                img.alpha_composite(sprite, (cx0 + (cw - 78) // 2, cy0 + (ch - 78) // 2))
            else:
                img.alpha_composite(spin_icon, (cx0 + (cw - 76) // 2, cy0 + (ch - 76) // 2))

    # 揃ったマスの Bloom 金枠ハイライト＋隙間だけ繋ぐ黄金インジケーター（絵柄を一切遮らない）
    if winning_lines and stopped_cols >= slot.SIZE:
        lit_cells = {idx for line in winning_lines for idx in line}
        bloom = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(bloom)
        for idx in lit_cells:
            r, c = divmod(idx, slot.SIZE)
            cx0 = grid_x + c * (cw + gap_x)
            cy0 = grid_y + r * (ch + gap_y)
            bdraw.rounded_rectangle(
                (cx0 - 4, cy0 - 4, cx0 + cw + 4, cy0 + ch + 4), radius=12, outline=(255, 214, 72, 235), width=7
            )
        img.alpha_composite(bloom.filter(ImageFilter.GaussianBlur(radius=6)))
        for idx in lit_cells:
            r, c = divmod(idx, slot.SIZE)
            cx0 = grid_x + c * (cw + gap_x)
            cy0 = grid_y + r * (ch + gap_y)
            draw.rounded_rectangle(
                (cx0 - 3, cy0 - 3, cx0 + cw + 3, cy0 + ch + 3), radius=11, outline=(255, 240, 172, 255), width=3
            )
        for i0, i1, i2 in winning_lines:
            for a, b in ((i0, i1), (i1, i2)):
                mx = (centers[a][0] + centers[b][0]) // 2
                my = (centers[a][1] + centers[b][1]) // 2
                draw.ellipse(
                    (mx - 7, my - 7, mx + 7, my + 7), fill=(255, 228, 108, 255), outline=(120, 78, 12, 255), width=2
                )

    # 下部リザルトプレート
    draw_panel(draw, (140, 448, _W - 140, 502), fill=p.panel_fill, outline=(*p.gold, 175), radius=12)
    status_txt = label or ("回転中…" if stopped_cols < 3 else "ハズレ")
    draw.text(
        (168, 475), truncate_text(draw, status_txt, mincho(21), 430), font=mincho(21), fill=p.gold_light, anchor="lm"
    )
    if net is not None:
        nc = p.success if net > 0 else (p.danger if net < 0 else p.text)
        draw.text((_W - 168, 475), f"{net:+,} ペリカ", font=sans(22, bold=True), fill=nc, anchor="rm")

    return encode_webp(img)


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

    # 中央マホガニー＆真鍮ターレット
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
) -> None:
    bx = cx + math.cos(ang_rad) * radius
    by = cy + math.sin(ang_rad) * radius
    if highlight:
        ring = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse((bx - 16, by - 16, bx + 16, by + 16), outline=(255, 224, 96, 245), width=4)
        img.alpha_composite(ring.filter(ImageFilter.GaussianBlur(radius=3)))
        draw.ellipse((bx - 14, by - 14, bx + 14, by + 14), outline=(255, 242, 168, 255), width=2)
    if ball_3d is not None:
        img.alpha_composite(ball_3d, (int(bx) - 10, int(by) - 10))
    else:
        draw.ellipse((bx - 9, by - 9, bx + 9, by + 9), fill=(255, 253, 248, 255), outline=(140, 128, 108, 220), width=2)


def _roulette_base_canvas(
    bet_label: str,
    bet: int,
    *,
    result: int | None,
    won: bool | None,
    net: int | None,
    skin: object,
) -> tuple[Image.Image, int, int, float, float]:
    p = palette_for_skin(skin_id_of(skin), default=TEIAI_NOIR)
    img = luxury_backdrop(_W, _H, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.04, corner_size=50)
    draw = ImageDraw.Draw(img, "RGBA")

    wheel_sz = 424
    wheel_3d = load_stage("3d/roulette_wheel_3d.png", (wheel_sz, wheel_sz))
    wx, wy = 60, 58
    cx, cy = wx + wheel_sz // 2, wy + wheel_sz // 2
    sh = Image.new("RGBA", (wheel_sz + 24, wheel_sz + 24), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse((18, 24, sh.width - 18, sh.height - 12), fill=(0, 0, 0, 175))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(radius=9)), (wx - 12, wy - 12))

    step = 360.0 / 37.0
    if wheel_3d is not None:
        img.alpha_composite(wheel_3d, (wx, wy))
        scale = wheel_sz / 512.0
        num_r = 186.0 * scale
        f_num = sans(12, bold=True)
        for idx_n, num in enumerate(_WHEEL_ORDER):
            mid_ang = math.radians(-90.0 + idx_n * step)
            tx = cx + math.cos(mid_ang) * num_r
            ty = cy + math.sin(mid_ang) * num_r
            draw.text((tx + 1, ty + 1), str(num), font=f_num, fill=(0, 0, 0, 210), anchor="mm")
            draw.text((tx, ty), str(num), font=f_num, fill=(255, 252, 244, 255), anchor="mm")
        ball_pocket_r = 156.0 * scale
        ball_orbit_r = 216.0 * scale
    else:
        img.alpha_composite(_roulette_wheel_base(396), (74, 72))
        cx, cy = 74 + 198, 72 + 198
        ball_pocket_r = 126.0
        ball_orbit_r = 156.0

    # 右パネル: 賭け内容・出目メダリオン・収支
    draw_panel(draw, (518, 66, _W - 46, _H - 66), fill=p.panel_fill, outline=(*p.gold, 180), radius=14)
    draw_gold_text(
        img, (716, 98), "ROULETTE", mincho(28), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark, anchor="ma"
    )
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
    return img, cx, cy, ball_pocket_r, ball_orbit_r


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
    """ヨーロピアンルーレット盤（800px WebP）。回転中は animated=True で 12 コマ循環アニメーションを返す。"""
    base, cx, cy, ball_pocket_r, ball_orbit_r = _roulette_base_canvas(
        bet_label, bet, result=result, won=won, net=net, skin=skin
    )
    ball_3d = load_stage("3d/roulette_ball_3d.png", (20, 20))
    if result is None and animated:
        frames: list[Image.Image] = []
        for k in range(12):
            frame = base.copy()
            fdraw = ImageDraw.Draw(frame, "RGBA")
            ang = math.radians(-90.0 + k * 30.0)
            _draw_roulette_ball(frame, fdraw, ball_3d, cx, cy, ball_orbit_r, ang)
            frames.append(frame)
        return encode_animated_webp(frames, duration_ms=85, loop=0, quality=80, method=2)

    draw = ImageDraw.Draw(base, "RGBA")
    step = 360.0 / 37.0
    target_num = result if result is not None else 0
    idx = _WHEEL_ORDER.index(target_num) if target_num in _WHEEL_ORDER else 0
    ang = math.radians(-90.0 + idx * step if result is not None else -38.0)
    ball_r = ball_pocket_r if result is not None else ball_orbit_r
    _draw_roulette_ball(base, draw, ball_3d, cx, cy, ball_r, ang, highlight=result is not None)
    return encode_webp(base)
