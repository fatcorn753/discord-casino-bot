"""立体サイコロ描画（2x スーパーサンプリング・素材別スキン対応・日本の1の目は深紅）。"""

from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw

from cogs.shared.visual.canvas import load_sprite
from cogs.shared.visual.theme import RGBA

_DICE_3D_DIR = Path(__file__).resolve().parents[3] / "assets" / "visual" / "3d"

_MATERIALS: dict[str, tuple[RGBA, RGBA, RGBA, RGBA, RGBA]] = {
    # (body, bevel, highlight, pip, one_pip)
    "ivory": ((248, 240, 222, 255), (206, 190, 158, 255), (255, 255, 250, 150), (28, 24, 22, 255), (192, 24, 42, 255)),
    "gold": ((236, 190, 78, 255), (156, 108, 24, 255), (255, 248, 200, 165), (56, 36, 10, 255), (168, 22, 34, 255)),
    "ruby": ((178, 32, 54, 242), (96, 12, 26, 255), (255, 190, 202, 130), (252, 244, 232, 255), (255, 226, 122, 255)),
    "obsidian": ((36, 38, 46, 255), (188, 154, 82, 255), (180, 190, 210, 75), (232, 194, 102, 255), (228, 62, 82, 255)),
    "frost": ((214, 234, 248, 255), (144, 180, 210, 255), (255, 255, 255, 185), (30, 58, 92, 255), (200, 38, 56, 255)),
}

_PIPS: dict[int, tuple[tuple[float, float], ...]] = {
    1: ((0.5, 0.5),),
    2: ((0.27, 0.27), (0.73, 0.73)),
    3: ((0.27, 0.27), (0.5, 0.5), (0.73, 0.73)),
    4: ((0.27, 0.27), (0.73, 0.27), (0.27, 0.73), (0.73, 0.73)),
    5: ((0.27, 0.27), (0.73, 0.27), (0.5, 0.5), (0.27, 0.73), (0.73, 0.73)),
    6: ((0.27, 0.23), (0.73, 0.23), (0.27, 0.5), (0.73, 0.5), (0.27, 0.77), (0.73, 0.77)),
}


def dice_material_for_skin(skin_id: str | None) -> str:
    """チンチロのスキン ID からサイコロ素材キーを返す。"""
    if skin_id == "skin_gold_dice":
        return "gold"
    if skin_id == "skin_glass_dice":
        return "ruby"
    if skin_id == "skin_kuro":
        return "obsidian"
    if skin_id and skin_id.startswith("season_xmas_"):
        return "frost"
    return "ivory"


@lru_cache(maxsize=64)
def render_die(face: int, *, material: str = "ivory", size: int = 72) -> Image.Image:
    """Blender PBR 3D サイコロ PNG を優先ロードし、未生成時のみ 2x スーパーサンプリングへフォールバックする。"""
    clamped = max(1, min(6, int(face)))
    mat = material if material in _MATERIALS else "ivory"
    rel_3d = f"3d/dice_{mat}_{clamped}.png"
    if (_DICE_3D_DIR / f"dice_{mat}_{clamped}.png").exists():
        return load_sprite(rel_3d, (size, size))

    s = size * 2
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    body, bevel, hi, pip_col, one_col = _MATERIALS[mat]
    rad = int(s * 0.2)
    draw.rounded_rectangle((4, 8, s - 5, s - 3), radius=rad, fill=(0, 0, 0, 120))
    draw.rounded_rectangle((4, 4, s - 5, s - 7), radius=rad, fill=body, outline=bevel, width=6)
    draw.rounded_rectangle((12, 12, s - 13, s - 15), radius=max(8, rad - 8), outline=hi, width=3)
    glare = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(glare).rounded_rectangle(
        (16, 16, s // 2 + 16, s // 3 + 6), radius=max(6, rad - 10), fill=(255, 255, 255, 48)
    )
    img.alpha_composite(glare)

    pip_r = int(s * (0.145 if clamped == 1 else 0.088))
    color = one_col if clamped == 1 else pip_col
    for fx, fy in _PIPS[clamped]:
        cx = int(4 + (s - 9) * fx)
        cy = int(4 + (s - 11) * fy)
        draw.ellipse((cx - pip_r, cy - pip_r + 2, cx + pip_r, cy + pip_r + 2), fill=(0, 0, 0, 70))
        draw.ellipse((cx - pip_r, cy - pip_r, cx + pip_r, cy + pip_r), fill=color)
    return img.resize((size, size), Image.Resampling.LANCZOS)
