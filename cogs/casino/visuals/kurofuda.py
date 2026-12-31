"""黒札（公開盤面 960×560・本人専用大判手札 860×440）の描画。

公開盤面では生存者／勝者の非公開手札および未使用の再起札を絶対に描画しない。
"""

import math
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from cogs.shared.visual import (
    KUROFUDA_NOIR,
    VELVET_CRIMSON,
    Palette,
    draw_divider,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    encode_animated_webp,
    encode_webp,
    load_sprite,
    luxury_backdrop,
    mincho,
    paste_card_with_shadow,
    render_card_back,
    sans,
    truncate_text,
)
from domain.games import kurofuda as rules

_BW, _BH = 960, 560
_HW, _HH = 860, 440
_ART_DIR = Path(__file__).resolve().parents[3] / "assets" / "visual" / "kurofuda"


@lru_cache(maxsize=64)
def _load_kurofuda_art(rank: int, size: tuple[int, int], *, awakened: bool = False) -> Image.Image | None:
    """`assets/visual/kurofuda/card_{rank}.jpg` をアスペクト比維持でクロップして返す（欠損時は None）。"""
    path = (
        _ART_DIR / "card_1_awakened.jpg" if (rank == rules.RANK_DEBTOR and awakened) else _ART_DIR / f"card_{rank}.jpg"
    )
    if not path.exists():
        path = _ART_DIR / f"card_{rank}.jpg"
    if not path.exists():
        return None
    with Image.open(path) as raw:
        return ImageOps.fit(
            raw.convert("RGBA"),
            size,
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.35),
        )


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    w, h = size
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    return mask


def _build_card_scrim(size: tuple[int, int], base_rgb: tuple[int, int, int]) -> Image.Image:
    """上段のイラストを見せつつ下部テキストの可読性を確保する縦グラデーション幕を生成する。"""
    w, h = size
    scrim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(scrim)
    for y in range(h):
        t = y / float(max(1, h - 1))
        if t < 0.18:
            alpha = int(78 * (1.0 - t / 0.18))
            col = (8, 6, 10, alpha)
        elif t < 0.44:
            continue
        elif t < 0.68:
            u = (t - 0.44) / 0.24
            alpha = int(234 * u * u * (3.0 - 2.0 * u))
            col = (*base_rgb, alpha)
        else:
            u = (t - 0.68) / 0.32
            alpha = int(234 + 14 * u)
            col = (*base_rgb, alpha)
        sdraw.line([(0, y), (w, y)], fill=col)
    return scrim


def _tier_colors(rank: int) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int, int]]:
    # Activity games.css の 5 ティア（low / mid / high / imperial / rebel）と厳密一致
    if rank >= 10:
        return (72, 18, 24), (20, 7, 10), (232, 72, 88, 255)
    if rank == 9:
        return (72, 50, 18), (22, 14, 8), (247, 213, 116, 255)
    if rank >= 7:
        return (44, 34, 16), (14, 11, 8), (216, 174, 83, 245)
    if rank >= 4:
        return (34, 30, 38), (12, 11, 16), (184, 163, 120, 230)
    return (30, 22, 24), (11, 9, 11), (143, 120, 114, 215)


def _awakened_debtor_colors() -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int, int]]:
    return (96, 16, 24), (22, 6, 10), (248, 86, 98, 255)


