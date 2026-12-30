"""地下パチンコ筐体液晶（960×540）のラグジュアリー描画（全スキンカラー対応）。"""

from PIL import ImageDraw

from cogs.shared.visual import (
    TEIAI_NOIR,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    encode_png,
    luxury_backdrop,
    mincho,
    palette_for_skin,
    sans,
    skin_id_of,
    truncate_text,
)

_W, _H = 960, 540


def _draw_reel_box(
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
    draw.text(
        ((x0 + x1) // 2, (y0 + y1) // 2 + 2),
        text,
        font=mincho(68),
        fill=(255, 244, 196) if lit else (232, 224, 210),
        anchor="mm",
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
    skin: object = None,
) -> bytes:
    """地下パチンコ筐体（stage: 'launch' | 'push' | 'result'）を 960×540 PNG で描画する。"""
    p = palette_for_skin(skin_id_of(skin), default=TEIAI_NOIR)
    img = luxury_backdrop(_W, _H, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.05, corner_size=50)
    draw = ImageDraw.Draw(img, "RGBA")

    # 筐体サイド LED ライン
    led_col = p.danger if stage == "push" else (p.gold_light if top_mult >= 10 else p.accent)
    draw.rounded_rectangle((56, 76, 72, _H - 76), radius=8, fill=(*led_col, 215))
    draw.rounded_rectangle((_W - 72, 76, _W - 56, _H - 76), radius=8, fill=(*led_col, 215))

    # 上部ヘッダー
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
    draw.text((_W // 2, 62), bet_txt, font=sans(13, bold=True), fill=(*p.muted, 255), anchor="ma")

    # 保留玉インジケーター（4玉）
    orb_colors = [
        (228, 224, 216, 230),
        (59, 130, 246, 235) if stage != "launch" else (120, 120, 128, 160),
        (239, 68, 68, 240) if (stage == "push" or top_mult >= 10) else (120, 120, 128, 160),
        (250, 204, 21, 250) if (stage == "push" or top_mult >= 30) else (120, 120, 128, 160),
    ]
    for i, oc in enumerate(orb_colors):
        ox = _W // 2 - 78 + i * 52
        draw.ellipse((ox - 12, 88, ox + 12, 112), fill=oc, outline=(*p.gold, 210), width=2)

    # メイン液晶枠
    draw_panel(draw, (112, 124, _W - 112, 412), fill=(12, 10, 14, 238), outline=(*led_col, 220), radius=18, width=3)

    if stage == "push":
        draw_gold_text(
            img,
            (_W // 2, 232),
            "PUSH!!",
            mincho(78),
            top_rgb=(255, 244, 198),
            mid_rgb=(248, 72, 88),
            bot_rgb=(162, 18, 34),
            anchor="mm",
        )
        draw.text((_W // 2, 326), "運命の一撃 — ボタンを押せ", font=mincho(24), fill=p.gold_light, anchor="mm")
    elif stage == "launch":
        for idx, val in enumerate(("?", "?", "?")):
            rx0 = 186 + idx * 204
            _draw_reel_box(draw, (rx0, 174, rx0 + 180, 312), val, gold_rgb=p.gold, accent_rgb=led_col, lit=False)
        draw.text((_W // 2, 362), headline or "玉を打ち出し中…", font=mincho(24), fill=p.gold_light, anchor="mm")
    else:
        lit = top_mult >= 10
        digits = (
            ("7", "7", "7")
            if top_mult >= 30
            else (("7", "7", "7") if top_mult >= 10 else (("3", "3", "3") if top_mult > 0 else ("4", "2", "7")))
        )
        for idx, val in enumerate(digits):
            rx0 = 186 + idx * 204
            _draw_reel_box(draw, (rx0, 152, rx0 + 180, 286), val, gold_rgb=p.gold, accent_rgb=led_col, lit=lit)
        main_txt = headline or (
            "激アツ確変"
            if top_mult >= 30
            else ("大当たり" if top_mult >= 10 else ("小当たり" if top_mult > 0 else "ハズレ"))
        )
        mid_c = (255, 214, 96) if top_mult >= 10 else (p.success if top_mult > 0 else p.muted)
        draw_gold_text(
            img,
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

    # 下部ステータスプレート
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
    else:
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

    return encode_png(img)
