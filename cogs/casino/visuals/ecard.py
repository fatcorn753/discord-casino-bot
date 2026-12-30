"""Eカード（960×540）の帝愛尋問室ラグジュアリー対峙ビジュアル。"""

from collections.abc import Sequence

from PIL import Image, ImageDraw

from cogs.shared.visual import (
    TEIAI_NOIR,
    draw_divider,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    encode_jpeg,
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

    # 残り手札のミニ枚数表現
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

    # ステータスピル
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
) -> bytes:
    """Eカード対峙アリーナ（960×540）を描画する。"""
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

    # 中央対峙カード（2枚）
    cw, ch = 158, 226
    left_pos = (292, 134)
    right_pos = (510, 134)
    if emp_card in _CARD_SPRITE:
        paste_card_with_shadow(
            img, load_sprite(_CARD_SPRITE[emp_card], (cw, ch)), left_pos, angle=-3.5, glow=(246, 212, 110, 155)
        )
    elif emp_locked:
        paste_card_with_shadow(img, render_card_back(cw, ch), left_pos, angle=-3.5, glow=(246, 212, 110, 110))
    else:
        draw.rounded_rectangle(
            (left_pos[0], left_pos[1], left_pos[0] + cw, left_pos[1] + ch), radius=12, outline=(*p.gold, 80), width=2
        )

    if slv_card in _CARD_SPRITE:
        paste_card_with_shadow(
            img, load_sprite(_CARD_SPRITE[slv_card], (cw, ch)), right_pos, angle=3.5, glow=(232, 68, 86, 155)
        )
    elif slv_locked:
        paste_card_with_shadow(img, render_card_back(cw, ch), right_pos, angle=3.5, glow=(232, 68, 86, 110))
    else:
        draw.rounded_rectangle(
            (right_pos[0], right_pos[1], right_pos[0] + cw, right_pos[1] + ch),
            radius=12,
            outline=(*p.danger, 80),
            width=2,
        )

    draw_gold_text(
        img, (_W // 2, 248), "VS", mincho(34), top_rgb=(255, 248, 224), mid_rgb=p.gold, bot_rgb=p.danger, anchor="mm"
    )

    if banner:
        draw.rectangle((268, 368, _W - 268, 404), fill=(12, 10, 12, 232), outline=(*p.gold, 210), width=1)
        draw.text(
            (_W // 2, 386),
            truncate_text(draw, banner, mincho(18), 400),
            font=mincho(18),
            fill=p.gold_light,
            anchor="mm",
        )

    # 下部5ターン戦績バー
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
            txt = f"T{idx}: —"
            sub = ""
            col = (128, 122, 114)
        draw.text((sx + slot_w // 2, 448), txt, font=sans(14, bold=True), fill=col, anchor="mm")
        if sub:
            draw.text((sx + slot_w // 2, 474), sub, font=sans(12, bold=True), fill=col, anchor="mm")

    return encode_jpeg(img)
