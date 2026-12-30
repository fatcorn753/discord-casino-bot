"""フォントキャッシュと文字幅計測・豆腐（□）防止サニタイズ。"""

from functools import lru_cache
from pathlib import Path

from PIL import ImageDraw, ImageFont

_FONT_DIR = Path(__file__).resolve().parents[3] / "assets" / "fonts"
FontObj = ImageFont.FreeTypeFont | ImageFont.ImageFont


def _load_ttf(filename: str, size: int, fallback: str | None = None) -> FontObj:
    path = _FONT_DIR / filename
    if path.exists():
        return ImageFont.truetype(str(path), size)
    if fallback:
        fb = _FONT_DIR / fallback
        if fb.exists():
            return ImageFont.truetype(str(fb), size)
    return ImageFont.load_default()


@lru_cache(maxsize=64)
def mincho(size: int) -> FontObj:
    """見出し・役名・帝愛ロゴ向けの重厚な明朝体（Zen Old Mincho Bold）。"""
    return _load_ttf("ZenOldMincho-Bold.ttf", size, fallback="MPLUS1p-Bold.ttf")


@lru_cache(maxsize=64)
def sans(size: int, *, bold: bool = False) -> FontObj:
    """UI ラベル・金額・統計数値向けの視認性の高いゴシック体（M PLUS 1p）。"""
    filename = "MPLUS1p-Bold.ttf" if bold else "MPLUS1p-Regular.ttf"
    return _load_ttf(filename, size)


def _is_emoji_or_control(ch: str) -> bool:
    code = ord(ch)
    if code in (0x200D, 0x20E3, 0xFE0E, 0xFE0F):
        return True
    if 0x1F000 <= code <= 0x1FAFF:
        return True
    if 0x2600 <= code <= 0x27BF:
        return True
    if 0x2300 <= code <= 0x23FF:
        return True
    if 0x2B00 <= code <= 0x2BFF:
        return True
    return code in (0x00A9, 0x00AE, 0x2122)


def sanitize_text(text: str) -> str:
    """Pillow の日本語フォントで豆腐（□）になりやすい絵文字・異体字セレクタを除去する。"""
    cleaned = "".join(ch for ch in text if not _is_emoji_or_control(ch))
    return " ".join(cleaned.split())


def truncate_text(draw: ImageDraw.ImageDraw, text: str, font: FontObj, max_width: float) -> str:
    """ピクセル幅が max_width を超える場合に末尾を `…` で省略する。"""
    safe = sanitize_text(text)
    if not safe:
        return ""
    if draw.textlength(safe, font=font) <= max_width:
        return safe
    ell = "…"
    budget = max(0.0, max_width - draw.textlength(ell, font=font))
    out: list[str] = []
    for ch in safe:
        cand = "".join(out) + ch
        if draw.textlength(cand, font=font) > budget:
            break
        out.append(ch)
    return "".join(out) + ell
