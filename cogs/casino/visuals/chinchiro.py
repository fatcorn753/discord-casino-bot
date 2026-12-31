"""チンチロ（ソロ 960×520・卓 960×560）の黒漆丼＆3Dサイコロ描画（Activity 準拠・Animated WebP 対応）。"""

import math
from collections.abc import Sequence

from PIL import Image, ImageDraw, ImageFilter

from cogs.shared.visual import (
    TEIAI_NOIR,
    dice_material_for_skin,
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
    render_die,
    sans,
    skin_id_of,
    truncate_text,
)
from domain.games import chinchiro as rules

_SW, _SH = 960, 520
_TW, _TH = 960, 560

_BOWL_OFFSETS: tuple[tuple[int, int, float], ...] = (
    (-58, -14, -14.0),
    (22, -26, 11.0),
    (-12, 34, -4.0),
)

_ROLE_BANNERS: dict[str, tuple[str, tuple[int, int, int, int], tuple[int, int, int, int]]] = {
    rules.PINZORO: ("ピンゾロ！！ 5倍", (128, 82, 12, 244), (253, 224, 71, 255)),
    rules.ARASHI: ("アラシ！！ 3倍", (18, 72, 48, 240), (251, 191, 36, 255)),
    rules.SHIGORO: ("シゴロ！！ 2倍", (18, 72, 48, 240), (251, 191, 36, 255)),
    rules.HIFUMI: ("ヒフミ… 倍払い！！", (98, 16, 28, 244), (251, 113, 133, 255)),
}

_ROLE_PILL_STYLE: dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]] = {
    rules.PINZORO: ((122, 82, 14, 232), (254, 240, 138, 255), (253, 224, 71, 230)),
    rules.ARASHI: ((16, 78, 52, 224), (167, 243, 208, 255), (52, 211, 153, 215)),
    rules.SHIGORO: ((16, 78, 52, 224), (167, 243, 208, 255), (52, 211, 153, 215)),
    rules.HIFUMI: ((112, 22, 36, 232), (254, 205, 211, 255), (251, 113, 133, 225)),
    rules.MENASHI: ((38, 36, 40, 210), (179, 170, 152, 235), (120, 114, 108, 160)),
}


def _draw_bowl_aura(img: Image.Image, center: tuple[int, int], radius: int, *, pulse: float = 0.0) -> None:
    cx, cy = center
    r = int(radius * (1.28 + pulse * 0.06))
    aura = Image.new("RGBA", img.size, (0, 0, 0, 0))
    adraw = ImageDraw.Draw(aura)
    adraw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(160, 42, 32, int(44 + pulse * 18)))
    ri = int(r * 0.72)
    adraw.ellipse((cx - ri, cy - ri, cx + ri, cy + ri), fill=(216, 174, 83, int(62 + pulse * 22)))
    img.alpha_composite(aura.filter(ImageFilter.GaussianBlur(radius=18)))


