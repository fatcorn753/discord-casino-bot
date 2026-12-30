"""高級トランプカード・裏面カード描画とキャッシュ。"""

from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

from cogs.shared.visual.canvas import load_sprite
from cogs.shared.visual.fonts import mincho

_SUIT_MAP: dict[str | int, str] = {
    0: "spade",
    1: "heart",
    2: "diamond",
    3: "club",
    "♠": "spade",
    "♠️": "spade",
    "spade": "spade",
    "♥": "heart",
    "♥️": "heart",
    "heart": "heart",
    "♦": "diamond",
    "♦️": "diamond",
    "diamond": "diamond",
    "♣": "club",
    "♣️": "club",
    "club": "club",
}
_RED_SUITS = frozenset({"heart", "diamond"})
_FACE_RANKS = frozenset({"A", "J", "Q", "K"})


def normalize_suit(suit: str | int) -> str:
    """スート表現（絵文字・記号・ポーカー整数インデックス）を正規キーへ統一する。"""
    return _SUIT_MAP.get(suit, "spade")


@lru_cache(maxsize=128)
def render_playing_card(
    rank: str,
    suit_key: str,
    *,
    width: int = 112,
    height: int = 158,
    highlight: bool = False,
    dim: bool = False,
) -> Image.Image:
    """象牙色リネン地＋金細線＋高精細スート紋章のラグジュアリートランプを生成する。"""
    suit = normalize_suit(suit_key)
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    r = max(8, width // 11)

    # 物理カード厚エッジ（下端 3px）＋象牙色リネン地＋金細線
    border_col = (248, 214, 108, 255) if highlight else (202, 166, 92, 235)
    bw = 3 if highlight else 2
    draw.rounded_rectangle((0, 2, width - 1, height - 1), radius=r, fill=(186, 170, 140, 255))
    body_h = height - 3
    draw.rounded_rectangle((0, 0, width - 1, body_h), radius=r, fill=(246, 239, 222, 255), outline=border_col, width=bw)
    draw.rounded_rectangle(
        (5, 5, width - 6, body_h - 5),
        radius=max(5, r - 3),
        fill=(252, 247, 234, 255),
        outline=(212, 182, 118, 125),
        width=1,
    )
    # ほのかな上端グロス反射
    gloss = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(gloss).polygon(
        [(r, 2), (int(width * 0.68), 2), (int(width * 0.28), int(height * 0.44)), (2, int(height * 0.44)), (2, r)],
        fill=(255, 255, 255, 34),
    )
    img.alpha_composite(gloss)

    ink = (164, 26, 44, 255) if suit in _RED_SUITS else (22, 24, 30, 255)
    rank_size = max(16, int(width * 0.25))
    f_rank = mincho(rank_size)
    px = max(9, width // 10)
    py = max(7, height // 22)
    draw.text((px, py), rank, font=f_rank, fill=ink, anchor="la")

    small_s = max(14, int(width * 0.19))
    small_suit = load_sprite(f"suit_{suit}.png", (small_s, small_s))
    img.alpha_composite(small_suit, (px, py + rank_size + 2))

    # 中央紋章（ミニカードでは右下インデックス・メダリオンを省き、視認性を優先する）
    if width < 70:
        center_s = max(24, int(width * 0.56))
        center_suit = load_sprite(f"suit_{suit}.png", (center_s, center_s))
        img.alpha_composite(center_suit, ((width - center_s) // 2, int(height * 0.62) - center_s // 2))
    else:
        center_s = max(28, int(width * 0.46))
        center_suit = load_sprite(f"suit_{suit}.png", (center_s, center_s))
        if rank in _FACE_RANKS:
            mx, my = width // 2, int(height * 0.54)
            rad = int(width * 0.29)
            med_fill = (244, 234, 208, 255) if suit not in _RED_SUITS else (248, 228, 226, 255)
            draw.ellipse((mx - rad, my - rad, mx + rad, my + rad), fill=med_fill, outline=(204, 166, 86, 235), width=2)
            inner_s = int(center_s * 0.84)
            img.alpha_composite(
                load_sprite(f"suit_{suit}.png", (inner_s, inner_s)), (mx - inner_s // 2, my - inner_s // 2)
            )
        else:
            img.alpha_composite(center_suit, ((width - center_s) // 2, int(height * 0.54) - center_s // 2))
        # 右下反転インデックス
        draw.text((width - px, height - py - 2), rank, font=f_rank, fill=ink, anchor="rd")

    if dim:
        shade = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ImageDraw.Draw(shade).rounded_rectangle((0, 0, width - 1, height - 1), radius=r, fill=(10, 10, 14, 120))
        img.alpha_composite(shade)
    return img


@lru_cache(maxsize=32)
def render_card_back(width: int = 112, height: int = 158) -> Image.Image:
    """金箔ギヨシェ模様の裏面カードを取得・リサイズキャッシュする。"""
    return load_sprite("card_back_luxury.png", (width, height))


def paste_card_with_shadow(
    base: Image.Image,
    card: Image.Image,
    pos: tuple[int, int],
    *,
    angle: float = 0.0,
    glow: tuple[int, int, int, int] | None = None,
) -> None:
    """GaussianBlur による柔らかな立体シャドウ（＋任意の金/紅光輪）を付けて配置する。"""
    cw, ch = card.size
    if glow is not None:
        gpad = 16
        gl = Image.new("RGBA", (cw + gpad * 2, ch + gpad * 2), (0, 0, 0, 0))
        ImageDraw.Draw(gl).rounded_rectangle(
            (gpad - 3, gpad - 3, cw + gpad + 3, ch + gpad + 3),
            radius=max(10, cw // 9),
            outline=glow,
            width=7,
        )
        gl = gl.filter(ImageFilter.GaussianBlur(radius=6))
        rotated_g = gl.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True) if angle else gl
        base.alpha_composite(rotated_g, (pos[0] - (rotated_g.width - cw) // 2, pos[1] - (rotated_g.height - ch) // 2))

    spad = 12
    shadow = Image.new("RGBA", (cw + spad * 2, ch + spad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (spad, spad, cw + spad - 1, ch + spad - 1), radius=max(8, cw // 11), fill=(0, 0, 0, 145)
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=5))
    if angle:
        shadow = shadow.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        card = card.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    sx = (shadow.width - cw) // 2
    sy = (shadow.height - ch) // 2
    dx = (card.width - cw) // 2
    dy = (card.height - ch) // 2
    base.alpha_composite(shadow, (pos[0] - sx + 5, pos[1] - sy + 8))
    base.alpha_composite(card, (pos[0] - dx, pos[1] - dy))
