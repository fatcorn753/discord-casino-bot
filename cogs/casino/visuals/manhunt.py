"""黒服狙撃（960×540）の地下監視室・環状4部屋戦術盤面描画。

公開盤面では潜伏者本人のユニットを絶対にハイライトしない（hider_unit を渡さないこと）。
"""

import math

from PIL import Image, ImageDraw, ImageFilter

from cogs.shared.visual import (
    MANHUNT_TACTICAL,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    encode_animated_webp,
    encode_webp,
    load_sprite,
    luxury_backdrop,
    mincho,
    paste_alpha,
    sans,
    truncate_text,
)
from domain.games import manhunt as rules

_W, _H = 960, 540

_ROOM_BOXES: dict[str, tuple[int, int, int, int]] = {
    "room_1": (54, 114, 424, 294),
    "room_2": (536, 114, 906, 294),
    "room_3": (536, 336, 906, 512),
    "room_4": (54, 336, 424, 512),
}


def _draw_room_card(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    room_id: str,
    reward: int,
    capacity: int,
    capacity_mod: int,
    units: tuple[str, ...],
    burst: bool,
    hider_unit: str | None,
    reward_per_unit: float | None,
) -> None:
    p = MANHUNT_TACTICAL
    x0, y0, x1, y1 = box
    hider_here = hider_unit is not None and hider_unit in units
    if burst:
        outline, fill, bw = (242, 62, 78, 255), (54, 14, 22, 238), 3
    elif hider_here:
        outline, fill, bw = (52, 211, 153, 255), (14, 28, 24, 236), 3
    else:
        outline, fill, bw = (*p.gold, 175), (16, 18, 24, 232), 2
    draw_panel(draw, box, fill=fill, outline=outline, radius=14, width=bw)

    sr = rules.short_room(room_id)
    draw.text((x0 + 20, y0 + 16), sr, font=mincho(28), fill=p.gold_light)
    mod_txt = f" ({capacity_mod:+d})" if capacity_mod else ""
    draw.text(
        (x0 + 78, y0 + 26),
        f"報 {reward}  ・  定員 {len(units)}/{capacity}{mod_txt}",
        font=sans(14, bold=True),
        fill=(214, 212, 206, 245),
    )

    if burst:
        draw_pill(
            draw,
            x1 - 110,
            y0 + 16,
            "BURST",
            sans(12, bold=True),
            bg=(162, 22, 38, 240),
            fg=(255, 228, 232),
            pad_x=14,
            pad_y=4,
        )
    elif reward_per_unit is not None and units:
        val_txt = f"+{reward_per_unit:.2f}pt"
        vw = int(draw.textlength(val_txt, font=sans(12, bold=True)))
        draw_pill(
            draw,
            x1 - vw - 30,
            y0 + 16,
            val_txt,
            sans(12, bold=True),
            bg=(20, 62, 48, 228),
            fg=(146, 238, 192),
            pad_x=10,
            pad_y=4,
        )

    # 定員バー
    bar_x0, bar_x1, bar_y = x0 + 20, x1 - 20, y0 + 60
    draw.rounded_rectangle((bar_x0, bar_y, bar_x1, bar_y + 10), radius=5, fill=(38, 40, 48, 240))
    fill_ratio = min(1.0, len(units) / max(1, capacity))
    if fill_ratio > 0:
        bc = (232, 62, 78, 245) if burst else ((236, 186, 82, 245) if len(units) == capacity else (58, 178, 146, 245))
        draw.rounded_rectangle(
            (bar_x0, bar_y, bar_x0 + max(10, int((bar_x1 - bar_x0) * fill_ratio)), bar_y + 10), radius=5, fill=bc
        )

    # ユニットバッジ（α〜θ）
    if not units:
        draw.text(((x0 + x1) // 2, y0 + 124), "無人", font=sans(15, bold=True), fill=(122, 126, 134, 210), anchor="mm")
        return
    ux, uy = x0 + 22, y0 + 88
    for idx, uid in enumerate(units):
        is_me = hider_unit is not None and uid == hider_unit
        bg = (16, 78, 56, 242) if is_me else (30, 34, 44, 235)
        ol = (52, 211, 153, 255) if is_me else (*p.gold, 130)
        bx0 = ux + (idx % 5) * 66
        by0 = uy + (idx // 5) * 42
        draw.rounded_rectangle((bx0, by0, bx0 + 54, by0 + 34), radius=8, fill=bg, outline=ol, width=2 if is_me else 1)
        draw.text(
            (bx0 + 27, by0 + 17),
            uid,
            font=sans(18, bold=True),
            fill=(167, 243, 208) if is_me else (240, 238, 232),
            anchor="mm",
        )


def _draw_tactical_grid(img: Image.Image) -> None:
    grid = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grid)
    col = (224, 122, 95, 16)
    for x in range(0, _W, 28):
        gdraw.line([(x, 0), (x, _H)], fill=col, width=1)
    for y in range(0, _H, 28):
        gdraw.line([(0, y), (_W, y)], fill=col, width=1)
    img.alpha_composite(grid)


def _draw_radar_hub(img: Image.Image, *, angle_deg: float | None = None, pulse: float = 0.0) -> None:
    cx, cy, r = 480, 315, 34
    if angle_deg is not None:
        glow = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
        gr = int(r + 5 + pulse * 5)
        ImageDraw.Draw(glow).ellipse((cx - gr, cy - gr, cx + gr, cy + gr), fill=(224, 122, 95, int(90 + pulse * 95)))
        img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=5)))
    draw = ImageDraw.Draw(img, "RGBA")
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(16, 18, 26, 255), outline=(249, 230, 172, 220), width=2)
    if angle_deg is not None:
        draw.pieslice(
            (cx - r + 4, cy - r + 4, cx + r - 4, cy + r - 4),
            start=angle_deg - 42,
            end=angle_deg,
            fill=(52, 211, 153, 86),
        )
        rad = math.radians(angle_deg)
        draw.line(
            [(cx, cy), (cx + math.cos(rad) * (r - 4), cy + math.sin(rad) * (r - 4))], fill=(110, 231, 183, 235), width=2
        )
    draw.text((cx, cy), "RING", font=sans(12, bold=True), fill=(249, 230, 172), anchor="mm")


