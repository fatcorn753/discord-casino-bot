"""共通キャンバス描画プリミティブ（質感背景・金枠・金属箔テキスト・スプライト合成）。"""

import io
import math
import random
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from cogs.shared.visual.fonts import FontObj, sanitize_text
from cogs.shared.visual.theme import RGB, RGBA, Palette

ASSET_DIR = Path(__file__).resolve().parents[3] / "assets" / "visual"


@lru_cache(maxsize=192)
def load_sprite(rel_path: str, size: tuple[int, int] | None = None) -> Image.Image:
    """`assets/visual/` から透過 PNG スプライトを読み込みキャッシュする（欠損時は透過プレースホルダ）。"""
    path = ASSET_DIR / rel_path
    if not path.exists():
        w, h = size or (64, 64)
        return Image.new("RGBA", (w, h), (0, 0, 0, 0))
    img = Image.open(path).convert("RGBA")
    if size is not None and img.size != size:
        img = img.resize(size, Image.Resampling.LANCZOS)
    return img


@lru_cache(maxsize=24)
def load_stage(rel_path: str, size: tuple[int, int]) -> Image.Image | None:
    """`assets/visual/` 配下の 3D ステージ／土台を読み込みキャッシュする（欠損時は None）。"""
    path = ASSET_DIR / rel_path
    if not path.exists():
        return None
    img = Image.open(path).convert("RGBA")
    if img.size != size:
        img = img.resize(size, Image.Resampling.LANCZOS)
    return img


def draw_bloom_bar(
    img: Image.Image,
    box: tuple[int, int, int, int],
    rgb: RGB,
    *,
    radius: int = 8,
    glow_radius: int = 12,
) -> None:
    """GaussianBlur によるネオン発光付きの 2.5D LED バーを重ねる。"""
    w, h = img.size
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle(box, radius=radius, fill=(rgb[0], rgb[1], rgb[2], 190))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=glow_radius))
    img.alpha_composite(glow)
    core = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(core)
    cdraw.rounded_rectangle(box, radius=radius, fill=(rgb[0], rgb[1], rgb[2], 245))
    x0, y0, x1, y1 = box
    if x1 - x0 >= 8 and y1 - y0 >= 8:
        bright = (min(255, rgb[0] + 95), min(255, rgb[1] + 95), min(255, rgb[2] + 95), 210)
        cdraw.rounded_rectangle((x0 + 3, y0 + 4, x1 - 3, y1 - 4), radius=max(2, radius - 3), fill=bright)
    img.alpha_composite(core)


