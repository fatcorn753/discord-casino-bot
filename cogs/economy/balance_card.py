"""`/ペリカ 残高` 用の帝愛ブラックカード型ステータスカード描画（Pillow）。"""

import io

from PIL import Image, ImageChops, ImageDraw

from cogs.shared.visual import (
    TEIAI_NOIR,
    BalanceTheme,
    Palette,
    balance_theme,
    draw_diagonal_stripes,
    draw_divider,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    encode_webp,
    load_sprite,
    load_stage,
    luxury_backdrop,
    mincho,
    paste_alpha,
    sanitize_text,
    sans,
    truncate_text,
)
from domain import shop, teiai
from services.economy import BalanceCard

_W, _H = 960, 560


def _circle_avatar(avatar_bytes: bytes | None, name: str, size: int, theme: BalanceTheme) -> Image.Image:
    """円形アバター画像を生成する。画像が無い・壊れている場合は明朝イニシャル金紋章へフォールバック。"""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    if avatar_bytes:
        try:
            raw = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
            side = min(raw.width, raw.height)
            left = (raw.width - side) // 2
            top = (raw.height - side) // 2
            cropped = raw.crop((left, top, left + side, top + side)).resize((size, size), Image.Resampling.LANCZOS)
            canvas.paste(cropped, (0, 0), mask)
            return canvas
        except Exception:
            pass
    # フォールバック紋章（明朝イニシャル）
    draw = ImageDraw.Draw(canvas)
    draw.ellipse((0, 0, size - 1, size - 1), fill=(26, 23, 22, 255))
    safe = sanitize_text(name)
    initial = (safe[0] if safe else "T").upper()
    draw.text((size // 2, size // 2 - 2), initial, font=mincho(int(size * 0.52)), fill=theme.accent_light, anchor="mm")
    return canvas


def _draw_identity_header(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    card: BalanceCard,
    name: str,
    avatar_bytes: bytes | None,
    theme: BalanceTheme,
) -> None:
    accent_a = (*theme.accent, 210)
    draw_gold_text(
        img,
        (46, 34),
        "TEIAI UNDERGROUND FINANCE",
        sans(14, bold=True),
        top_rgb=theme.accent_light,
        mid_rgb=theme.accent,
        bot_rgb=(max(0, theme.accent[0] - 60), max(0, theme.accent[1] - 55), max(0, theme.accent[2] - 40)),
    )
    pill_x = draw_pill(
        draw,
        312,
        30,
        theme.tier_label,
        sans(13, bold=True),
        bg=(*theme.accent, 42),
        fg=(*theme.accent_light, 255),
        outline=(*theme.accent, 190),
        pad_x=11,
        pad_y=3,
    )
    status_label = teiai.STATUS_LABEL.get(card.display_status, card.display_status)
    if sanitize_text(status_label) and sanitize_text(status_label) != theme.tier_label:
        draw_pill(
            draw,
            pill_x + 8,
            30,
            status_label,
            sans(13, bold=True),
            bg=(18, 16, 18, 210),
            fg=(235, 228, 214, 255),
            outline=(*theme.accent, 110),
            pad_x=10,
            pad_y=3,
        )

    # 順位メダル（右上）
    if card.rank:
        rank_num, _val, total_n = card.rank
        rank_str = f"#{rank_num} / {total_n}"
        f_r = sans(18, bold=True)
        rw = int(draw.textlength(rank_str, font=f_r))
        rx1 = _W - 46
        rx0 = rx1 - rw - (56 if rank_num == 1 else 30)
        draw_panel(draw, (rx0, 26, rx1, 60), fill=(20, 17, 16, 220), outline=accent_a, radius=17)
        if rank_num == 1:
            img.alpha_composite(load_sprite("crown_gold.png", (22, 22)), (rx0 + 12, 32))
            draw.text((rx0 + 40, 43), rank_str, font=f_r, fill=theme.accent_light, anchor="lm")
        else:
            draw.text(((rx0 + rx1) // 2, 43), rank_str, font=f_r, fill=theme.accent_light, anchor="mm")

    draw_divider(draw, 44, _W - 44, 72, (*theme.accent, 110))

    # アバター（二重リング枠）
    av_size = 98
    av_x, av_y = 52, 92
    draw.ellipse((av_x - 5, av_y - 5, av_x + av_size + 4, av_y + av_size + 4), outline=(*theme.accent, 235), width=3)
    draw.ellipse((av_x - 9, av_y - 9, av_x + av_size + 8, av_y + av_size + 8), outline=(*theme.accent, 95), width=1)
    av = _circle_avatar(avatar_bytes, name, av_size, theme)
    img.alpha_composite(av, (av_x, av_y))

    # 名前と称号
    title_name = sanitize_text(str(card.profile.get("title_name") or ""))
    tx = 176
    if title_name:
        draw_pill(
            draw,
            tx,
            96,
            title_name,
            sans(14, bold=True),
            bg=(*theme.accent, 38),
            fg=(*theme.accent_light, 255),
            outline=(*theme.accent, 165),
            pad_x=12,
            pad_y=3,
        )
        name_y = 132
    else:
        draw.text((tx, 102), theme.tier_sub, font=sans(13, bold=True), fill=(*theme.accent, 210))
        name_y = 128

    f_name = mincho(38)
    shown_name = truncate_text(draw, name, f_name, 530) or "PLAYER"
    draw.text((tx, name_y), shown_name, font=f_name, fill=(248, 244, 234, 255), anchor="la")

    # 差押印章（破産者） / 通常時は 3D エンボス金 IC チップ
    if theme.stamp_text:
        stamp = Image.new("RGBA", (156, 72), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(stamp)
        sdraw.rounded_rectangle((4, 4, 151, 67), radius=8, outline=(228, 48, 66, 235), width=5)
        sdraw.rounded_rectangle((11, 11, 144, 60), radius=5, outline=(228, 48, 66, 170), width=2)
        sdraw.text((78, 36), theme.stamp_text, font=mincho(38), fill=(236, 58, 74, 240), anchor="mm")
        rot = stamp.rotate(14, resample=Image.Resampling.BICUBIC, expand=True)
        img.alpha_composite(rot, (_W - rot.width - 54, 86))
    else:
        ic_chip = load_stage("3d/ic_chip_gold_3d.png", (80, 63))
        if ic_chip is not None:
            paste_alpha(img, ic_chip, (_W - 134, 114), opacity=0.92)


def _draw_balance_plate(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    card: BalanceCard,
    theme: BalanceTheme,
) -> None:
    s = card.stats
    draw_panel(draw, (46, 214, _W - 46, 326), fill=theme.panel_fill, outline=(*theme.accent, 140), radius=14)
    draw.text((72, 228), "手元残高  BALANCE", font=sans(13, bold=True), fill=(192, 184, 168, 255))

    bal_str = f"{int(s['balance']):,}"
    bal_font = sans(52, bold=True)
    bw = draw_gold_text(
        img,
        (72, 248),
        bal_str,
        bal_font,
        top_rgb=theme.accent_light,
        mid_rgb=theme.accent,
        bot_rgb=(max(0, theme.accent[0] - 58), max(0, theme.accent[1] - 52), max(0, theme.accent[2] - 34)),
    )
    draw.text((int(72 + bw + 10), 280), "ペリカ", font=mincho(22), fill=theme.accent_light, anchor="la")

    # 右側: 純資産 & 借金ピル
    net_val = card.groups["net"] if card.groups else int(s["balance"])
    rx = _W - 72
    draw.text((rx, 232), "純資産  NET ASSETS", font=sans(13, bold=True), fill=(182, 174, 158, 255), anchor="ra")
    draw.text((rx, 256), f"{net_val:,} P", font=sans(28, bold=True), fill=(246, 242, 232, 255), anchor="ra")
    debt = int(s.get("debt") or 0)
    if debt > 0:
        d_txt = f"帝愛借金  {debt:,} P"
        dw = int(draw.textlength(d_txt, font=sans(13, bold=True)))
        draw_pill(
            draw,
            rx - dw - 24,
            290,
            d_txt,
            sans(13, bold=True),
            bg=(158, 26, 43, 215),
            fg=(255, 224, 228, 255),
            outline=(240, 86, 104, 220),
            pad_x=12,
            pad_y=3,
        )


def _draw_asset_bar(draw: ImageDraw.ImageDraw, card: BalanceCard, theme: BalanceTheme, trust_exit_fee: int) -> None:
    if not card.groups:
        return
    g = card.groups
    liq = max(0, int(g["liquid"]))
    fix = max(0, int(g["fixed"]))
    lia = max(0, int(g["liabilities"]))
    total = max(1, liq + fix + lia)
    bx0, bx1, by0, by1 = 46, _W - 46, 344, 360
    bw = bx1 - bx0
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=8, fill=(28, 26, 28, 220), outline=(*theme.accent, 75), width=1)
    segs = [
        (liq, (52, 176, 148, 245)),
        (fix, (216, 174, 83, 245)),
        (lia, (206, 54, 70, 245)),
    ]
    cur = float(bx0)
    for val, col in segs:
        if val <= 0:
            continue
        seg_w = max(6.0, bw * (val / total))
        end_x = min(float(bx1), cur + seg_w)
        draw.rounded_rectangle((int(cur), by0, int(end_x), by1), radius=6, fill=col)
        if end_x - cur > 14:
            hi = (min(255, col[0] + 62), min(255, col[1] + 58), min(255, col[2] + 52), 255)
            draw.line([(int(cur) + 6, by0 + 2), (int(end_x) - 6, by0 + 2)], fill=hi, width=2)
        cur = end_x

    f_leg = sans(14, bold=True)
    items = [
        ("流動資産", f"{liq:,}", (52, 176, 148, 255)),
        ("固定資産", f"{fix:,}", (216, 174, 83, 255)),
        ("負債", f"{lia:,}", (224, 78, 92, 255)),
    ]
    lx = bx0
    for lbl, val_s, col in items:
        draw.ellipse((lx, 372, lx + 10, 382), fill=col)
        txt = f"{lbl} {val_s}"
        draw.text((lx + 16, 367), txt, font=f_leg, fill=(224, 218, 206, 255))
        lx += int(draw.textlength(txt, font=f_leg)) + 36
    if trust_exit_fee > 0:
        eff = max(0, liq - trust_exit_fee)
        warn = f"信託留保後 流動 {eff:,}"
        draw.text((bx1, 367), warn, font=sans(13, bold=True), fill=(250, 194, 112, 255), anchor="ra")


def _draw_stats_grid(draw: ImageDraw.ImageDraw, card: BalanceCard, theme: BalanceTheme) -> None:
    s, play = card.stats, card.play
    win_rate = f"{play['wins'] * 100 // play['plays']}%" if play["plays"] else "—"
    win_sub = f"{play['plays']:,}戦" if play["plays"] else "未対戦"
    net_total = int(play["net_total"])
    net_str = f"{net_total:+,}" if play["plays"] else "0"
    net_col = (84, 224, 152, 255) if net_total > 0 else ((238, 96, 108, 255) if net_total < 0 else (238, 232, 220, 255))
    streak = int(s["daily_streak"])
    best_streak = int(play["best_streak"])
    tiles = [
        ("勝率", win_rate, win_sub, (246, 242, 232, 255)),
        ("最大の勝ち", f"{int(s['biggest_win']):,}", f"遊んだ回数 {int(s['games_played']):,}", theme.accent_light),
        ("ゲーム損益", net_str, "集計開始以降", net_col),
        (
            "連続ログイン",
            f"{streak}日",
            f"最大連勝 {best_streak}連勝" if best_streak >= 2 else "—",
            (246, 242, 232, 255),
        ),
    ]
    gap = 14
    tw = (_W - 92 - gap * 3) // 4
    y0, y1 = 400, 488
    for idx, (label, val, sub, val_col) in enumerate(tiles):
        x0 = 46 + idx * (tw + gap)
        draw_panel(draw, (x0, y0, x0 + tw, y1), fill=theme.panel_fill, outline=(*theme.accent, 96), radius=12)
        draw.text((x0 + 16, y0 + 14), label, font=sans(13, bold=True), fill=(176, 168, 154, 255))
        draw.text(
            (x0 + 16, y0 + 36),
            truncate_text(draw, val, sans(26, bold=True), tw - 28),
            font=sans(26, bold=True),
            fill=val_col,
        )
        draw.text((x0 + 16, y0 + 66), sub, font=sans(12), fill=(166, 160, 148, 255))


def _draw_collection_footer(
    img: Image.Image, draw: ImageDraw.ImageDraw, card: BalanceCard, theme: BalanceTheme
) -> None:
    owned, total_val = shop.collection_value(card.inventory)
    frozen = bool(card.profile.get("frozen"))
    fy = 504
    if owned and frozen:
        img.alpha_composite(load_sprite("lock_crimson.png", (22, 22)), (48, fy + 2))
        txt = f"コレクション {len(owned)}点（{total_val:,} P） — 帝愛により差し押さえ中"
        draw.text((78, fy + 13), txt, font=sans(15, bold=True), fill=(248, 140, 150, 255), anchor="lm")
    elif owned:
        img.alpha_composite(load_sprite("crown_gold.png", (22, 22)), (48, fy + 2))
        txt = f"コレクション {len(owned)}点  ・  資産価値 {total_val:,} ペリカ"
        draw.text((78, fy + 13), txt, font=sans(15, bold=True), fill=theme.accent_light, anchor="lm")
    else:
        draw.text(
            (52, fy + 13),
            "TEIAI OFFICIAL MEMBER CARD  —  PELICALEDGER",
            font=sans(12, bold=True),
            fill=(154, 146, 134, 220),
            anchor="lm",
        )
    draw.text(
        (_W - 48, fy + 13),
        f"TEIAI-VIP •••• •••• {int(card.stats['user_id']) % 10_000:04d}",
        font=sans(13, bold=True),
        fill=(158, 150, 138, 220),
        anchor="rm",
    )


def render_balance_card(
    card: BalanceCard,
    name: str,
    *,
    avatar_bytes: bytes | None = None,
    trust_exit_fee: int = 0,
) -> bytes:
    """BalanceCard を帝愛会員証（ブラックカード仕様）の 960×560 PNG へ描画する。"""
    color_id = card.profile.get("card_color")
    color_item = shop.BY_ID.get(color_id) if color_id is not None else None
    raw_color = color_item.value if color_item is not None and isinstance(color_item.value, int) else None
    theme = balance_theme(card.display_status, raw_color)

    img = luxury_backdrop(_W, _H, theme.bg_center, theme.bg_edge, grain=6).copy()
    metal = load_stage("3d/balance_metal_bg.jpg", (_W, _H))
    if metal is not None:
        base_rgb = img.convert("RGB")
        blended = ImageChops.soft_light(base_rgb, metal.convert("RGB"))
        img = Image.blend(base_rgb, blended, 0.72).convert("RGBA")
    if theme.stripe_color is not None:
        draw_diagonal_stripes(img, theme.stripe_color, step=34, width=10)
    if theme.gold_mode:
        paste_alpha(img, load_sprite("crest_teiai.png", (320, 320)), (_W - 300, 110), opacity=0.09)

    palette = Palette(
        bg_center=theme.bg_center,
        bg_edge=theme.bg_edge,
        panel_fill=theme.panel_fill,
        panel_alt=TEIAI_NOIR.panel_alt,
        gold_light=theme.accent_light,
        gold=theme.accent,
        gold_dark=TEIAI_NOIR.gold_dark,
        accent=theme.accent,
        danger=TEIAI_NOIR.danger,
        success=TEIAI_NOIR.success,
        text=TEIAI_NOIR.text,
        muted=TEIAI_NOIR.muted,
        border=(*theme.accent, 210),
    )
    draw_luxury_frame(img, palette, margin=14, watermark_opacity=0.0, corner_size=54)
    draw = ImageDraw.Draw(img, "RGBA")
    _draw_identity_header(img, draw, card, name, avatar_bytes, theme)
    _draw_balance_plate(img, draw, card, theme)
    _draw_asset_bar(draw, card, theme, trust_exit_fee)
    _draw_stats_grid(draw, card, theme)
    _draw_collection_footer(img, draw, card, theme)
    return encode_webp(img)