def _render_kurofuda_card(
    rank: int,
    *,
    width: int = 216,
    height: int = 278,
    locked: bool = False,
    awakened: bool = False,
) -> Image.Image:
    """黒札オリジナルの大判カードを描画する（イラスト同梱時は全面アート優先）。"""
    cdef = rules.CARD_DEFS[rank]
    is_gekokujo = rank == rules.RANK_DEBTOR and awakened
    top_rgb, bot_rgb, border = _awakened_debtor_colors() if is_gekokujo else _tier_colors(rank)
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    r = max(10, width // 14)
    # 物理カード厚エッジ（下端 3px）
    draw.rounded_rectangle(
        (0, 3, width - 1, height - 1),
        radius=r,
        fill=(max(0, border[0] - 85), max(0, border[1] - 85), max(0, border[2] - 65), 255),
    )

    inner_x0, inner_y0, inner_x1, inner_y1 = 3, 3, width - 3, height - 7
    inner_size = (inner_x1 - inner_x0, inner_y1 - inner_y0)
    art = _load_kurofuda_art(rank, inner_size, awakened=is_gekokujo)
    if art is not None:
        draw.rounded_rectangle((0, 0, width - 1, height - 4), radius=r, fill=(*bot_rgb, 255))
        composed = art.copy()
        composed.alpha_composite(_build_card_scrim(inner_size, bot_rgb))
        art_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        art_layer.paste(composed, (inner_x0, inner_y0), _rounded_mask(inner_size, max(6, r - 3)))
        img.alpha_composite(art_layer)
        draw.rounded_rectangle((0, 0, width - 1, height - 4), radius=r, outline=border, width=3)
    else:
        draw.rounded_rectangle((0, 0, width - 1, height - 4), radius=r, fill=(*top_rgb, 255), outline=border, width=3)
        es = int(width * 0.48)
        emblem = load_sprite(f"kurofuda_emblem_{rank}.png", (es, es))
        img.alpha_composite(emblem, ((width - es) // 2, int(height * 0.16)))

    draw.rounded_rectangle((7, 7, width - 8, height - 11), radius=max(6, r - 4), outline=(*border[:3], 130), width=1)
    gloss = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(gloss).polygon(
        [(r, 3), (int(width * 0.72), 3), (int(width * 0.30), int(height * 0.38)), (3, int(height * 0.38)), (3, r)],
        fill=(255, 255, 255, 18 if art is not None else 24),
    )
    img.alpha_composite(gloss)

    # ランク紋章（左上）
    rk_r = max(14, int(width * 0.115))
    rx, ry = 18 + rk_r, 18 + rk_r
    draw.ellipse((rx - rk_r, ry - rk_r, rx + rk_r, ry + rk_r), fill=(12, 10, 12, 235), outline=border, width=2)
    draw.text((rx, ry), str(cdef.rank), font=mincho(max(16, int(width * 0.13))), fill=(252, 234, 178, 255), anchor="mm")

    if is_gekokujo:
        f_badge = sans(max(10, int(width * 0.055)), bold=True)
        bw = int(draw.textlength("下剋上", font=f_badge)) + 18
        draw_pill(
            draw,
            width - 14 - bw,
            16,
            "下剋上",
            f_badge,
            bg=(158, 22, 38, 245),
            fg=(255, 236, 184, 255),
            outline=(252, 198, 96, 255),
            pad_x=9,
            pad_y=3,
        )

    # 役名（明朝）
    name_y = int(height * 0.65)
    draw_divider(draw, 22, width - 22, name_y - 10, (*border[:3], 145))
    draw_gold_text(
        img,
        (width // 2, name_y + 10),
        cdef.name,
        mincho(max(16, int(width * 0.135))),
        top_rgb=(255, 224, 152) if is_gekokujo else (255, 244, 206),
        mid_rgb=(248, 102, 96) if is_gekokujo else border[:3],
        bot_rgb=(172, 24, 34)
        if is_gekokujo
        else (max(0, border[0] - 60), max(0, border[1] - 60), max(0, border[2] - 50)),
        anchor="mm",
    )

    # 効果要約（最大3行まで丁寧に折り返し、途中で切れにくくする）
    if width >= 170:
        f_eff = sans(11)
        eff = "下剋上覚醒！対象に1枚引かせ2枚公開、1枚を破棄（公開粛清）" if is_gekokujo else cdef.short_effect
        max_chars = max(12, (width - 28) // 12)
        lines = [eff[i : i + max_chars] for i in range(0, len(eff), max_chars)][:3]
        if len(eff) > max_chars * 3:
            lines[-1] = lines[-1][:-1] + "…"
        start_y = int(height * 0.77)
        for li, line in enumerate(lines):
            draw.text((width // 2, start_y + li * 16), line, font=f_eff, fill=(230, 222, 210, 240), anchor="mm")

    if locked:
        img.alpha_composite(load_sprite("lock_crimson.png", (24, 24)), (width - 36, 12))
    return img


def _render_mini_discard(rank: int, *, w: int = 44, h: int = 62, awakened: bool = False) -> Image.Image:
    is_gekokujo = rank == rules.RANK_DEBTOR and awakened
    top_rgb, bot_rgb, border = _awakened_debtor_colors() if is_gekokujo else _tier_colors(rank)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    inner_size = (w - 4, h - 4)
    art = _load_kurofuda_art(rank, inner_size, awakened=is_gekokujo)
    if art is not None:
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=6, fill=(*bot_rgb, 255))
        composed = art.copy()
        band = Image.new("RGBA", inner_size, (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(band, "RGBA")
        bdraw.rectangle((0, 0, inner_size[0], 19), fill=(10, 8, 12, 165))
        bdraw.rectangle((0, inner_size[1] - 16, inner_size[0], inner_size[1]), fill=(10, 8, 12, 195))
        composed.alpha_composite(band)
        art_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        art_layer.paste(composed, (2, 2), _rounded_mask(inner_size, 4))
        img.alpha_composite(art_layer)
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=6, outline=border, width=2)
        draw.text((w // 2, 11), str(rank), font=mincho(15), fill=(252, 232, 174, 255), anchor="mm")
    else:
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=6, fill=(*top_rgb, 245), outline=border, width=2)
        draw.text((w // 2, 13), str(rank), font=mincho(16), fill=(252, 232, 174, 255), anchor="mm")
        emb = load_sprite(f"kurofuda_emblem_{rank}.png", (28, 28))
        img.alpha_composite(emb, ((w - 28) // 2, 22))
    label = "下剋" if is_gekokujo else rules.CARD_DEFS[rank].name[:2]
    draw.text((w // 2, h - 8), label, font=sans(9, bold=True), fill=(238, 232, 220, 235), anchor="mm")
    return img


def _kurofuda_palette(game: rules.KurofudaGame) -> Palette:
    """債務者 1 枚以上で Activity 同様の深紅下剋上モードへ切り替える。"""
    return VELVET_CRIMSON if game.total_debtor_discards() >= 1 else KUROFUDA_NOIR


def _draw_gekokujo_pulse_frame(base: Image.Image, margin: int, k: int, n_frames: int) -> Image.Image:
    frame = base.copy()
    w, h = frame.size
    pulse = 0.5 + 0.5 * math.sin(k * math.tau / n_frames)
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle(
        (margin, margin, w - margin - 1, h - margin - 1),
        radius=18,
        outline=(244, 63, 94, int(90 + pulse * 135)),
        width=6,
    )
    frame.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=6)))
    fdraw = ImageDraw.Draw(frame, "RGBA")
    fdraw.rounded_rectangle(
        (margin, margin, w - margin - 1, h - margin - 1),
        radius=18,
        outline=(253, 224, 71, int(90 + pulse * 110)),
        width=2,
    )
    # 枠上辺・下辺を逆方向に走る紅金シマー帯（下剋上待機／発動の緊張感＋フレーム保持）
    span = max(80, w // 5)
    travel = w - margin * 2 - span
    tx = margin + int((k / n_frames) * travel)
    bx = (w - margin - span) - int((k / n_frames) * travel)
    fdraw.line([(tx, margin), (tx + span, margin)], fill=(255, 240, 162, 240), width=4)
    fdraw.line([(bx, h - margin - 1), (bx + span, h - margin - 1)], fill=(251, 113, 133, 240), width=4)
    return frame


def _draw_hud(img: Image.Image, draw: ImageDraw.ImageDraw, game: rules.KurofudaGame, bet: int, w: int) -> None:
    p = _kurofuda_palette(game)
    draw_gold_text(img, (42, 28), "黒札", mincho(30), top_rgb=p.gold_light, mid_rgb=p.gold, bot_rgb=p.gold_dark)
    draw.text((112, 39), f"KUROFUDA  •  BET {bet:,}", font=sans(13, bold=True), fill=(*p.muted, 255))

    x = w - 42
    debtors = game.total_debtor_discards()
    if debtors >= 2:
        debtor_badge = ("債務者 2/2 下剋上", (178, 34, 42, 248))
    elif debtors == 1:
        debtor_badge = ("債務者 1/2 下剋上待機", (156, 24, 40, 245))
    else:
        debtor_badge = (f"債務者 {debtors}/2", (36, 20, 24, 220))
    badges = [
        debtor_badge,
        (
            f"再起札 {'残あり' if game.comeback is not None else '使用済'}",
            (64, 48, 20, 228) if game.comeback is not None else (34, 30, 34, 210),
        ),
        (f"山札 {len(game.deck)}枚", p.panel_fill),
        (f"T{game.turn}", p.panel_fill),
    ]
    f_b = sans(13, bold=True)
    for txt, bg in badges:
        bw = int(draw.textlength(txt, font=f_b)) + 24
        x -= bw
        draw_pill(draw, x, 30, txt, f_b, bg=bg, fg=p.gold_light, outline=(*p.gold, 175), pad_x=12, pad_y=4)
        x -= 10
    draw_divider(draw, 40, w - 40, 74, (*p.gold, 120))


def _draw_player_lane(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    name: str,
    alive: bool,
    protected: bool,
    active: bool,
    winner: bool,
    hand_count: int,
    discards: Sequence[int],
    reveal_cards: Sequence[int] = (),
    awakened_debtor_discard: bool = False,
    palette: Palette = KUROFUDA_NOIR,
) -> None:
    p = palette
    x0, y0, x1, y1 = box
    if winner:
        outline, fill, bw = (255, 224, 114, 255), (54, 34, 14, 238), 3
    elif active and alive:
        outline, fill, bw = (*p.gold_light, 255), (48, 18, 26, 240), 3
    elif not alive:
        outline, fill, bw = (118, 72, 78, 150), (20, 12, 15, 195), 1
    else:
        outline, fill, bw = (*p.gold, 140), p.panel_fill, 1

    draw_panel(draw, box, fill=fill, outline=outline, radius=12, width=bw)
    name_col = (156, 138, 140, 220) if not alive else (248, 242, 232, 255)
    draw.text((x0 + 18, y0 + 14), truncate_text(draw, name, mincho(20), 220), font=mincho(20), fill=name_col)

    bx = x0 + 250
    if winner:
        img.alpha_composite(load_sprite("crown_gold.png", (24, 24)), (bx, y0 + 13))
        bx += 30
        bx = draw_pill(draw, bx, y0 + 14, "勝利", sans(12, bold=True), bg=(108, 76, 18, 232), fg=p.gold_light) + 8
    if not alive:
        bx = (
            draw_pill(draw, bx, y0 + 14, "脱落", sans(12, bold=True), bg=(122, 24, 36, 225), fg=(255, 210, 216, 255))
            + 8
        )
    elif protected:
        img.alpha_composite(load_sprite("shield_iron.png", (22, 22)), (bx, y0 + 14))
        bx += 26
        bx = (
            draw_pill(draw, bx, y0 + 14, "鉄壁", sans(12, bold=True), bg=(30, 48, 74, 225), fg=(214, 232, 252, 255)) + 8
        )
    if active and alive and not winner:
        draw_pill(draw, bx, y0 + 14, "手番", sans(12, bold=True), bg=(136, 94, 20, 235), fg=p.gold_light)

    # 捨て札ミニカード列
    if discards:
        dx = x0 + 18
        mini_h = 54 if (y1 - y0) >= 98 else 42
        mini_w = 38 if mini_h == 54 else 32
        mini_y = y0 + (46 if mini_h == 54 else 42)
        shown_discards = list(discards[-10:])
        awk_idx = (
            max((di for di, dr in enumerate(shown_discards) if dr == rules.RANK_DEBTOR), default=-1)
            if awakened_debtor_discard
            else -1
        )
        for di, rank in enumerate(shown_discards):
            img.alpha_composite(_render_mini_discard(rank, w=mini_w, h=mini_h, awakened=(di == awk_idx)), (dx, mini_y))
            dx += mini_w + 6
    else:
        draw.text((x0 + 18, y0 + 58), "捨て札なし", font=sans(13), fill=(170, 148, 150, 200))

    # 右端: 公開OKな手札のみ描画（秘匿時は必ず裏面カード）
    if reveal_cards:
        rx = x1 - 18 - len(reveal_cards[:2]) * 48
        for rank in reveal_cards[:2]:
            img.alpha_composite(_render_mini_discard(rank, w=42, h=60), (rx, y0 + 24))
            rx += 48
    elif alive:
        back = render_card_back(42, 60)
        for i in range(min(2, hand_count)):
            paste_card_with_shadow(img, back, (x1 - 66 - i * 16, y0 + 24))


def _find_gekokujo_uid(game: rules.KurofudaGame, names: dict[int, str]) -> int | None:
    if game.total_debtor_discards() < 2:
        return None
    trigger_lines = [line for line in reversed(game.logs) if "下剋上" in line or "債務者（2枚目）" in line]
    for line in trigger_lines:
        matched = next(
            (
                cand
                for cand in game.players
                if f"{names.get(cand, str(cand))} が" in line or f"{names.get(cand, str(cand))} →" in line
            ),
            None,
        )
        if matched is not None:
            return matched
    return None


def render_kurofuda_board(
    game: rules.KurofudaGame,
    names: dict[int, str],
    bet: int,
    *,
    viewer_uid: int | None = None,
    god_view: bool = False,
    animated: bool = False,
) -> bytes:
    """黒札の公開／神視点盤面（800px WebP）。非公開手札と未使用再起札は絶対に描画しない。"""
    p = _kurofuda_palette(game)
    img = luxury_backdrop(_BW, _BH, p.bg_center, p.bg_edge, grain=7).copy()
    draw_luxury_frame(img, p, margin=14, watermark_opacity=0.06, corner_size=52)
    draw = ImageDraw.Draw(img, "RGBA")
    _draw_hud(img, draw, game, bet, _BW)

    n = len(game.players)
    lane_h = 104 if n <= 3 else 90
    gap = 12 if n <= 3 else 8
    y = 88 if n <= 3 else 84
    win_set = set(game.winner_uids)
    finished = game.is_finished()
    gekokujo_uid = _find_gekokujo_uid(game, names)
    for uid in game.players:
        alive = bool(game.alive.get(uid, False))
        # 公開条件: god_view または 本人 または (終了時に敗北生存者) のみ
        show_hand = god_view or uid == viewer_uid or (finished and alive and uid not in win_set)
        reveal = game.hands[uid] if (show_hand and alive) else ()
        _draw_player_lane(
            img,
            draw,
            (42, y, _BW - 42, y + lane_h),
            name=names.get(uid, str(uid)),
            alive=alive,
            protected=bool(game.protected.get(uid, False)),
            active=uid == game.active_uid and not finished,
            winner=uid in win_set,
            hand_count=len(game.hands.get(uid, ())),
            discards=game.discards.get(uid, ()),
            reveal_cards=reveal,
            awakened_debtor_discard=(uid == gekokujo_uid),
            palette=p,
        )
        y += lane_h + gap

    # 再起札封印表示（左下）
    fy = _BH - 58
    if game.comeback is not None and god_view:
        img.alpha_composite(_render_mini_discard(game.comeback, w=32, h=44), (48, fy - 4))
        draw.text(
            (92, fy + 16),
            f"再起札（神視点）: {rules.card_short(game.comeback)}",
            font=sans(14, bold=True),
            fill=p.gold_light,
            anchor="lm",
        )
    elif game.comeback is not None:
        img.alpha_composite(render_card_back(30, 42), (48, fy - 2))
        draw.text(
            (88, fy + 16), "再起札：裏向き封印中", font=sans(14, bold=True), fill=(214, 198, 190, 235), anchor="lm"
        )
    else:
        draw.text((48, fy + 16), "再起札：使用済み", font=sans(14, bold=True), fill=(176, 152, 152, 220), anchor="lm")

    if animated and game.total_debtor_discards() >= 1:
        frames = [_draw_gekokujo_pulse_frame(img, 14, k, 8) for k in range(8)]
        return encode_animated_webp(frames, duration_ms=110, loop=0, quality=78, method=2)
    return encode_webp(img)


def render_kurofuda_hand(
    game: rules.KurofudaGame,
    names: dict[int, str],
    uid: int,
    bet: int,
    *,
    animated: bool = False,
) -> bytes:
    """参加者専用の統合手札パネル（800px WebP）。本人の札を大判オリジナル黒札として描く。"""
    p = _kurofuda_palette(game)
    img = luxury_backdrop(_HW, _HH, p.bg_center, p.bg_edge, grain=6).copy()
    draw_luxury_frame(img, p, margin=12, watermark_opacity=0.045, corner_size=44)
    draw = ImageDraw.Draw(img, "RGBA")
    _draw_hud(img, draw, game, bet, _HW)

    # 誰の手番か＆策士/公開粛清の提示
    alive = bool(game.alive.get(uid, False))
    active = uid == game.active_uid and not game.is_finished()
    if not alive:
        draw.text((_HW // 2, 250), "脱落しました — 観戦モード", font=mincho(30), fill=(238, 182, 188, 240), anchor="mm")
        return encode_webp(img)

    if game.phase == rules.PHASE_STRATEGIST_PICK and active and game.strategist_choices:
        cards_to_show = list(game.strategist_choices[:3])
        heading = "策士の先読み — 残す1枚を選択"
    elif game.phase == rules.PHASE_PURGE_PICK and active and game.pending_target_cards:
        cards_to_show = list(game.pending_target_cards[:2])
        heading = "公開粛清 — 破棄する1枚を選択"
    else:
        cards_to_show = list(game.hands.get(uid, ()))
        heading = f"あなたの手番 — {names.get(uid, '')}" if active else f"あなたの手札 — {names.get(uid, '')}"

    draw.text(
        (_HW // 2, 96), truncate_text(draw, heading, mincho(20), 760), font=mincho(20), fill=p.gold_light, anchor="ma"
    )
    n = len(cards_to_show)
    if n == 0:
        return encode_webp(img)
    cw, ch = (252, 286) if n <= 2 else (206, 260)
    gap = 44 if n <= 2 else 28
    total_w = n * cw + (n - 1) * gap
    sx = (_HW - total_w) // 2
    sy = 126
    debtor_awakened = game.total_debtor_discards() >= 1
    for idx, rank in enumerate(cards_to_show):
        is_awakened = rank == rules.RANK_DEBTOR and debtor_awakened
        card_img = _render_kurofuda_card(
            rank, width=cw, height=ch, locked=(rank == rules.RANK_REBEL), awakened=is_awakened
        )
        glow = (244, 63, 94, 195) if is_awakened else ((248, 214, 108, 145) if active else None)
        paste_card_with_shadow(img, card_img, (sx + idx * (cw + gap), sy), glow=glow)

    if animated and debtor_awakened:
        frames = [_draw_gekokujo_pulse_frame(img, 12, k, 8) for k in range(8)]
        return encode_animated_webp(frames, duration_ms=110, loop=0, quality=78, method=2)
    return encode_webp(img)