def _draw_bowl_shell(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    center: tuple[int, int],
    radius: int,
    gold_rgb: tuple[int, int, int],
) -> None:
    cx, cy = center
    bowl_sz = int(radius * 2.24)
    sh = Image.new("RGBA", (bowl_sz + 24, bowl_sz + 24), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse((20, 26, sh.width - 20, sh.height - 14), fill=(0, 0, 0, 175))
    sh = sh.filter(ImageFilter.GaussianBlur(radius=9))
    img.alpha_composite(sh, (cx - sh.width // 2, cy - sh.height // 2))

    bowl_3d = load_stage("3d/chinchiro_bowl_3d.png", (bowl_sz, bowl_sz))
    if bowl_3d is not None:
        img.alpha_composite(bowl_3d, (cx - bowl_sz // 2, cy - bowl_sz // 2))
        return
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius), fill=(26, 16, 14, 255), outline=(*gold_rgb, 235), width=5
    )
    inner_r = int(radius * 0.87)
    draw.ellipse(
        (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
        fill=(78, 18, 22, 255),
        outline=(*gold_rgb, 150),
        width=2,
    )
    deep_r = int(radius * 0.72)
    draw.ellipse(
        (cx - deep_r, cy - deep_r, cx + deep_r, cy + deep_r), fill=(46, 10, 14, 255), outline=(0, 0, 0, 110), width=2
    )


def _draw_static_dice_in_bowl(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    center: tuple[int, int],
    radius: int,
    dice: Sequence[int] | None,
    *,
    material: str,
    gold_rgb: tuple[int, int, int],
) -> None:
    cx, cy = center
    if not dice:
        draw.text((cx, cy), "?", font=mincho(64), fill=(*gold_rgb, 120), anchor="mm")
        return
    die_size = max(50, int(radius * 0.50))
    scale = radius / 145.0
    for idx, face in enumerate(dice[:3]):
        ox, oy, ang = _BOWL_OFFSETS[idx]
        die = render_die(int(face), material=material, size=die_size)
        rot = die.rotate(ang, resample=Image.Resampling.BICUBIC, expand=True)
        px = int(cx + ox * scale - rot.width // 2)
        py = int(cy + oy * scale - rot.height // 2)
        dsh = Image.new("RGBA", (die_size + 16, die_size + 16), (0, 0, 0, 0))
        ImageDraw.Draw(dsh).ellipse((12, 16, dsh.width - 12, dsh.height - 8), fill=(0, 0, 0, 150))
        dsh = dsh.filter(ImageFilter.GaussianBlur(radius=5))
        img.alpha_composite(dsh, (px + (rot.width - dsh.width) // 2 + 4, py + (rot.height - dsh.height) // 2 + 6))
        img.alpha_composite(rot, (px, py))


def _draw_rolling_dice_frame(
    img: Image.Image,
    center: tuple[int, int],
    radius: int,
    material: str,
    k: int,
    n_frames: int,
) -> None:
    cx, cy = center
    die_size = max(46, int(radius * 0.44))
    orbit_r = radius * 0.42
    t = k / n_frames
    for idx in range(3):
        ang = t * math.tau + idx * (math.tau / 3.0)
        bounce = abs(math.sin((t * 2.0 + idx * 0.33) * math.pi))
        dx = cx + math.cos(ang) * orbit_r
        dy = cy + math.sin(ang) * orbit_r * 0.72 - bounce * 20.0
        face = ((k + idx * 2) % 6) + 1
        rot_deg = (k * 30.0 + idx * 42.0) % 360.0
        die = render_die(face, material=material, size=die_size)
        rot = die.rotate(rot_deg, resample=Image.Resampling.BILINEAR, expand=True)
        sh_scale = max(0.55, 1.0 - bounce * 0.35)
        sw, sh = int((die_size + 10) * sh_scale), int((die_size + 10) * 0.7 * sh_scale)
        dsh = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        ImageDraw.Draw(dsh).ellipse((2, 2, sw - 2, sh - 2), fill=(0, 0, 0, int(150 * sh_scale)))
        dsh = dsh.filter(ImageFilter.GaussianBlur(radius=4))
        img.alpha_composite(dsh, (int(dx) - sw // 2 + 3, int(cy + math.sin(ang) * orbit_r * 0.72) - sh // 2 + 12))
        img.alpha_composite(rot, (int(dx) - rot.width // 2, int(dy) - rot.height // 2))


def _draw_role_stamp(img: Image.Image, center: tuple[int, int], hand_kind: str) -> None:
    meta = _ROLE_BANNERS.get(hand_kind)
    if meta is None:
        return
    label, bg, border = meta
    f = mincho(21)
    probe = ImageDraw.Draw(img, "RGBA")
    tw = int(probe.textlength(label, font=f))
    bw, bh = tw + 34, 42
    stamp = Image.new("RGBA", (bw + 16, bh + 16), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(stamp)
    sdraw.rounded_rectangle((10, 12, 10 + bw, 12 + bh), radius=9, fill=(0, 0, 0, 150))
    sdraw.rounded_rectangle((8, 8, 8 + bw, 8 + bh), radius=9, fill=bg, outline=border, width=3)
    sdraw.text((8 + bw // 2, 8 + bh // 2), label, font=f, fill=(255, 250, 224, 255), anchor="mm")
    rot = stamp.rotate(5.0, resample=Image.Resampling.BICUBIC, expand=True)
    img.alpha_composite(rot, (center[0] - rot.width // 2, center[1] - rot.height // 2))


def _draw_rolls_panel(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    title: str,
    rolls: Sequence[tuple[tuple[int, int, int], rules.Hand]],
    material: str,
    gold_rgb: tuple[int, int, int],
    panel_fill: tuple[int, int, int, int],
    highlight: bool = False,
) -> None:
    x0, y0, x1, y1 = box
    outline = (*gold_rgb, 250) if highlight else (*gold_rgb, 130)
    draw_panel(draw, box, fill=panel_fill, outline=outline, radius=12, width=2 if highlight else 1)
    draw.text((x0 + 18, y0 + 14), title, font=mincho(22), fill=(252, 236, 182, 255))
    if not rolls:
        draw.text((x0 + 18, y0 + 62), "まだ振っていません", font=sans(14), fill=(176, 168, 156, 205))
        return

    y = y0 + 52
    for idx, (dice, hand) in enumerate(rolls[:3], 1):
        draw.text((x0 + 18, y + 18), f"{idx}.", font=sans(14, bold=True), fill=(196, 188, 174, 230), anchor="lm")
        dx = x0 + 42
        for d in dice[:3]:
            img.alpha_composite(render_die(int(d), material=material, size=34), (dx, y))
            dx += 38
        bg, fg, ol = _ROLE_PILL_STYLE.get(hand.kind, ((36, 34, 38, 205), (246, 240, 230, 255), (*gold_rgb, 120)))
        txt = truncate_text(draw, hand.name, sans(13, bold=True), max(54, x1 - dx - 28))
        draw_pill(draw, dx + 6, y + 4, txt, sans(13, bold=True), bg=bg, fg=fg, outline=ol, pad_x=8, pad_y=3)
        y += 44


def render_chinchiro_solo(
    dealer_rolls: Sequence[tuple[tuple[int, int, int], rules.Hand]],
    player_rolls: Sequence[tuple[tuple[int, int, int], rules.Hand]],
    bet: int,
    *,
    active_dice: Sequence[int] | None = None,
    outcome: str | None = None,
    net: int | None = None,
    headline: str = "",
    skin: object = None,
    rolling: bool = False,
    animated: bool = False,
) -> bytes:
    """ソロチンチロの丼・出目・勝敗バナー（800px WebP）。

    rolling=True かつ animated=True のとき、3D サイコロ 3 個が丼内を転がる 12 コマを返す。
    """
    sid = skin_id_of(skin)
    p = palette_for_skin(sid, default=TEIAI_NOIR)
    material = dice_material_for_skin(sid)
    img = luxury_backdrop(_SW, _SH, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.05, corner_size=52)
    draw = ImageDraw.Draw(img, "RGBA")

    draw_gold_text(
        img,
        (_SW // 2, 24),
        "地下チンチロ",
        mincho(28),
        top_rgb=p.gold_light,
        mid_rgb=p.gold,
        bot_rgb=p.gold_dark,
        anchor="ma",
    )
    draw_skin_mark(img, skin, "地下チンチロ", mincho(28), (_SW // 2, 44))
    draw.text((_SW // 2, 58), f"BET  {bet:,} ペリカ", font=sans(14, bold=True), fill=(*p.muted, 255), anchor="ma")

    center = (_SW // 2, 246)
    _draw_rolls_panel(
        img,
        draw,
        (42, 114, 314, 378),
        title="親（ディーラー）",
        rolls=dealer_rolls,
        material=material,
        gold_rgb=p.gold,
        panel_fill=p.panel_fill,
        highlight=(outcome == "lose"),
    )
    _draw_rolls_panel(
        img,
        draw,
        (_SW - 314, 114, _SW - 42, 378),
        title="あなた（子）",
        rolls=player_rolls,
        material=material,
        gold_rgb=p.gold,
        panel_fill=p.panel_fill,
        highlight=(outcome == "win"),
    )

    if outcome:
        bar_col = (
            (18, 78, 52, 232) if outcome == "win" else ((112, 22, 36, 235) if outcome == "lose" else (48, 52, 64, 225))
        )
        border_c = p.success if outcome == "win" else (p.danger if outcome == "lose" else p.gold)
        draw_panel(draw, (110, 412, _SW - 110, 480), fill=bar_col, outline=(*border_c, 230), radius=12, width=2)
        tag = "勝利" if outcome == "win" else ("敗北" if outcome == "lose" else "引き分け")
        main_txt = f"{tag}   {net:+,} ペリカ" if net is not None else (headline or tag)
        draw_gold_text(
            img,
            (_SW // 2, 446),
            main_txt,
            mincho(28),
            top_rgb=(255, 250, 232),
            mid_rgb=border_c,
            bot_rgb=(max(0, border_c[0] - 50), max(0, border_c[1] - 50), max(0, border_c[2] - 40)),
            anchor="mm",
        )
    else:
        pill_txt = "賽が転がる…" if rolling else "賽を振る番…"
        draw_pill(
            draw,
            _SW // 2 - 88,
            426,
            pill_txt,
            sans(16, bold=True),
            bg=p.panel_fill,
            fg=p.gold_light,
            outline=(*p.gold, 190),
            pad_x=38,
            pad_y=7,
        )

    shown_dice = active_dice
    latest_hand: rules.Hand | None = None
    if player_rolls:
        latest_hand = player_rolls[-1][1]
        if shown_dice is None:
            shown_dice = player_rolls[-1][0]
    elif dealer_rolls:
        latest_hand = dealer_rolls[-1][1]
        if shown_dice is None:
            shown_dice = dealer_rolls[-1][0]

    if animated and (rolling or shown_dice is None):
        frames: list[Image.Image] = []
        for k in range(12):
            frame = img.copy()
            pulse = 0.5 + 0.5 * math.sin(k * math.tau / 12.0)
            _draw_bowl_aura(frame, center, 142, pulse=pulse)
            _draw_bowl_shell(frame, ImageDraw.Draw(frame, "RGBA"), center, 142, p.gold)
            _draw_rolling_dice_frame(frame, center, 142, material, k, 12)
            frames.append(frame)
        return encode_animated_webp(frames, duration_ms=85, loop=0, quality=78, method=2)

    _draw_bowl_aura(img, center, 142)
    draw = ImageDraw.Draw(img, "RGBA")
    _draw_bowl_shell(img, draw, center, 142, p.gold)
    _draw_static_dice_in_bowl(img, draw, center, 142, shown_dice, material=material, gold_rgb=p.gold)
    if latest_hand is not None and not rolling:
        _draw_role_stamp(img, (_SW // 2, 344), latest_hand.kind)
    return encode_webp(img)


def render_chinchiro_table(
    bet: int,
    seats: Sequence[dict[str, object]],
    *,
    last_dice: Sequence[int] | None = None,
    headline: str = "",
    jackpot_line: str = "",
    skin: object = None,
    rolling: bool = False,
    animated: bool = False,
) -> bytes:
    """多人数チンチロ卓の丼・参加者出目一覧（800px WebP）。"""
    sid = skin_id_of(skin)
    p = palette_for_skin(sid, default=TEIAI_NOIR)
    material = dice_material_for_skin(sid)
    img = luxury_backdrop(_TW, _TH, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.05, corner_size=52)
    draw = ImageDraw.Draw(img, "RGBA")

    draw_gold_text(
        img, (44, 24), "地下チンチロの卓", mincho(26), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark
    )
    half = int(mincho(26).getlength("地下チンチロの卓") / 2)
    draw_skin_mark(img, skin, "地下チンチロの卓", mincho(26), (44 + half, 42), right_only=True)
    draw.text((44, 58), f"BET {bet:,} P  •  {len(seats)}人", font=sans(14, bold=True), fill=(*p.muted, 255))
    if headline:
        draw.text(
            (_TW - 44, 34),
            truncate_text(draw, headline, mincho(20), 460),
            font=mincho(20),
            fill=p.gold_light,
            anchor="ra",
        )

    count = max(1, len(seats))
    row_h = min(68, max(44, 356 // count))
    y = 102
    for seat in seats[:7]:
        name = str(seat.get("name", ""))
        dice_val = seat.get("dice")
        hand_name = str(seat.get("hand_name", "順番待ち"))
        is_best = bool(seat.get("best", False))
        net_val = seat.get("net")
        outline = (255, 224, 114, 245) if is_best else (*p.gold, 115)
        fill = (52, 36, 14, 232) if is_best else p.panel_fill
        draw_panel(
            draw, (360, y, _TW - 42, y + row_h), fill=fill, outline=outline, radius=10, width=2 if is_best else 1
        )

        tx = 378
        if is_best:
            img.alpha_composite(load_sprite("crown_gold.png", (24, 24)), (tx, y + (row_h - 24) // 2))
            tx += 30
        draw.text(
            (tx, y + row_h // 2),
            truncate_text(draw, name, sans(15, bold=True), 165),
            font=sans(15, bold=True),
            fill=(248, 242, 232, 255),
            anchor="lm",
        )
        if isinstance(dice_val, Sequence) and len(dice_val) == 3:
            ds = min(32, row_h - 16)
            dx = 588
            for d in dice_val:
                img.alpha_composite(render_die(int(d), material=material, size=ds), (dx, y + (row_h - ds) // 2))
                dx += ds + 4
        draw.text(
            (712, y + row_h // 2),
            truncate_text(draw, hand_name, mincho(16), 110),
            font=mincho(16),
            fill=p.gold_light,
            anchor="lm",
        )
        if isinstance(net_val, int):
            nc = p.success if net_val > 0 else (p.danger if net_val < 0 else p.muted)
            draw.text((_TW - 58, y + row_h // 2), f"{net_val:+,}", font=sans(16, bold=True), fill=nc, anchor="rm")
        y += row_h + 8

    if jackpot_line:
        draw_panel(
            draw, (44, 466, _TW - 44, 518), fill=(86, 56, 12, 235), outline=(255, 224, 114, 240), radius=10, width=2
        )
        draw.text(
            (_TW // 2, 492),
            truncate_text(draw, jackpot_line, mincho(20), 820),
            font=mincho(20),
            fill=(255, 242, 180),
            anchor="mm",
        )

    center = (196, 266)
    if animated and (rolling or last_dice is None):
        frames: list[Image.Image] = []
        for k in range(12):
            frame = img.copy()
            pulse = 0.5 + 0.5 * math.sin(k * math.tau / 12.0)
            _draw_bowl_aura(frame, center, 124, pulse=pulse)
            _draw_bowl_shell(frame, ImageDraw.Draw(frame, "RGBA"), center, 124, p.gold)
            _draw_rolling_dice_frame(frame, center, 124, material, k, 12)
            frames.append(frame)
        return encode_animated_webp(frames, duration_ms=85, loop=0, quality=78, method=2)

    _draw_bowl_aura(img, center, 124)
    draw = ImageDraw.Draw(img, "RGBA")
    _draw_bowl_shell(img, draw, center, 124, p.gold)
    _draw_static_dice_in_bowl(img, draw, center, 124, last_dice, material=material, gold_rgb=p.gold)
    return encode_webp(img)