def render_manhunt_board(
    game: rules.ManhuntGame,
    *,
    bet: int,
    hider_unit: str | None = None,
    headline: str = "",
    animated: bool = False,
) -> bytes:
    """黒服狙撃の環状4部屋戦術盤面（800px WebP）。"""
    p = MANHUNT_TACTICAL
    img = luxury_backdrop(_W, _H, p.bg_center, p.bg_edge, grain=6).copy()
    _draw_tactical_grid(img)
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.045, corner_size=48)
    draw = ImageDraw.Draw(img, "RGBA")

    # 上部戦術 HUD
    draw_gold_text(img, (42, 26), "黒服狙撃", mincho(26), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark)
    draw.text(
        (168, 36),
        f"TURN {game.turn}/{rules.MAX_TURNS}  •  RATE {game.bet_rate}x  •  BET {bet:,}",
        font=sans(13, bold=True),
        fill=(*p.muted, 255),
    )

    # 残弾スプライト（右寄り）
    for i in range(rules.BULLETS):
        bx = 636 + i * 28
        sp = load_sprite("bullet_brass.png", (20, 30))
        if i >= game.bullets:
            paste_alpha(img, sp, (bx, 28), opacity=0.25)
        else:
            img.alpha_composite(sp, (bx, 28))
    draw.text((628, 43), "残弾", font=sans(13, bold=True), fill=p.gold_light, anchor="rm")

    # 潜伏者のバーストノルマ
    q_txt = f"ノルマ {game.hider_bursts}/{rules.HIDER_BURST_QUOTA}"
    q_bg = (146, 26, 40, 232) if game.hider_bursts >= rules.HIDER_BURST_QUOTA else (28, 32, 44, 226)
    draw_pill(
        draw, 720, 29, q_txt, sans(13, bold=True), bg=q_bg, fg=p.gold_light, outline=(*p.gold, 180), pad_x=14, pad_y=4
    )

    if headline:
        draw.text(
            (_W // 2, 76),
            truncate_text(draw, headline, sans(14, bold=True), 820),
            font=sans(14, bold=True),
            fill=p.gold_light,
            anchor="ma",
        )

    # 環状リングの接続線（R1↔R2↔R3↔R4↔R1）＋控えめな金発光レーダーハブ
    ring_glow = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    rg = ImageDraw.Draw(ring_glow)
    rg.line([(424, 204), (536, 204)], fill=(*p.gold, 150), width=6)
    rg.line([(424, 424), (536, 424)], fill=(*p.gold, 150), width=6)
    rg.line([(239, 294), (239, 336)], fill=(*p.gold, 150), width=6)
    rg.line([(721, 294), (721, 336)], fill=(*p.gold, 150), width=6)
    rg.ellipse((444, 280, 516, 350), outline=(*p.gold, 170), width=5)
    img.alpha_composite(ring_glow.filter(ImageFilter.GaussianBlur(radius=5)))
    link_col = (*p.gold, 215)
    draw.line([(424, 204), (536, 204)], fill=link_col, width=3)
    draw.line([(424, 424), (536, 424)], fill=link_col, width=3)
    draw.line([(239, 294), (239, 336)], fill=link_col, width=3)
    draw.line([(721, 294), (721, 336)], fill=link_col, width=3)

    latest = game.latest_turn()
    summary_by_id = {s.room_id: s for s in latest.summaries} if latest and latest.turn == game.turn else {}
    for rid in rules.ROOM_IDS:
        room = game.rooms[rid]
        summary = summary_by_id.get(rid)
        if summary is not None:
            units = summary.units
            burst = summary.burst
            rpu = None if burst else summary.reward_per_unit
        else:
            units = tuple(uid for uid in game.alive_units() if game.positions[uid] == rid)
            burst = False
            rpu = None
        _draw_room_card(
            draw,
            _ROOM_BOXES[rid],
            room_id=rid,
            reward=room.reward,
            capacity=room.capacity,
            capacity_mod=room.capacity_mod,
            units=units,
            burst=burst,
            hider_unit=hider_unit,
            reward_per_unit=rpu,
        )

    if animated:
        frames: list[Image.Image] = []
        for k in range(8):
            frame = img.copy()
            pulse = 0.5 + 0.5 * math.sin(k * math.tau / 8.0)
            _draw_radar_hub(frame, angle_deg=(k * 45.0) - 90.0, pulse=pulse)
            frames.append(frame)
        return encode_animated_webp(frames, duration_ms=110, loop=0, quality=78, method=2)

    _draw_radar_hub(img)
    return encode_webp(img)
