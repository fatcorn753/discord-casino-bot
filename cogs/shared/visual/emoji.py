"""絵文字を絵として描く。スキンの絵柄（catalogs/skins.yaml）を、画像でもそのまま見せるための共通部品。

画像用のフォントには絵文字がないので、焼き込んだ PNG（assets/visual/）を貼る。スロットの既定の絵柄は専用の絵を使い、
ほかは assets/visual/emoji/ の絵を使う。画像がない絵文字は test_skin_visuals.py が見つける。
"""

from PIL import Image

from cogs.shared.visual.canvas import ASSET_DIR, load_sprite
from cogs.shared.visual.fonts import FontObj, sanitize_text

_OWN_ART: dict[str, str] = {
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


def emoji_file_name(symbol: str) -> str:
    """絵文字の画像の名前（Noto Emoji と同じ、コードポイントの並び。異体字セレクタは除く）。"""
    return "_".join(f"{ord(ch):04x}" for ch in symbol if ord(ch) != 0xFE0F) + ".png"


def symbol_path(symbol: str) -> str | None:
    """絵柄の画像の場所（assets/visual/ から）。画像がなければ None。"""
    rel = _OWN_ART.get(symbol) or f"emoji/{emoji_file_name(symbol)}"
    return rel if symbol and (ASSET_DIR / rel).exists() else None


def symbol_sprite(symbol: str, size: int) -> Image.Image | None:
    """絵柄の画像。画像がなければ None。"""
    path = symbol_path(symbol)
    return load_sprite(path, (size, size)) if path else None


def draw_skin_mark(
    img: Image.Image,
    skin: object,
    title: str,
    font: FontObj,
    center: tuple[int, int],
    *,
    size: int = 34,
    right_only: bool = False,
) -> None:
    """題字（center が中心）の両脇に、スキンの飾り（title_prefix）を貼る。装備なしなら何もしない。

    right_only は、左端に寄せた題字のとき（左に置く場所がない）。
    """
    sprite = symbol_sprite(str(getattr(skin, "title_prefix", "") or "").strip(), size)
    if sprite is None:
        return
    offset = int(font.getlength(sanitize_text(title)) / 2) + 14
    y = center[1] - size // 2
    if not right_only:
        img.alpha_composite(sprite, (center[0] - offset - size, y))
    img.alpha_composite(sprite, (center[0] + offset, y))