@lru_cache(maxsize=32)
def luxury_backdrop(width: int, height: int, center_rgb: RGB, edge_rgb: RGB, grain: int = 7) -> Image.Image:
    """放射状スポットライトと微細グレインノイズを持つベルベット／オブシディアン背景を生成する。"""
    # 低解像度でグラデーションを計算してから滑らかに拡大することで、高速かつバンディングを防ぐ
    sw, sh = max(48, width // 8), max(32, height // 8)
    grad = Image.new("RGB", (sw, sh))
    px = grad.load()
    assert px is not None
    cx, cy = sw * 0.5, sh * 0.42
    max_d = math.hypot(sw * 0.58, sh * 0.64)
    for y in range(sh):
        for x in range(sw):
            t = min(1.0, math.hypot(x - cx, y - cy) / max_d)
            t = t * t * (3.0 - 2.0 * t)
            px[x, y] = (
                int(center_rgb[0] + (edge_rgb[0] - center_rgb[0]) * t),
                int(center_rgb[1] + (edge_rgb[1] - center_rgb[1]) * t),
                int(center_rgb[2] + (edge_rgb[2] - center_rgb[2]) * t),
            )
    base = grad.resize((width, height), Image.Resampling.BICUBIC)
    if grain > 0:
        tile_s = 128
        rng = random.Random(1996)
        noise = Image.new("RGB", (tile_s, tile_s))
        npx = noise.load()
        assert npx is not None
        for y in range(tile_s):
            for x in range(tile_s):
                v = 128 + rng.randint(-grain, grain)
                npx[x, y] = (v, v, v)
        tiled = Image.new("RGB", (width, height))
        for ty in range(0, height, tile_s):
            for tx in range(0, width, tile_s):
                tiled.paste(noise, (tx, ty))
        base = ImageChops.soft_light(base, tiled)
    return base.convert("RGBA")


def paste_alpha(dst: Image.Image, src: Image.Image, pos: tuple[int, int], *, opacity: float = 1.0) -> None:
    """透明度付きスプライトを合成する。opacity < 1.0 の場合はアルファをスケールする。"""
    if opacity >= 0.999:
        dst.alpha_composite(src, pos)
        return
    if opacity <= 0.0:
        return
    layer = src.copy()
    alpha = layer.getchannel("A").point(lambda a: int(a * opacity))
    layer.putalpha(alpha)
    dst.alpha_composite(layer, pos)


def draw_luxury_frame(
    img: Image.Image,
    palette: Palette,
    *,
    margin: int = 16,
    watermark_opacity: float = 0.075,
    corner_size: int = 58,
) -> None:
    """二重真鍮ヘアライン枠・4隅フィリグリー装飾・中央透かし紋章を描画する。"""
    w, h = img.size
    if watermark_opacity > 0:
        wm_s = int(min(w, h) * 0.62)
        crest = load_sprite("crest_teiai.png", (wm_s, wm_s))
        paste_alpha(img, crest, ((w - wm_s) // 2, (h - wm_s) // 2), opacity=watermark_opacity)

    draw = ImageDraw.Draw(img, "RGBA")
    outer = (margin, margin, w - margin - 1, h - margin - 1)
    inner = (margin + 8, margin + 8, w - margin - 9, h - margin - 9)
    draw.rounded_rectangle(outer, radius=18, outline=palette.border, width=2)
    inner_border = (palette.gold[0], palette.gold[1], palette.gold[2], 95)
    draw.rounded_rectangle(inner, radius=13, outline=inner_border, width=1)

    corner = load_sprite("corner_filigree.png", (corner_size, corner_size))
    inset = margin - 2
    img.alpha_composite(corner, (inset, inset))
    img.alpha_composite(corner.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (w - inset - corner_size, inset))
    img.alpha_composite(corner.transpose(Image.Transpose.FLIP_TOP_BOTTOM), (inset, h - inset - corner_size))
    img.alpha_composite(
        corner.transpose(Image.Transpose.ROTATE_180),
        (w - inset - corner_size, h - inset - corner_size),
    )


def draw_gold_text(
    img: Image.Image,
    xy: tuple[int, int],
    text: str,
    font: FontObj,
    *,
    top_rgb: RGB = (255, 244, 200),
    mid_rgb: RGB = (224, 182, 88),
    bot_rgb: RGB = (148, 102, 28),
    anchor: str = "la",
    shadow: bool = True,
) -> float:
    """縦3段グラデーション＋ドロップシャドウの金属箔タイポグラフィを描画する。"""
    safe = sanitize_text(text)
    if not safe:
        return 0.0
    probe = ImageDraw.Draw(img, "RGBA")
    bbox = probe.textbbox(xy, safe, font=font, anchor=anchor)
    tw = max(1, int(bbox[2] - bbox[0]) + 4)
    th = max(1, int(bbox[3] - bbox[1]) + 6)
    x0, y0 = int(bbox[0]) - 2, int(bbox[1]) - 2

    if shadow:
        probe.text((xy[0] + 2, xy[1] + 3), safe, font=font, fill=(0, 0, 0, 175), anchor=anchor)

    mask = Image.new("L", (tw, th), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.text((xy[0] - x0, xy[1] - y0), safe, font=font, fill=255, anchor=anchor)

    grad = Image.new("RGBA", (tw, th))
    gdraw = ImageDraw.Draw(grad)
    mid = max(1, th // 2)
    for y in range(th):
        if y <= mid:
            t = y / float(mid)
            rgb = (
                int(top_rgb[0] + (mid_rgb[0] - top_rgb[0]) * t),
                int(top_rgb[1] + (mid_rgb[1] - top_rgb[1]) * t),
                int(top_rgb[2] + (mid_rgb[2] - top_rgb[2]) * t),
            )
        else:
            t = (y - mid) / float(max(1, th - mid))
            rgb = (
                int(mid_rgb[0] + (bot_rgb[0] - mid_rgb[0]) * t),
                int(mid_rgb[1] + (bot_rgb[1] - mid_rgb[1]) * t),
                int(mid_rgb[2] + (bot_rgb[2] - mid_rgb[2]) * t),
            )
        gdraw.line([(0, y), (tw, y)], fill=(rgb[0], rgb[1], rgb[2], 255))
    grad.putalpha(mask)
    img.alpha_composite(grad, (x0, y0))
    return float(probe.textlength(safe, font=font))


def _opaque_blend(color: RGB | RGBA, base: RGB = (18, 16, 18)) -> RGBA:
    """Pillow の RGBA ImageDraw 上書き透過を避け、暗い下地に合成済みの不透明 RGBA へ変換する。"""
    if len(color) == 3:
        return (color[0], color[1], color[2], 255)
    a = color[3] / 255.0
    if a >= 0.96:
        return (color[0], color[1], color[2], 255)
    return (
        int(base[0] + (color[0] - base[0]) * a),
        int(base[1] + (color[1] - base[1]) * a),
        int(base[2] + (color[2] - base[2]) * a),
        255,
    )


def draw_panel(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    fill: RGBA,
    outline: RGBA,
    radius: int = 12,
    width: int = 1,
) -> None:
    """多段影・上端ハイライト・下端インセット影を備えた 2.5D ベベル情報パネルを描く。"""
    x0, y0, x1, y1 = box
    draw.rounded_rectangle((x0 + 1, y0 + 5, x1 + 1, y1 + 5), radius=radius, fill=(4, 4, 5, 255))
    draw.rounded_rectangle((x0, y0 + 3, x1, y1 + 3), radius=radius, fill=(8, 7, 9, 255))
    body = _opaque_blend(fill)
    ol = _opaque_blend(outline)
    draw.rounded_rectangle(box, radius=radius, fill=body, outline=ol, width=width)
    if x1 - x0 > 24 and y1 - y0 > 16:
        hi = (min(255, body[0] + 34), min(255, body[1] + 30), min(255, body[2] + 24), 255)
        lo = (max(0, body[0] - 12), max(0, body[1] - 12), max(0, body[2] - 12), 255)
        draw.line([(x0 + radius, y0 + width), (x1 - radius, y0 + width)], fill=hi, width=1)
        draw.line([(x0 + radius, y1 - width), (x1 - radius, y1 - width)], fill=lo, width=1)


def draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: FontObj,
    *,
    bg: RGB | RGBA,
    fg: RGB | RGBA,
    outline: RGB | RGBA | None = None,
    pad_x: int = 12,
    pad_y: int = 4,
) -> int:
    """影と上端リムハイライトを備えた 2.5D 角丸バッジ（ピル）を描画して右端 X 座標を返す。"""
    safe = sanitize_text(text)
    tw = draw.textlength(safe, font=font)
    bbox = draw.textbbox((0, 0), safe, font=font)
    th = max(12, int(bbox[3] - bbox[1]))
    w = int(tw + pad_x * 2)
    h = th + pad_y * 2 + 2
    fill_c = _opaque_blend(bg)
    ol = _opaque_blend(outline) if outline is not None else None
    draw.rounded_rectangle((x, y + 2, x + w, y + h + 2), radius=h // 2, fill=(6, 5, 6, 255))
    draw.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=fill_c, outline=ol, width=1)
    if w > h + 8:
        hi = (min(255, fill_c[0] + 32), min(255, fill_c[1] + 28), min(255, fill_c[2] + 22), 255)
        draw.line([(x + h // 2, y + 1), (x + w - h // 2, y + 1)], fill=hi, width=1)
    draw.text((x + w // 2, y + h // 2), safe, font=font, fill=_opaque_blend(fg), anchor="mm")
    return x + w


def draw_divider(draw: ImageDraw.ImageDraw, x0: int, x1: int, y: int, color: RGBA, *, diamond: bool = True) -> None:
    """中央に小さなダイヤ飾りを備えた水平セパレータを描く。"""
    if not diamond or x1 - x0 < 80:
        draw.line([(x0, y), (x1, y)], fill=color, width=1)
        return
    mid = (x0 + x1) // 2
    draw.line([(x0, y), (mid - 12, y)], fill=color, width=1)
    draw.line([(mid + 12, y), (x1, y)], fill=color, width=1)
    draw.polygon([(mid, y - 5), (mid + 6, y), (mid, y + 5), (mid - 6, y)], fill=color)


def draw_chip_stack(
    img: Image.Image, center: tuple[int, int], count: int, *, sprite: str = "chip_gold.png", size: int = 38
) -> None:
    """3D チップ優先で、接地影付きの立体チップ山を描画する。"""
    stem = Path(sprite).stem
    rel_3d = f"3d/{stem}_3d.png"
    use_3d = (ASSET_DIR / rel_3d).exists()
    draw_size = int(size * 1.16) if use_3d else size
    chip = load_sprite(rel_3d if use_3d else sprite, (draw_size, draw_size))
    n = max(1, min(count, 6))
    cx, cy = center
    shadow = Image.new("RGBA", (draw_size + 16, int(draw_size * 0.72) + 12), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse(
        (8, 6, shadow.width - 8, shadow.height - 6),
        fill=(0, 0, 0, 145),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=4))
    img.alpha_composite(shadow, (cx - shadow.width // 2 + 3, cy - shadow.height // 2 + 12))
    step_y = 6 if use_3d else 5
    for i in range(n):
        img.alpha_composite(chip, (cx - draw_size // 2, cy - draw_size // 2 - i * step_y))


def draw_diagonal_stripes(img: Image.Image, color: RGBA, *, step: int = 32, width: int = 10) -> None:
    """警告帯や差押状態を示す薄い斜線パターンを全面に重ねる。"""
    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for x in range(-h, w + h, step):
        odraw.line([(x, 0), (x - h, h)], fill=color, width=width)
    img.alpha_composite(overlay)


def encode_png(img: Image.Image) -> bytes:
    """画像を高速・軽量な RGB PNG バイト列へ変換する。"""
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


def encode_jpeg(img: Image.Image, *, quality: int = 90) -> bytes:
    """画像を色滲みのない高品質 JPEG 4:4:4（subsampling=0）バイト列へ変換する。"""
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, subsampling=0, optimize=True)
    return buf.getvalue()


def _resize_for_delivery(img: Image.Image, max_width: int) -> Image.Image:
    rgb = img.convert("RGB")
    if rgb.width <= max_width:
        return rgb
    new_h = round(rgb.height * max_width / rgb.width)
    return rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)


def encode_webp(img: Image.Image, *, max_width: int = 800, quality: int = 84, method: int = 2) -> bytes:
    """画像を Discord 配信向けの軽量 WebP（既定最大幅 800px）バイト列へ変換する。"""
    buf = io.BytesIO()
    _resize_for_delivery(img, max_width).save(buf, format="WEBP", quality=quality, method=method)
    return buf.getvalue()


def encode_animated_webp(
    frames: Sequence[Image.Image],
    *,
    duration_ms: int | Sequence[int] = 85,
    loop: int = 0,
    max_width: int = 800,
    quality: int = 80,
    method: int = 2,
) -> bytes:
    """複数フレームを軽量 Animated WebP バイト列へ変換する。"""
    resized = [_resize_for_delivery(frame, max_width) for frame in frames]
    duration: int | list[int] = list(duration_ms) if isinstance(duration_ms, Sequence) else duration_ms
    buf = io.BytesIO()
    resized[0].save(
        buf,
        format="WEBP",
        save_all=True,
        append_images=resized[1:],
        duration=duration,
        loop=loop,
        quality=quality,
        method=method,
        minimize_size=False,
    )
    return buf.getvalue()


def _warm_webp() -> None:
    """初回エンコード時の libwebp 初期化遅延（数百 ms）をモジュール読込時に吸収する。"""
    try:
        buf = io.BytesIO()
        Image.new("RGB", (16, 16)).save(buf, format="WEBP", quality=80, method=2)
    except Exception:
        pass


_warm_webp()
