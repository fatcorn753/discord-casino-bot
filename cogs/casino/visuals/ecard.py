"""Eカード（960×540）の帝愛尋問室ラグジュアリー対峙ビジュアル（Activity 準拠・Animated WebP 対応）。"""

import math
from collections.abc import Sequence

from PIL import Image, ImageDraw, ImageFilter

from cogs.shared.visual import (
    TEIAI_NOIR,
    draw_divider,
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
    paste_card_with_shadow,
    render_card_back,
    sans,
    truncate_text,
)
from domain.games import ecard as rules

_W, _H = 960, 540

_CARD_SPRITE: dict[str, str] = {
    rules.EMPEROR: "ecard_emperor.png",
    rules.CITIZEN: "ecard_citizen.png",
    rules.SLAVE: "ecard_slave.png",
}


def _side_plate(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    x0: int,
    *,
    role_title: str,
    player_name: str,
    has_trump: bool,
    citizens_left: int,
    status_text: str,
    is_emperor: bool,
    show_watch: bool,
    watch_used: bool,
) -> None:
    p = TEIAI_NOIR
    accent = p.gold if is_emperor else p.danger
    draw_panel(draw, (x0, 96, x0 + 216, 404), fill=p.panel_fill, outline=(*accent, 180), radius=12)
    draw.text(
        (x0 + 108, 114), role_title, font=mincho(20), fill=p.gold_light if is_emperor else (252, 174, 184), anchor="ma"
    )
    draw.text(
        (x0 + 108, 146),
        truncate_text(draw, player_name, sans(15, bold=True), 192),
        font=sans(15, bold=True),
        fill=(246, 242, 232, 255),
        anchor="ma",
    )
    draw_divider(draw, x0 + 18, x0 + 198, 174, (*accent, 120), diamond=False)

    trump_sprite = _CARD_SPRITE[rules.EMPEROR if is_emperor else rules.SLAVE]
    if has_trump:
        img.alpha_composite(load_sprite(trump_sprite, (46, 66)), (x0 + 36, 190))
    else:
        draw.rounded_rectangle((x0 + 36, 190, x0 + 82, 256), radius=6, outline=(120, 112, 108, 120), width=1)
    draw.text((x0 + 100, 212), f"切札 ×{1 if has_trump else 0}", font=sans(14, bold=True), fill=(242, 234, 218, 240))
    draw.text((x0 + 100, 238), f"市民 ×{citizens_left}", font=sans(14, bold=True), fill=(214, 206, 194, 235))

    if show_watch:
        wy = 282
        watch = load_sprite("watch_tonegawa.png", (38, 38))
        img.alpha_composite(watch, (x0 + 24, wy))
        w_txt = "時計: 使用済" if watch_used else "時計: 残り1回"
        w_col = (160, 152, 144, 210) if watch_used else p.gold_light
        draw.text((x0 + 70, wy + 19), w_txt, font=sans(13, bold=True), fill=w_col, anchor="lm")

    st_w = int(draw.textlength(status_text, font=sans(13, bold=True)))
    draw_pill(
        draw,
        x0 + 108 - (st_w + 22) // 2,
        352,
        status_text,
        sans(13, bold=True),
        bg=(*accent, 42),
        fg=(250, 244, 234, 255),
        outline=(*accent, 190),
        pad_x=11,
        pad_y=4,
    )


def _draw_vs_medallion(img: Image.Image, *, pulse: float = 0.0, sweep_deg: float | None = None) -> None:
    """Activity .ecard-vs-badge 準拠の深紅ラジアル円形 VS メダリオンを描画する。"""
    cx, cy = _W // 2, 248
    r = 30
    glow = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    gr = int(r + 10 + pulse * 6)
    ImageDraw.Draw(glow).ellipse((cx - gr, cy - gr, cx + gr, cy + gr), fill=(225, 29, 72, int(135 + pulse * 70)))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=9)))
    draw = ImageDraw.Draw(img, "RGBA")
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(107, 17, 36, 255), outline=(249, 230, 172, 255), width=3)
    draw.ellipse((cx - r + 5, cy - r + 5, cx + r - 5, cy + r - 5), fill=(205, 28, 66, 255))
    if sweep_deg is not None:
        draw.arc(
            (cx - r - 6, cy - r - 6, cx + r + 6, cy + r + 6),
            start=sweep_deg,
            end=sweep_deg + 88.0,
            fill=(253, 224, 71, 240),
            width=3,
        )
        draw.arc(
            (cx - r - 6, cy - r - 6, cx + r + 6, cy + r + 6),
            start=sweep_deg + 180.0,
            end=sweep_deg + 268.0,
            fill=(251, 113, 133, 220),
            width=3,
        )
    draw.text((cx, cy + 1), "VS", font=mincho(22), fill=(255, 241, 242, 255), anchor="mm")


def _draw_upset_backdrop(img: Image.Image) -> None:
    """Activity .ecard-upset-cutin 準拠の紅金斜め閃光ラインと深紅金オーラをカード背面へ描く。"""
    aura = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
    adraw = ImageDraw.Draw(aura)
    adraw.ellipse((240, 80, _W - 240, 410), fill=(190, 18, 60, 130))
    adraw.line([(230, 322), (_W - 230, 168)], fill=(253, 224, 71, 210), width=5)
    adraw.line([(236, 176), (_W - 236, 336)], fill=(239, 68, 68, 210), width=4)
    img.alpha_composite(aura.filter(ImageFilter.GaussianBlur(radius=6)))
    sdraw = ImageDraw.Draw(img, "RGBA")
    sdraw.line([(230, 322), (_W - 230, 168)], fill=(255, 246, 196, 230), width=2)
    sdraw.line([(236, 176), (_W - 236, 336)], fill=(253, 224, 71, 220), width=2)


def _draw_arena_cards(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    *,
    emp_card: str | None,
    slv_card: str | None,
    emp_locked: bool,
    slv_locked: bool,
    banner: str,
    pulse: float = 0.0,
    sweep_deg: float | None = None,
) -> None:
    p = TEIAI_NOIR
    cw, ch = 158, 226
    left_pos = (292, 134)
    right_pos = (510, 134)

    tense = emp_card is None and slv_card is None and (emp_locked or slv_locked)
    if tense:
        gl = Image.new("RGBA", (_W, _H), (0, 0, 0, 0))
        ImageDraw.Draw(gl).rounded_rectangle(
            (268, 108, _W - 268, 398), radius=16, outline=(244, 63, 94, int(110 + pulse * 105)), width=6
        )
        img.alpha_composite(gl.filter(ImageFilter.GaussianBlur(radius=7)))
        draw.rounded_rectangle(
            (270, 110, _W - 270, 396), radius=15, outline=(244, 63, 94, int(125 + pulse * 95)), width=2
        )

    if emp_card in _CARD_SPRITE:
        paste_card_with_shadow(
            img, load_sprite(_CARD_SPRITE[emp_card], (cw, ch)), left_pos, angle=-3.5, glow=(246, 212, 110, 155)
        )
    elif emp_locked:
        paste_card_with_shadow(
            img, render_card_back(cw, ch), left_pos, angle=-3.5, glow=(246, 212, 110, int(110 + pulse * 95))
        )
    else:
        draw.rounded_rectangle(
            (left_pos[0], left_pos[1], left_pos[0] + cw, left_pos[1] + ch), radius=12, outline=(*p.gold, 80), width=2
        )

    if slv_card in _CARD_SPRITE:
        paste_card_with_shadow(
            img, load_sprite(_CARD_SPRITE[slv_card], (cw, ch)), right_pos, angle=3.5, glow=(232, 68, 86, 155)
        )
    elif slv_locked:
        paste_card_with_shadow(
            img, render_card_back(cw, ch), right_pos, angle=3.5, glow=(232, 68, 86, int(110 + pulse * 95))
        )
    else:
        draw.rounded_rectangle(
            (right_pos[0], right_pos[1], right_pos[0] + cw, right_pos[1] + ch),
            radius=12,
            outline=(*p.danger, 80),
            width=2,
        )

    _draw_vs_medallion(img, pulse=pulse, sweep_deg=sweep_deg)
    if banner:
        draw = ImageDraw.Draw(img, "RGBA")
        draw.rectangle((268, 368, _W - 268, 404), fill=(12, 10, 12, 232), outline=(*p.gold, 210), width=1)
        draw.text(
            (_W // 2, 386),
            truncate_text(draw, banner, mincho(18), 400),
            font=mincho(18),
            fill=p.gold_light,
            anchor="mm",
        )


def render_ecard_table(
    *,
    header: str,
    turn: int,
    emperor_name: str,
    slave_name: str,
    emp_has_trump: bool,
    emp_citizens: int,
    slv_has_trump: bool,
    slv_citizens: int,
    emp_status: str,
    slv_status: str,
    history: Sequence[tuple[int, str, str, str]],
    emp_card: str | None = None,
    slv_card: str | None = None,
    emp_locked: bool = False,
    slv_locked: bool = False,
    show_watch: bool = True,
    watch_used: bool = False,
    banner: str = "",
    animated: bool = False,
) -> bytes:
    """Eカード対峙アリーナ（800px WebP）。未公開伏せ状態の animated=True は 10 コマ呼吸脈動を返す。"""
    p = TEIAI_NOIR
    stage = load_stage("3d/stage_ecard_3d.jpg", (_W, _H))
    img = stage.copy() if stage is not None else luxury_backdrop(_W, _H, (42, 24, 24), (9, 8, 10), grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.055, corner_size=52)
    draw = ImageDraw.Draw(img, "RGBA")

    draw_gold_text(
        img, (_W // 2, 26), "E-CARD", mincho(26), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark, anchor="ma"
    )
    draw.text(
        (_W // 2, 58),
        truncate_text(draw, f"{header}   •   TURN {turn} / 5", sans(13, bold=True), 620),
        font=sans(13, bold=True),
        fill=(*p.muted, 255),
        anchor="ma",
    )

    _side_plate(
        img,
        draw,
        42,
        role_title="皇帝側",
        player_name=emperor_name,
        has_trump=emp_has_trump,
        citizens_left=emp_citizens,
        status_text=emp_status,
        is_emperor=True,
        show_watch=False,
        watch_used=False,
    )
    _side_plate(
        img,
        draw,
        _W - 258,
        role_title="奴隷側",
        player_name=slave_name,
        has_trump=slv_has_trump,
        citizens_left=slv_citizens,
        status_text=slv_status,
        is_emperor=False,
        show_watch=show_watch,
        watch_used=watch_used,
    )

    draw_panel(draw, (42, 424, _W - 42, 502), fill=p.panel_fill, outline=(*p.gold, 115), radius=10)
    hist_map = {t: (ec, sc, out) for t, ec, sc, out in history}
    short_jp = {rules.EMPEROR: "皇", rules.CITIZEN: "市", rules.SLAVE: "奴"}
    slot_w = (_W - 124) // 5
    for idx in range(1, 6):
        sx = 62 + (idx - 1) * slot_w
        if idx in hist_map:
            ec, sc, out = hist_map[idx]
            txt = f"T{idx}: {short_jp[ec]} vs {short_jp[sc]}"
            sub = "引分" if out == "draw" else ("皇帝勝" if out == rules.SIDE_EMPEROR else "下剋上")
            col = (
                p.gold_light
                if out == rules.SIDE_EMPEROR
                else ((252, 128, 142) if out == rules.SIDE_SLAVE else (204, 200, 194))
            )
        else:
            txt, sub, col = f"T{idx}: —", "", (128, 122, 114)
        draw.text((sx + slot_w // 2, 448), txt, font=sans(14, bold=True), fill=col, anchor="mm")
        if sub:
            draw.text((sx + slot_w // 2, 474), sub, font=sans(12, bold=True), fill=col, anchor="mm")

    tense_anim = animated and emp_card is None and slv_card is None and (emp_locked or slv_locked)
    if tense_anim:
        frames: list[Image.Image] = []
        for k in range(10):
            frame = img.copy()
            pulse = 0.5 + 0.5 * math.sin(k * math.tau / 10.0)
            _draw_arena_cards(
                frame,
                ImageDraw.Draw(frame, "RGBA"),
                emp_card=None,
                slv_card=None,
                emp_locked=emp_locked,
                slv_locked=slv_locked,
                banner=banner,
                pulse=pulse,
                sweep_deg=(k / 10.0) * 360.0 - 90.0,
            )
            frames.append(frame)
        return encode_animated_webp(frames, duration_ms=95, loop=0, quality=78, method=2)

    if emp_card == rules.EMPEROR and slv_card == rules.SLAVE:
        _draw_upset_backdrop(img)
    _draw_arena_cards(
        img,
        ImageDraw.Draw(img, "RGBA"),
        emp_card=emp_card,
        slv_card=slv_card,
        emp_locked=emp_locked,
        slv_locked=slv_locked,
        banner=banner,
    )
    return encode_webp(img)
