#!/usr/bin/env python3
"""帝愛・地下カジノ ロビー用 16:10 ノワール・サムネイルを Blender Cycles / Pillow で生成する。

使い方:
    uv run --locked python scripts/build_lobby_thumbnails.py --prep-textures
    /Applications/Blender.app/Contents/MacOS/Blender --background --python scripts/build_lobby_thumbnails.py
    # 特定シーンのみ再レンダリング:
    /Applications/Blender.app/Contents/MacOS/Blender --background --python scripts/build_lobby_thumbnails.py -- --only slot,ecard
    uv run --locked python scripts/build_lobby_thumbnails.py --finalize
"""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
VISUAL = ROOT / "assets" / "visual"
FONTS = ROOT / "assets" / "fonts"
OUT = VISUAL / "lobby"
TEX_DIR = Path("/tmp/teiai_lobby_tex")
RAW_DIR = Path("/tmp/teiai_lobby_raw")

ROULETTE_ART = Path(
    "/Users/ishpctrin/Library/Application Support/orca/agy-sessions/"
    "c1e1f2c1be41751ab802e35b3db81cbb/brain/6d705dd4-e77c-4dc7-95ed-9937393192cf/"
    "underground_roulette_wheel_1798669264941.jpg"
)
KUROFUDA_ART = VISUAL / "kurofuda" / "card_10.jpg"

RENDER_SCENES: tuple[str, ...] = (
    "blackjack",
    "slot",
    "chinchiro",
    "pachinko",
    "poker",
    "ecard",
    "chinchiro_table",
    "manhunt",
    "balance",
)

ALL_SCENES: tuple[str, ...] = (
    "blackjack",
    "roulette",
    "slot",
    "chinchiro",
    "pachinko",
    "poker",
    "ecard",
    "kurofuda",
    "chinchiro_table",
    "manhunt",
    "balance",
)

# Standard right-handed die pips (opposite faces sum to 7)
PIPS: dict[int, tuple[tuple[float, float], ...]] = {
    1: ((0.0, 0.0),),
    2: ((-0.33, 0.33), (0.33, -0.33)),
    3: ((-0.33, 0.33), (0.0, 0.0), (0.33, -0.33)),
    4: ((-0.33, 0.33), (0.33, 0.33), (-0.33, -0.33), (0.33, -0.33)),
    5: ((-0.33, 0.33), (0.33, 0.33), (0.0, 0.0), (-0.33, -0.33), (0.33, -0.33)),
    6: ((-0.33, 0.35), (0.33, 0.35), (-0.33, 0.0), (0.33, 0.0), (-0.33, -0.35), (0.33, -0.35)),
}


def _prep_textures() -> None:
    """Pillow で高解像度 UV テクスチャを生成し、既存アート2種も 640×400 へ書き出す。"""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

    TEX_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    font_mincho = str(FONTS / "ZenOldMincho-Bold.ttf")
    font_sans = str(FONTS / "MPLUS1p-Bold.ttf")

    def f_mincho(size: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(font_mincho, size)

    def f_sans(size: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(font_sans, size)

    def paste_centered(base: Image.Image, overlay: Image.Image, cx: int, cy: int, max_w: int, max_h: int) -> None:
        ov = overlay.convert("RGBA")
        bbox = ov.getbbox()
        if bbox is not None:
            ov = ov.crop(bbox)
        ov.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        base.alpha_composite(ov, (cx - ov.width // 2, cy - ov.height // 2))

    # --- 1. Luxury Playing Cards (512x720) ---
    suits = {
        "S": (VISUAL / "suit_spade.png", (218, 178, 92, 255)),
        "D": (VISUAL / "suit_diamond.png", (196, 46, 58, 255)),
    }
    crown_img = Image.open(VISUAL / "crown_gold.png").convert("RGBA")
    filigree_img = Image.open(VISUAL / "corner_filigree.png").convert("RGBA")

    def build_card(rank: str, suit_code: str, out_name: str, *, dark: bool = True) -> None:
        w, h = 512, 720
        bg_c = (18, 16, 19, 255) if dark else (240, 232, 212, 255)
        img = Image.new("RGBA", (w, h), bg_c)
        dr = ImageDraw.Draw(img)
        # Subtle radial highlight
        glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gdr = ImageDraw.Draw(glow)
        g_col = (110, 82, 34, 68) if dark else (255, 250, 232, 85)
        gdr.ellipse((46, 110, w - 46, h - 110), fill=g_col)
        img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(58)))

        border_col = (214, 170, 78, 255)
        inner_col = (145, 108, 42, 210) if dark else (72, 54, 24, 200)
        dr.rounded_rectangle((12, 12, w - 12, h - 12), radius=28, outline=border_col, width=7)
        dr.rounded_rectangle((28, 28, w - 28, h - 28), radius=20, outline=inner_col, width=3)

        # Corner filigree accents
        for fx, fy, flip_x, flip_y in (
            (32, 32, False, False),
            (w - 32, 32, True, False),
            (32, h - 32, False, True),
            (w - 32, h - 32, True, True),
        ):
            fi = filigree_img.copy()
            fi.thumbnail((84, 84), Image.Resampling.LANCZOS)
            if flip_x:
                fi = fi.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            if flip_y:
                fi = fi.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            px = fx - fi.width if flip_x else fx
            py = fy - fi.height if flip_y else fy
            img.alpha_composite(fi, (px, py))

        suit_path, ink = suits[suit_code]
        suit_src = Image.open(suit_path).convert("RGBA")
        # Tint spade to rich gold on dark cards
        if dark and suit_code == "S":
            alpha = suit_src.getchannel("A")
            gold_layer = Image.new("RGBA", suit_src.size, (228, 186, 94, 255))
            gold_layer.putalpha(alpha)
            suit_src = gold_layer
        elif not dark and suit_code == "S":
            alpha = suit_src.getchannel("A")
            dark_layer = Image.new("RGBA", suit_src.size, (26, 22, 24, 255))
            dark_layer.putalpha(alpha)
            suit_src = dark_layer
            ink = (26, 22, 24, 255)

        rf = f_mincho(92 if len(rank) == 1 else 76)
        dr.text((78, 92), rank, font=rf, fill=ink, anchor="mm")
        paste_centered(img, suit_src, 78, 178, 56, 56)

        # Bottom rotated corner
        corner = Image.new("RGBA", (140, 210), (0, 0, 0, 0))
        cdr = ImageDraw.Draw(corner)
        cdr.text((70, 56), rank, font=rf, fill=ink, anchor="mm")
        paste_centered(corner, suit_src, 70, 142, 56, 56)
        img.alpha_composite(corner.rotate(180), (w - 148, h - 226))

        # Hero center emblem
        if rank in ("K", "Q", "J"):
            dr.ellipse((118, 206, w - 118, h - 206), outline=border_col, width=4)
            paste_centered(img, crown_img, w // 2, h // 2 - 42, 210, 170)
            paste_centered(img, suit_src, w // 2, h // 2 + 78, 128, 128)
        elif rank == "A":
            dr.ellipse((110, 198, w - 110, h - 198), outline=border_col, width=4)
            paste_centered(img, suit_src, w // 2, h // 2, 260, 260)
        else:
            dr.ellipse((128, 218, w - 128, h - 218), outline=inner_col, width=3)
            paste_centered(img, suit_src, w // 2, h // 2 - 58, 118, 118)
            paste_centered(img, suit_src, w // 2, h // 2 + 66, 118, 118)

        img.convert("RGB").save(TEX_DIR / out_name, format="PNG")

    build_card("A", "S", "card_AS.png", dark=True)
    build_card("K", "D", "card_KD.png", dark=False)
    build_card("K", "S", "card_KS.png", dark=True)
    build_card("Q", "S", "card_QS.png", dark=True)
    build_card("J", "S", "card_JS.png", dark=True)
    build_card("10", "S", "card_10S.png", dark=True)

    # --- 2. Slot Reel Strips (512x1536, 3 stacked icons: top / center 7 / bottom) ---
    slot_dir = VISUAL / "slot_icons"

    def build_slot_strip(names: tuple[str, str, str], out_name: str) -> None:
        w, h = 512, 1536
        cell_h = h // 3
        strip = Image.new("RGBA", (w, h), (236, 224, 196, 255))
        dr = ImageDraw.Draw(strip)
        for idx, nm in enumerate(names):
            y0 = idx * cell_h
            # Warm antique ivory shading with top/bottom depth band
            if idx == 1:
                band = Image.new("RGBA", (w, cell_h), (248, 232, 186, 255))
                g = Image.new("RGBA", (w, cell_h), (0, 0, 0, 0))
                ImageDraw.Draw(g).ellipse((54, 48, w - 54, cell_h - 48), fill=(255, 200, 74, 130))
                band.alpha_composite(g.filter(ImageFilter.GaussianBlur(42)))
                strip.alpha_composite(band, (0, y0))
            icon = Image.open(slot_dir / f"{nm}.png").convert("RGBA")
            if nm == "seven":
                paste_centered(strip, icon, w // 2, y0 + cell_h // 2, 410, 420)
            else:
                paste_centered(strip, icon, w // 2, y0 + cell_h // 2, 300, 300)
            dr.rectangle((0, y0, w, y0 + 10), fill=(166, 126, 48, 255))
            dr.rectangle((0, y0 + cell_h - 10, w, y0 + cell_h), fill=(166, 126, 48, 255))
        strip.convert("RGB").save(TEX_DIR / out_name, format="PNG")

    build_slot_strip(("diamond", "seven", "bell"), "slot_strip_a.png")
    build_slot_strip(("cherry", "seven", "diamond"), "slot_strip_b.png")
    build_slot_strip(("bell", "seven", "grape"), "slot_strip_c.png")

    # --- 3. Pachinko Numa Center Display (512x384) ---
    lcd = Image.new("RGBA", (512, 384), (4, 14, 12, 255))
    ldr = ImageDraw.Draw(lcd)
    rad = Image.new("RGBA", (512, 384), (0, 0, 0, 0))
    rdr = ImageDraw.Draw(rad)
    rdr.ellipse((46, 18, 466, 366), fill=(16, 168, 118, 120))
    rdr.ellipse((128, 78, 384, 306), fill=(240, 184, 62, 135))
    lcd.alpha_composite(rad.filter(ImageFilter.GaussianBlur(38)))
    ldr.ellipse((34, 18, 478, 366), outline=(52, 211, 153, 210), width=5)
    ldr.ellipse((62, 42, 450, 342), outline=(232, 190, 82, 190), width=4)
    # Glowing "7 7 7" & seal "沼"
    f_seven = f_mincho(168)
    for tx in (118, 256, 394):
        ldr.text((tx, 200), "7", font=f_seven, fill=(255, 224, 112, 255), anchor="mm")
    ldr.rounded_rectangle((208, 48, 304, 104), radius=10, fill=(142, 18, 30, 240), outline=(238, 192, 92, 255), width=3)
    ldr.text((256, 76), "沼", font=f_mincho(38), fill=(255, 232, 158, 255), anchor="mm")
    lcd.convert("RGB").save(TEX_DIR / "pachinko_numa_lcd.png", format="PNG")

    # --- 4. Perica 10,000 Banknote Texture (640x320) ---
    crest = Image.open(VISUAL / "crest_teiai.png").convert("RGBA")
    note = Image.new("RGBA", (640, 320), (34, 32, 24, 255))
    ndr = ImageDraw.Draw(note)
    nglow = Image.new("RGBA", (640, 320), (0, 0, 0, 0))
    ImageDraw.Draw(nglow).ellipse((90, 36, 550, 284), fill=(116, 98, 52, 92))
    note.alpha_composite(nglow.filter(ImageFilter.GaussianBlur(36)))
    ndr.rectangle((12, 12, 628, 308), outline=(196, 162, 82, 255), width=6)
    ndr.rectangle((26, 26, 614, 294), outline=(138, 114, 58, 210), width=2)
    paste_centered(note, crest, 150, 160, 180, 180)
    ndr.text((406, 132), "壱萬", font=f_mincho(92), fill=(228, 194, 108, 255), anchor="mm")
    ndr.text((406, 218), "ペリカ", font=f_mincho(48), fill=(208, 174, 96, 240), anchor="mm")
    ndr.text((64, 54), "10000", font=f_sans(30), fill=(220, 186, 102, 230), anchor="lm")
    ndr.text((576, 266), "10000", font=f_sans(30), fill=(220, 186, 102, 230), anchor="rm")
    note.convert("RGB").save(TEX_DIR / "perica_bill.png", format="PNG")

    # --- 5. Teiai Black Card Face Overlay (1024x640 RGBA) ---
    bc = Image.new("RGBA", (1024, 640), (14, 15, 19, 255))
    bdr = ImageDraw.Draw(bc)
    bglow = Image.new("RGBA", (1024, 640), (0, 0, 0, 0))
    ImageDraw.Draw(bglow).polygon(((0, 0), (540, 0), (260, 640), (0, 640)), fill=(86, 92, 112, 48))
    ImageDraw.Draw(bglow).polygon(((640, 0), (920, 0), (620, 640), (420, 640)), fill=(168, 132, 60, 34))
    bc.alpha_composite(bglow.filter(ImageFilter.GaussianBlur(42)))
    # Brushed hairline streaks
    rng = random.Random(7)
    for y in range(0, 640, 3):
        a = rng.randint(6, 20)
        bdr.line((0, y, 1024, y), fill=(210, 215, 228, a), width=1)
    # Refined gold border frame
    bdr.rounded_rectangle((22, 22, 1002, 618), radius=34, outline=(218, 178, 86, 240), width=4)
    bdr.rounded_rectangle((36, 36, 988, 604), radius=26, outline=(146, 114, 48, 170), width=2)
    # Crest right-side & subtle lettering (left-middle kept clear for 3D gold EMV chip!)
    paste_centered(bc, crest, 748, 300, 310, 310)
    bdr.text((88, 96), "TEIAI FINANCE", font=f_sans(36), fill=(232, 194, 104, 245), anchor="lm")
    bdr.text((88, 138), "BLACK MEMBER", font=f_sans(21), fill=(184, 152, 86, 210), anchor="lm")
    bdr.text((88, 524), "VIP  UNDERGROUND  CASINO", font=f_sans(22), fill=(198, 166, 92, 215), anchor="lm")
    bdr.text((936, 524), "EXCLUSIVE", font=f_sans(20), fill=(164, 138, 78, 190), anchor="rm")
    bc.convert("RGB").save(TEX_DIR / "blackcard_face.png", format="PNG")

    # --- 6. Export Nano Banana Roulette & Kurofuda directly into assets/visual/lobby/ ---
    if ROULETTE_ART.exists():
        r_img = Image.open(ROULETTE_ART).convert("RGB")
        r_out = ImageOps.fit(r_img, (640, 400), method=Image.Resampling.LANCZOS)
        r_out.save(OUT / "thumb_roulette.jpg", format="JPEG", quality=88, subsampling=0, optimize=True)
        print(f"Exported thumb_roulette.jpg ({(OUT / 'thumb_roulette.jpg').stat().st_size // 1024} KB)")

    if KUROFUDA_ART.exists():
        k_img = Image.open(KUROFUDA_ART).convert("RGB")
        k_out = ImageOps.fit(k_img, (640, 400), method=Image.Resampling.LANCZOS, centering=(0.5, 0.28))
        k_out.save(OUT / "thumb_kurofuda.jpg", format="JPEG", quality=88, subsampling=0, optimize=True)
        print(f"Exported thumb_kurofuda.jpg ({(OUT / 'thumb_kurofuda.jpg').stat().st_size // 1024} KB)")

    print(f"Prepared textures in {TEX_DIR}")


def _finalize_outputs() -> None:
    """Blender 出力 960×600 PNG を 640×400 JPEG 4:4:4 へ仕上げてサイズ一覧を表示する。"""
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

    OUT.mkdir(parents=True, exist_ok=True)
    for name in RENDER_SCENES:
        src = RAW_DIR / f"thumb_{name}.png"
        if not src.exists():
            print(f"MISSING raw render: {src}")
            continue
        img = Image.open(src).convert("RGB")
        img = img.resize((640, 400), Image.Resampling.LANCZOS)
        img = ImageEnhance.Contrast(img).enhance(1.06)
        img = ImageEnhance.Sharpness(img).enhance(1.08)

        # Soft subterranean edge vignette
        vig = Image.new("L", (640, 400), 255)
        vdr = ImageDraw.Draw(vig)
        vdr.ellipse((-70, -56, 710, 456), fill=255)
        vdr.rectangle((0, 0, 640, 400), outline=110, width=26)
        vig = vig.filter(ImageFilter.GaussianBlur(46))
        dark = Image.new("RGB", (640, 400), (8, 7, 9))
        img = Image.composite(img, dark, vig)

        dst = OUT / f"thumb_{name}.jpg"
        img.save(dst, format="JPEG", quality=88, subsampling=0, optimize=True)

    total = 0
    for name in ALL_SCENES:
        p = OUT / f"thumb_{name}.jpg"
        if not p.exists():
            print(f"  MISSING {p.name}")
            continue
        with Image.open(p) as im:
            sz = p.stat().st_size
            total += sz
            print(f"  {p.name:28s} {im.size[0]}x{im.size[1]}  {sz / 1024:5.1f} KB")
    print(f"Total assets/visual/lobby size: {total / 1024:.1f} KB")


def _run_blender() -> None:
    import bmesh
    import bpy
    from mathutils import Vector

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    argv = sys.argv
    extra = argv[argv.index("--") + 1 :] if "--" in argv else []
    only = set(extra[extra.index("--only") + 1].split(",")) if "--only" in extra else None

    def clear_scene(*, exposure: float = 0.0) -> Any:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        scene = bpy.context.scene
        scene.render.engine = "CYCLES"
        prefs = bpy.context.preferences.addons["cycles"].preferences
        try:
            prefs.compute_device_type = "METAL"
            prefs.get_devices()
            metal = [d for d in prefs.devices if d.type == "METAL"]
            if metal:
                for d in prefs.devices:
                    d.use = d.type == "METAL"
                scene.cycles.device = "GPU"
            else:
                scene.cycles.device = "CPU"
        except Exception:
            scene.cycles.device = "CPU"
        scene.cycles.use_denoising = True
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
        scene.cycles.max_bounces = 8
        scene.cycles.diffuse_bounces = 3
        scene.cycles.glossy_bounces = 4
        scene.cycles.transmission_bounces = 6
        scene.cycles.transparent_max_bounces = 6
        scene.view_settings.view_transform = "AgX"
        try:
            scene.view_settings.look = "AgX - Medium High Contrast"
        except TypeError:
            scene.view_settings.look = "None"
        scene.view_settings.exposure = exposure
        world = bpy.data.worlds.new("TeiaiNoir")
        scene.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg is not None:
            bg.inputs["Color"].default_value = (0.012, 0.010, 0.012, 1.0)
            bg.inputs["Strength"].default_value = 0.16
        scene.render.resolution_x = 960
        scene.render.resolution_y = 600
        scene.render.resolution_percentage = 100
        scene.render.film_transparent = False
        scene.cycles.samples = 72
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGB"
        scene.render.image_settings.compression = 6
        return scene

    def look_at(obj: Any, target: tuple[float, float, float]) -> None:
        direction = Vector(target) - obj.location
        obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    def add_cam(
        scene: Any,
        loc: tuple[float, float, float],
        target: tuple[float, float, float],
        *,
        lens: float = 48.0,
        fstop: float | None = None,
    ) -> Any:
        cam_data = bpy.data.cameras.new("Cam")
        cam_data.type = "PERSP"
        cam_data.lens = lens
        if fstop is not None:
            cam_data.dof.use_dof = True
            cam_data.dof.focus_distance = (Vector(target) - Vector(loc)).length
            cam_data.dof.aperture_fstop = fstop
        cam_obj = bpy.data.objects.new("Cam", cam_data)
        scene.collection.objects.link(cam_obj)
        cam_obj.location = loc
        look_at(cam_obj, target)
        scene.camera = cam_obj
        return cam_obj

    def add_area(
        scene: Any,
        name: str,
        loc: tuple[float, float, float],
        target: tuple[float, float, float],
        *,
        energy: float,
        color: tuple[float, float, float],
        size: float,
        size_y: float | None = None,
    ) -> Any:
        ld = bpy.data.lights.new(name, type="AREA")
        ld.energy = energy
        ld.color = color
        if size_y is not None:
            ld.shape = "RECTANGLE"
            ld.size = size
            ld.size_y = size_y
        else:
            ld.shape = "DISK"
            ld.size = size
        lo = bpy.data.objects.new(name, ld)
        scene.collection.objects.link(lo)
        lo.location = loc
        look_at(lo, target)
        return lo

    def add_spot(
        scene: Any,
        name: str,
        loc: tuple[float, float, float],
        target: tuple[float, float, float],
        *,
        energy: float,
        color: tuple[float, float, float],
        spot_size_deg: float = 46.0,
        blend: float = 0.48,
        radius: float = 0.45,
    ) -> Any:
        ld = bpy.data.lights.new(name, type="SPOT")
        ld.energy = energy
        ld.color = color
        ld.spot_size = math.radians(spot_size_deg)
        ld.spot_blend = blend
        ld.shadow_soft_size = radius
        lo = bpy.data.objects.new(name, ld)
        scene.collection.objects.link(lo)
        lo.location = loc
        look_at(lo, target)
        return lo

    def make_mat(
        name: str,
        color: tuple[float, float, float],
        *,
        metallic: float = 0.0,
        roughness: float = 0.35,
        coat: float = 0.0,
        coat_roughness: float = 0.08,
        transmission: float = 0.0,
        ior: float = 1.48,
        bump_scale: float = 0.0,
        bump_strength: float = 0.0,
        aniso_stretch: tuple[float, float, float] | None = None,
        emission: tuple[float, float, float] | None = None,
        emission_strength: float = 0.0,
    ) -> Any:
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        nt = mat.node_tree
        bsdf = nt.nodes["Principled BSDF"]
        bsdf.inputs["Base Color"].default_value = (*color, 1.0)
        bsdf.inputs["Metallic"].default_value = metallic
        bsdf.inputs["Roughness"].default_value = roughness
        bsdf.inputs["IOR"].default_value = ior
        bsdf.inputs["Coat Weight"].default_value = coat
        bsdf.inputs["Coat Roughness"].default_value = coat_roughness
        bsdf.inputs["Transmission Weight"].default_value = transmission
        if emission is not None and emission_strength > 0:
            bsdf.inputs["Emission Color"].default_value = (*emission, 1.0)
            bsdf.inputs["Emission Strength"].default_value = emission_strength
        if bump_scale > 0 and bump_strength > 0:
            tc = nt.nodes.new("ShaderNodeTexCoord")
            mp = nt.nodes.new("ShaderNodeMapping")
            if aniso_stretch is not None:
                mp.inputs["Scale"].default_value = aniso_stretch
            noise = nt.nodes.new("ShaderNodeTexNoise")
            noise.inputs["Scale"].default_value = bump_scale
            noise.inputs["Detail"].default_value = 8.0
            noise.inputs["Roughness"].default_value = 0.65
            bump = nt.nodes.new("ShaderNodeBump")
            bump.inputs["Strength"].default_value = bump_strength
            bump.inputs["Distance"].default_value = 0.015
            nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])
            nt.links.new(mp.outputs["Vector"], noise.inputs["Vector"])
            nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
            nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
        return mat

    def make_tex_mat(
        name: str,
        image_path: Path,
        *,
        metallic: float = 0.0,
        roughness: float = 0.25,
        coat: float = 0.45,
        coat_roughness: float = 0.12,
        emission_strength: float = 0.0,
    ) -> Any:
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        nt = mat.node_tree
        bsdf = nt.nodes["Principled BSDF"]
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = bpy.data.images.load(str(image_path), check_existing=True)
        tex.extension = "CLIP"
        nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        bsdf.inputs["Metallic"].default_value = metallic
        bsdf.inputs["Roughness"].default_value = roughness
        bsdf.inputs["Coat Weight"].default_value = coat
        bsdf.inputs["Coat Roughness"].default_value = coat_roughness
        if emission_strength > 0:
            nt.links.new(tex.outputs["Color"], bsdf.inputs["Emission Color"])
            bsdf.inputs["Emission Strength"].default_value = emission_strength
        return mat

    def link_mesh(scene: Any, name: str, bm: Any, mat: Any, *, smooth: bool = True) -> Any:
        mesh = bpy.data.meshes.new(name)
        bm.to_mesh(mesh)
        bm.free()
        if smooth:
            mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        obj.data.materials.append(mat)
        scene.collection.objects.link(obj)
        return obj

    def build_elliptical_profile(
        scene: Any,
        name: str,
        rx_scale: float,
        ry_scale: float,
        profile: list[tuple[float, float]],
        mat: Any,
        *,
        center_xy: tuple[float, float] = (0.0, 0.0),
        segs: int = 96,
        closed: bool = True,
    ) -> Any:
        bm = bmesh.new()
        rings: list[list[Any]] = []
        cx, cy = center_xy
        for i in range(segs):
            ang = 2.0 * math.pi * i / segs
            ca, sa = math.cos(ang), math.sin(ang)
            rings.append([bm.verts.new((cx + r * rx_scale * ca, cy + r * ry_scale * sa, z)) for r, z in profile])
        np_ = len(profile)
        limit = np_ if closed else np_ - 1
        for i in range(segs):
            r0 = rings[i]
            r1 = rings[(i + 1) % segs]
            for j in range(limit):
                jn = (j + 1) % np_
                bm.faces.new((r0[j], r1[j], r1[jn], r0[jn]))
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        return link_mesh(scene, name, bm, mat, smooth=True)

    def build_rounded_rect_frame(
        scene: Any,
        name: str,
        outer_box: tuple[float, float, float, float],
        inner_box: tuple[float, float, float, float],
        z0: float,
        z1: float,
        radius_outer: float,
        radius_inner: float,
        mat: Any,
    ) -> Any:
        def rr_pts(box: tuple[float, float, float, float], rad: float, steps: int = 8) -> list[tuple[float, float]]:
            x0, y0, x1, y1 = box
            r = min(rad, (x1 - x0) * 0.45, (y1 - y0) * 0.45)
            corners = [
                (x1 - r, y1 - r, 0.0, math.pi * 0.5),
                (x0 + r, y1 - r, math.pi * 0.5, math.pi),
                (x0 + r, y0 + r, math.pi, math.pi * 1.5),
                (x1 - r, y0 + r, math.pi * 1.5, math.pi * 2.0),
            ]
            pts: list[tuple[float, float]] = []
            for ccx, ccy, a0, a1 in corners:
                for k in range(steps + 1):
                    ang = a0 + (a1 - a0) * (k / steps)
                    pts.append((ccx + math.cos(ang) * r, ccy + math.sin(ang) * r))
            return pts

        outer_p = rr_pts(outer_box, radius_outer)
        inner_p = rr_pts(inner_box, radius_inner)
        bm = bmesh.new()
        n = len(outer_p)
        bevel = 0.04
        rings = [
            [(ox, oy, z0) for ox, oy in outer_p],
            [(ox, oy, z1 - bevel) for ox, oy in outer_p],
            [
                (ox + (ix - ox) * 0.08, oy + (iy - oy) * 0.08, z1)
                for (ox, oy), (ix, iy) in zip(outer_p, inner_p, strict=True)
            ],
            [
                (ix + (ox - ix) * 0.08, iy + (oy - iy) * 0.08, z1)
                for (ox, oy), (ix, iy) in zip(outer_p, inner_p, strict=True)
            ],
            [(ix, iy, z1 - bevel) for ix, iy in inner_p],
            [(ix, iy, z0) for ix, iy in inner_p],
        ]
        vrings = [[bm.verts.new(p) for p in ring] for ring in rings]
        for i in range(n):
            ni = (i + 1) % n
            for j in range(len(vrings)):
                nj = (j + 1) % len(vrings)
                bm.faces.new((vrings[j][i], vrings[j][ni], vrings[nj][ni], vrings[nj][i]))
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        return link_mesh(scene, name, bm, mat, smooth=True)

    def add_textured_card(
        scene: Any,
        name: str,
        tex_path: Path,
        w: float,
        h: float,
        thickness: float,
        loc: tuple[float, float, float],
        rot: tuple[float, float, float],
        *,
        edge_mat: Any | None = None,
        back_path: Path | None = None,
        roughness: float = 0.24,
        coat: float = 0.55,
        metallic: float = 0.0,
        emission_strength: float = 0.0,
    ) -> Any:
        hw, hh, ht = w * 0.5, h * 0.5, thickness * 0.5
        bm = bmesh.new()
        uv_layer = bm.loops.layers.uv.new("UVMap")
        v0 = bm.verts.new((-hw, -hh, -ht))
        v1 = bm.verts.new((hw, -hh, -ht))
        v2 = bm.verts.new((hw, hh, -ht))
        v3 = bm.verts.new((-hw, hh, -ht))
        v4 = bm.verts.new((-hw, -hh, ht))
        v5 = bm.verts.new((hw, -hh, ht))
        v6 = bm.verts.new((hw, hh, ht))
        v7 = bm.verts.new((-hw, hh, ht))

        top = bm.faces.new((v4, v5, v6, v7))
        top.material_index = 0
        for loop, uv in zip(top.loops, ((0, 0), (1, 0), (1, 1), (0, 1)), strict=True):
            loop[uv_layer].uv = uv

        bot = bm.faces.new((v3, v2, v1, v0))
        bot.material_index = 2 if back_path is not None else 1
        for loop, uv in zip(bot.loops, ((0, 1), (1, 1), (1, 0), (0, 0)), strict=True):
            loop[uv_layer].uv = uv

        for verts in ((v0, v1, v5, v4), (v1, v2, v6, v5), (v2, v3, v7, v6), (v3, v0, v4, v7)):
            sf = bm.faces.new(verts)
            sf.material_index = 1

        mesh = bpy.data.meshes.new(name)
        bm.to_mesh(mesh)
        bm.free()
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        obj.data.materials.append(
            make_tex_mat(
                f"{name}_Front",
                tex_path,
                roughness=roughness,
                coat=coat,
                metallic=metallic,
                emission_strength=emission_strength,
            )
        )
        obj.data.materials.append(
            edge_mat or make_mat(f"{name}_Edge", (0.85, 0.66, 0.24), metallic=0.92, roughness=0.26)
        )
        if back_path is not None:
            obj.data.materials.append(make_tex_mat(f"{name}_Back", back_path, roughness=0.26, coat=0.45))
        obj.location = loc
        obj.rotation_euler = rot
        scene.collection.objects.link(obj)
        return obj

    def add_chip(
        scene: Any,
        name: str,
        loc: tuple[float, float, float],
        rot_z: float,
        mat_body: Any,
        mat_rim: Any,
        mat_inlay: Any,
        *,
        radius: float = 0.28,
        height: float = 0.056,
        tilt: tuple[float, float] = (0.0, 0.0),
    ) -> None:
        parent = bpy.data.objects.new(name, None)
        parent.location = loc
        parent.rotation_euler = (tilt[0], tilt[1], rot_z)
        scene.collection.objects.link(parent)

        hh = height * 0.5
        prof = [
            (0.0, -hh),
            (0.92 * radius, -hh),
            (radius, -0.58 * hh),
            (radius, 0.58 * hh),
            (0.92 * radius, hh),
            (0.0, hh),
        ]
        disc = build_elliptical_profile(scene, f"{name}_D", 1.0, 1.0, prof, mat_body, segs=40, closed=False)
        disc.parent = parent
        ring = build_elliptical_profile(
            scene,
            f"{name}_R",
            1.0,
            1.0,
            [
                (0.62 * radius, hh * 0.8),
                (0.63 * radius, hh * 1.15),
                (0.73 * radius, hh * 1.15),
                (0.74 * radius, hh * 0.8),
            ],
            mat_rim,
            segs=40,
        )
        ring.parent = parent
        for k in range(8):
            ang = k * math.pi / 4.0
            bm = bmesh.new()
            bmesh.ops.create_cube(bm, size=1.0)
            st = link_mesh(scene, f"{name}_S{k}", bm, mat_inlay, smooth=False)
            st.scale = (0.14 * radius, 0.22 * radius, height * 0.90)
            st.location = (math.cos(ang) * radius * 0.935, math.sin(ang) * radius * 0.935, 0.0)
            st.rotation_euler = (0.0, 0.0, ang)
            st.parent = parent

    def make_chip_mats() -> dict[str, tuple[Any, Any, Any]]:
        m_rim = make_mat("ChipRimG", (0.94, 0.72, 0.24), metallic=0.96, roughness=0.20)
        m_inlay = make_mat("ChipInlayW", (0.96, 0.92, 0.80), roughness=0.26, coat=0.4)
        return {
            "gold": (
                make_mat("ChipGoldB", (0.42, 0.29, 0.08), metallic=0.65, roughness=0.28, coat=0.45),
                m_rim,
                m_inlay,
            ),
            "crimson": (
                make_mat("ChipCrimB", (0.50, 0.036, 0.058), metallic=0.0, roughness=0.28, coat=0.45),
                m_rim,
                m_inlay,
            ),
            "obsidian": (
                make_mat("ChipObsB", (0.045, 0.048, 0.064), metallic=0.25, roughness=0.28, coat=0.50),
                m_rim,
                m_inlay,
            ),
        }

    def add_chip_stack(
        scene: Any,
        prefix: str,
        x: float,
        y: float,
        z0: float,
        count: int,
        chip_mats: dict[str, tuple[Any, Any, Any]],
        color_key: str,
        *,
        radius: float = 0.28,
        height: float = 0.056,
        seed: int = 1,
    ) -> None:
        rng = random.Random(seed)
        mb, mr, mi = chip_mats[color_key]
        for i in range(count):
            jx = rng.uniform(-0.014, 0.014)
            jy = rng.uniform(-0.014, 0.014)
            add_chip(
                scene,
                f"{prefix}_{i}",
                (x + jx, y + jy, z0 + height * (i + 0.5)),
                rng.uniform(0.0, math.pi),
                mb,
                mr,
                mi,
                radius=radius,
                height=height,
            )

    def add_die_3d(
        scene: Any,
        name: str,
        loc: tuple[float, float, float],
        rot: tuple[float, float, float],
        *,
        mat_key: str = "ivory",
        scale: float = 1.0,
    ) -> Any:
        if mat_key == "gold":
            m_body = make_mat(f"{name}_B", (0.90, 0.66, 0.18), metallic=0.98, roughness=0.22, coat=0.18)
            m_pip = make_mat(f"{name}_P", (0.05, 0.03, 0.01), roughness=0.32)
            m_one = make_mat(
                f"{name}_1",
                (0.68, 0.025, 0.04),
                roughness=0.26,
                coat=0.4,
                emission=(0.8, 0.04, 0.06),
                emission_strength=0.45,
            )
        else:
            m_body = make_mat(f"{name}_B", (0.90, 0.84, 0.70), roughness=0.20, coat=0.55, coat_roughness=0.12)
            m_pip = make_mat(f"{name}_P", (0.03, 0.026, 0.028), roughness=0.28, coat=0.35)
            m_one = make_mat(f"{name}_1", (0.64, 0.022, 0.038), roughness=0.26, coat=0.45)

        parent = bpy.data.objects.new(name, None)
        parent.location = loc
        parent.rotation_euler = rot
        parent.scale = (scale, scale, scale)
        scene.collection.objects.link(parent)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        cube = bpy.context.active_object
        cube.data.materials.append(m_body)
        bev = cube.modifiers.new("Bevel", type="BEVEL")
        bev.width = 0.14
        bev.segments = 5
        bev.limit_method = "NONE"
        bpy.ops.object.modifier_apply(modifier="Bevel")
        bpy.ops.object.shade_smooth()
        cube.parent = parent

        half = 0.502

        def pip_on(face_num: int, axis: str, sign: float) -> None:
            pr = 0.165 if face_num == 1 else 0.098
            pm = m_one if face_num == 1 else m_pip
            for u, v in PIPS[face_num]:
                ux, vy = u * 0.74, v * 0.74
                if axis == "z":
                    ploc = (ux, vy, sign * half)
                    pscl = (1.0, 1.0, 0.22)
                elif axis == "y":
                    ploc = (ux, sign * half, vy)
                    pscl = (1.0, 0.22, 1.0)
                else:
                    ploc = (sign * half, ux, vy)
                    pscl = (0.22, 1.0, 1.0)
                bpy.ops.mesh.primitive_uv_sphere_add(segments=18, ring_count=10, radius=pr, location=ploc)
                p = bpy.context.active_object
                p.scale = pscl
                p.data.materials.append(pm)
                bpy.ops.object.shade_smooth()
                p.parent = parent

        pip_on(1, "z", 1.0)
        pip_on(6, "z", -1.0)
        pip_on(2, "y", -1.0)
        pip_on(5, "y", 1.0)
        pip_on(3, "x", 1.0)
        pip_on(4, "x", -1.0)
        return parent

    def render_to(scene: Any, filename: str) -> None:
        out_path = RAW_DIR / filename
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True)
        print(f"Rendered {filename} ({out_path.stat().st_size // 1024} KB)")

    # ========================== 1. BLACKJACK ========================== #
    def render_blackjack() -> None:
        scene = clear_scene(exposure=0.25)
        add_cam(scene, (-0.15, -3.55, 2.38), (0.0, 0.15, 0.18), lens=48.0, fstop=2.8)
        add_spot(
            scene, "BjSpot", (-0.5, -0.6, 5.2), (0.0, 0.1, 0.0), energy=420.0, color=(1.0, 0.90, 0.72), spot_size_deg=52
        )
        add_area(scene, "BjRimR", (3.6, 1.8, 2.2), (0.3, 0.0, 0.2), energy=85.0, color=(0.95, 0.34, 0.38), size=2.4)
        add_area(scene, "BjFillL", (-3.4, -1.6, 2.4), (-0.4, 0.2, 0.2), energy=55.0, color=(0.56, 0.88, 0.74), size=2.6)

        m_felt = make_mat("BjFelt", (0.012, 0.125, 0.075), roughness=0.90, bump_scale=180.0, bump_strength=0.16)
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=7.5)
        link_mesh(scene, "Felt", bm, m_felt, smooth=False)

        m_mahog = make_mat("BjMahog", (0.12, 0.042, 0.022), roughness=0.22, coat=0.80, coat_roughness=0.10)
        m_brass = make_mat("BjBrass", (0.90, 0.68, 0.22), metallic=0.96, roughness=0.20)
        build_elliptical_profile(
            scene,
            "TopRail",
            5.8,
            2.1,
            [(0.96, 0.0), (0.97, 0.32), (1.03, 0.38), (1.10, 0.30), (1.14, 0.0)],
            m_mahog,
            center_xy=(0.0, 4.45),
        )
        build_elliptical_profile(
            scene,
            "TopBrass",
            5.5,
            1.96,
            [(0.99, 0.0), (0.99, 0.04), (1.01, 0.04), (1.01, 0.0)],
            m_brass,
            center_xy=(0.0, 4.45),
        )

        # Hero Blackjack 21 (A♠ + K♦)
        add_textured_card(
            scene,
            "Card_AS",
            TEX_DIR / "card_AS.png",
            1.10,
            1.54,
            0.022,
            (-0.56, -0.34, 0.022),
            (0.0, 0.0, math.radians(15)),
        )
        add_textured_card(
            scene,
            "Card_KD",
            TEX_DIR / "card_KD.png",
            1.10,
            1.54,
            0.022,
            (0.06, -0.18, 0.046),
            (0.0, 0.0, math.radians(-10)),
        )
        # Dealer cards behind
        add_textured_card(
            scene,
            "Dealer_Back",
            VISUAL / "card_back_luxury.png",
            0.98,
            1.38,
            0.02,
            (-0.36, 1.38, 0.015),
            (0.0, 0.0, math.radians(6)),
        )
        add_textured_card(
            scene,
            "Dealer_KS",
            TEX_DIR / "card_KS.png",
            0.98,
            1.38,
            0.02,
            (0.32, 1.46, 0.038),
            (0.0, 0.0, math.radians(-7)),
        )

        cm = make_chip_mats()
        add_chip_stack(scene, "StCrim", 1.38, -0.36, 0.0, 9, cm, "crimson", seed=11)
        add_chip_stack(scene, "StGold", 1.62, 0.24, 0.0, 12, cm, "gold", seed=22)
        add_chip_stack(scene, "StObs", 1.04, 0.28, 0.0, 6, cm, "obsidian", seed=33)
        add_chip_stack(scene, "StBack", -1.56, 0.42, 0.0, 8, cm, "crimson", seed=44)
        add_chip_stack(scene, "StBack2", -1.32, 0.96, 0.0, 10, cm, "gold", seed=55)
        add_chip(scene, "Loose1", (0.94, -0.78, 0.03), 0.6, *cm["gold"])
        add_chip(scene, "Loose2", (-1.18, -0.86, 0.03), 1.4, *cm["crimson"])
        render_to(scene, "thumb_blackjack.png")

    # ========================== 2. SLOT ========================== #
    def render_slot() -> None:
        scene = clear_scene(exposure=0.35)
        add_cam(scene, (-1.65, -6.15, 0.72), (0.28, -0.15, 0.14), lens=44.0, fstop=4.2)
        add_spot(
            scene,
            "SlSpot",
            (-1.8, -3.4, 4.2),
            (0.15, 0.0, 0.1),
            energy=520.0,
            color=(1.0, 0.88, 0.66),
            spot_size_deg=58,
        )
        add_area(scene, "SlRim", (4.0, -2.2, 2.2), (0.5, 0.0, 0.2), energy=150.0, color=(1.0, 0.54, 0.22), size=2.6)
        add_area(scene, "SlFill", (-3.4, -2.8, -0.2), (0.0, 0.0, 0.0), energy=65.0, color=(0.75, 0.85, 1.0), size=2.6)

        m_mahog = make_mat("SlMahog", (0.12, 0.038, 0.020), roughness=0.22, coat=0.82, coat_roughness=0.08)
        m_brass = make_mat("SlBrass", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.16)
        m_obs = make_mat("SlObs", (0.024, 0.022, 0.026), roughness=0.32, coat=0.45)
        m_red_knob = make_mat("SlKnob", (0.76, 0.030, 0.048), roughness=0.06, coat=1.0, coat_roughness=0.03)
        m_bulb = make_mat(
            "SlBulb", (1.0, 0.80, 0.34), roughness=0.12, emission=(1.0, 0.72, 0.24), emission_strength=7.5
        )
        m_payline = make_mat(
            "SlPay", (1.0, 0.76, 0.24), roughness=0.15, emission=(1.0, 0.68, 0.16), emission_strength=6.0
        )

        # Cabinet back wall
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.85, 0.0))
        wall = bpy.context.active_object
        wall.scale = (10.0, 0.5, 6.5)
        wall.data.materials.append(m_obs)

        # Outer mahogany & brass bezel framing the 3 drums
        def upright_frame(name: str, w: float, h: float, thick: float, y: float, mat: Any) -> Any:
            obj = build_rounded_rect_frame(
                scene,
                name,
                (-w * 0.5 - thick, -h * 0.5 - thick, w * 0.5 + thick, h * 0.5 + thick),
                (-w * 0.5, -h * 0.5, w * 0.5, h * 0.5),
                -0.28,
                0.28,
                0.22,
                0.10,
                mat,
            )
            obj.rotation_euler = (math.pi * 0.5, 0.0, 0.0)
            obj.location = (0.0, y, 0.05)
            return obj

        upright_frame("CabWood", 3.55, 2.05, 0.44, -0.18, m_mahog)
        upright_frame("CabBrass", 3.30, 1.82, 0.15, -0.28, m_brass)

        # 3 real cylindrical spinning reel drums wrapped with slot strips (7-7-7!)
        drum_strips = ("slot_strip_a.png", "slot_strip_b.png", "slot_strip_c.png")
        for idx, (cx, strip_name) in enumerate(zip((-1.08, 0.0, 1.08), drum_strips, strict=True)):
            bm = bmesh.new()
            uv_layer = bm.loops.layers.uv.new("UVMap")
            r, half_w, steps = 1.02, 0.47, 28
            left_vs = []
            right_vs = []
            for s in range(steps + 1):
                t = s / steps
                ang = math.radians(-58.0 + 116.0 * t)
                yy = 0.72 - r * math.cos(ang)
                zz = 0.05 + r * math.sin(ang)
                left_vs.append((bm.verts.new((cx - half_w, yy, zz)), t))
                right_vs.append((bm.verts.new((cx + half_w, yy, zz)), t))
            for s in range(steps):
                lv0, t0 = left_vs[s]
                lv1, t1 = left_vs[s + 1]
                rv0, _ = right_vs[s]
                rv1, _ = right_vs[s + 1]
                face = bm.faces.new((lv0, rv0, rv1, lv1))
                for loop, uv in zip(face.loops, ((0, t0), (1, t0), (1, t1), (0, t1)), strict=True):
                    loop[uv_layer].uv = uv
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            mat_d = make_tex_mat(f"Drum_{idx}", TEX_DIR / strip_name, roughness=0.18, coat=0.65, emission_strength=0.45)
            link_mesh(scene, f"SlotDrum_{idx}", bm, mat_d, smooth=True)

        # Thin brass reel dividers & side payline indicator arrows (clear center 7s!)
        for dx in (-0.54, 0.54):
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(dx, -0.30, 0.05))
            div = bpy.context.active_object
            div.scale = (0.055, 0.16, 1.84)
            div.data.materials.append(m_brass)
        for lx in (-1.68, 1.68):
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(lx, -0.40, 0.05))
            tri = bpy.context.active_object
            tri.scale = (0.20, 0.12, 0.11)
            tri.data.materials.append(m_payline)
        # Subtle top/bottom payline rails around center winning row
        for pz in (-0.28, 0.38):
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, -0.38, pz))
            rail = bpy.context.active_object
            rail.scale = (3.26, 0.015, 0.018)
            rail.data.materials.append(m_payline)

        # Marquee glowing amber bulbs along top brass crown
        for bx in (-1.65, -1.10, -0.55, 0.0, 0.55, 1.10, 1.65):
            bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=12, radius=0.095, location=(bx, -0.45, 1.28))
            bulb = bpy.context.active_object
            bulb.data.materials.append(m_bulb)
            bpy.ops.object.shade_smooth()

        # Polished brass lever & crimson knob prominently visible on the right
        bpy.ops.mesh.primitive_cylinder_add(vertices=24, radius=0.16, depth=0.38, location=(2.28, -0.10, -0.25))
        pivot = bpy.context.active_object
        pivot.rotation_euler = (0.0, math.pi * 0.5, 0.0)
        pivot.data.materials.append(m_brass)
        bpy.ops.object.shade_smooth()

        bpy.ops.mesh.primitive_cylinder_add(vertices=20, radius=0.068, depth=1.42, location=(2.42, -0.36, 0.36))
        shaft = bpy.context.active_object
        shaft.rotation_euler = (math.radians(-20), 0.0, 0.0)
        shaft.data.materials.append(m_brass)
        bpy.ops.object.shade_smooth()

        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=20, radius=0.25, location=(2.42, -0.64, 1.00))
        knob = bpy.context.active_object
        knob.data.materials.append(m_red_knob)
        bpy.ops.object.shade_smooth()

        # Subtle curved front glass glare strip
        m_glass = make_mat(
            "SlGlass", (0.95, 0.98, 1.0), roughness=0.04, transmission=0.96, ior=1.48, coat=1.0, coat_roughness=0.02
        )
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, -0.44, 0.05))
        pane = bpy.context.active_object
        pane.scale = (3.24, 0.012, 1.78)
        pane.data.materials.append(m_glass)

        render_to(scene, "thumb_slot.png")

    # ========================== 3. CHINCHIRO (SOLO) ========================== #
    def render_chinchiro() -> None:
        scene = clear_scene(exposure=0.35)
        add_cam(scene, (0.0, -3.55, 2.38), (0.0, 0.05, 0.52), lens=50.0, fstop=2.4)
        add_spot(
            scene, "ChSpot", (-0.8, -0.9, 5.2), (0.0, 0.0, 0.3), energy=480.0, color=(1.0, 0.90, 0.72), spot_size_deg=44
        )
        add_area(scene, "ChRim", (2.8, 1.8, 2.6), (0.0, 0.0, 0.4), energy=95.0, color=(1.0, 0.34, 0.28), size=2.4)
        add_area(scene, "ChFill", (-2.6, -1.8, 2.0), (0.0, 0.0, 0.4), energy=50.0, color=(0.86, 0.92, 1.0), size=2.2)

        # Dark weathered wood planks
        m_wood = make_mat(
            "ChWood",
            (0.068, 0.036, 0.022),
            roughness=0.52,
            coat=0.18,
            bump_scale=32.0,
            bump_strength=0.14,
            aniso_stretch=(0.18, 6.0, 1.0),
        )
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=8.0)
        link_mesh(scene, "TableWood", bm, m_wood, smooth=False)

        # Deep glossy vermilion-and-black lacquer donburi bowl
        m_red = make_mat("ChRed", (0.42, 0.026, 0.030), roughness=0.18, coat=0.90, coat_roughness=0.08)
        m_blk = make_mat("ChBlk", (0.020, 0.016, 0.018), roughness=0.12, coat=1.0, coat_roughness=0.05)
        m_gold = make_mat("ChGold", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.18)

        inner_prof = [
            (0.0, 0.12),
            (0.45, 0.13),
            (0.85, 0.22),
            (1.16, 0.42),
            (1.38, 0.72),
            (1.48, 0.98),
            (1.44, 0.99),
            (1.33, 0.72),
            (1.08, 0.36),
            (0.75, 0.15),
            (0.0, 0.08),
        ]
        build_elliptical_profile(scene, "BowlIn", 1.0, 1.0, inner_prof, m_red, segs=96, closed=False)
        outer_prof = [
            (1.45, 0.92),
            (1.48, 1.01),
            (1.58, 1.01),
            (1.61, 0.85),
            (1.48, 0.46),
            (1.12, 0.14),
            (0.78, 0.0),
            (0.0, 0.0),
            (0.0, 0.09),
            (1.10, 0.18),
        ]
        build_elliptical_profile(scene, "BowlOut", 1.0, 1.0, outer_prof, m_blk, segs=96, closed=False)
        build_elliptical_profile(
            scene, "BowlGold", 1.0, 1.0, [(1.48, 0.99), (1.50, 1.045), (1.57, 1.045), (1.58, 0.99)], m_gold, segs=96
        )

        # 3 ivory dice in dynamic motion: 2 inside, 1 mid-air tumbling showing crimson 1 pip!
        add_die_3d(
            scene, "Die_A", (-0.42, -0.10, 0.42), (math.radians(16), math.radians(24), math.radians(32)), scale=0.44
        )
        add_die_3d(
            scene, "Die_B", (0.38, 0.18, 0.42), (math.radians(92), math.radians(-18), math.radians(48)), scale=0.44
        )
        add_die_3d(
            scene,
            "Die_Air",
            (0.08, -0.22, 1.18),
            (math.radians(-38), math.radians(22), math.radians(-24)),
            scale=0.46,
        )
        render_to(scene, "thumb_chinchiro.png")

    # ========================== 4. PACHINKO (NUMA) ========================== #
    def render_pachinko() -> None:
        scene = clear_scene(exposure=0.22)
        add_cam(scene, (-0.55, -4.35, 0.18), (0.0, 0.0, 0.05), lens=48.0, fstop=3.8)
        add_spot(
            scene, "PaSpot", (-1.0, -3.2, 2.8), (0.0, 0.0, 0.0), energy=360.0, color=(1.0, 0.92, 0.76), spot_size_deg=58
        )
        add_area(
            scene, "PaEmeraldL", (-2.6, -1.6, 0.4), (-0.4, 0.0, 0.0), energy=120.0, color=(0.14, 0.92, 0.62), size=2.4
        )
        add_area(scene, "PaGoldR", (2.6, -1.6, 0.4), (0.4, 0.0, 0.0), energy=95.0, color=(1.0, 0.76, 0.28), size=2.4)

        m_board = make_mat(
            "PaBoard", (0.014, 0.048, 0.042), roughness=0.42, coat=0.55, bump_scale=90.0, bump_strength=0.06
        )
        m_brass = make_mat("PaBrass", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.16)
        m_steel = make_mat("PaSteel", (0.92, 0.94, 0.98), metallic=1.0, roughness=0.06)
        m_led_g = make_mat(
            "PaLedG", (0.14, 0.94, 0.62), roughness=0.15, emission=(0.12, 0.92, 0.58), emission_strength=6.5
        )
        m_led_y = make_mat(
            "PaLedY", (1.0, 0.78, 0.24), roughness=0.15, emission=(1.0, 0.74, 0.20), emission_strength=5.5
        )

        # Playfield backing
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.22, 0.0))
        back = bpy.context.active_object
        back.scale = (5.6, 0.20, 4.0)
        back.data.materials.append(m_board)

        # Center glowing Numa 777 LCD card
        add_textured_card(
            scene,
            "NumaLCD",
            TEX_DIR / "pachinko_numa_lcd.png",
            1.76,
            1.32,
            0.06,
            (0.0, 0.04, 0.26),
            (math.pi * 0.5, 0.0, 0.0),
            emission_strength=1.9,
        )
        bezel = build_rounded_rect_frame(
            scene, "LcdBezel", (-1.04, -0.82, 1.04, 0.82), (-0.88, -0.66, 0.88, 0.66), -0.09, 0.11, 0.16, 0.08, m_brass
        )
        bezel.rotation_euler = (math.pi * 0.5, 0.0, 0.0)
        bezel.location = (0.0, -0.01, 0.26)

        # 3 concentric brass saucer rings below center LCD (Numa plates)
        for idx, (rz, rad) in enumerate(((-0.72, 0.68), (-0.98, 0.48), (-1.22, 0.30))):
            ring = build_elliptical_profile(
                scene,
                f"NumaCup_{idx}",
                1.0,
                0.38,
                [(rad * 0.72, 0.0), (rad, 0.06), (rad, 0.14), (rad * 0.88, 0.16), (rad * 0.72, 0.08)],
                m_brass,
                segs=48,
            )
            ring.location = (0.0, -0.10, rz)

        # Symmetrical forest of burnished brass nails
        nail_pts: list[tuple[float, float]] = []
        for row in range(8):
            z = -1.25 + row * 0.38
            for col in range(-8, 9):
                x = col * 0.28 + (0.14 if row % 2 else 0.0)
                if abs(x) < 1.08 and -0.46 < z < 1.02:
                    continue
                if abs(x) > 2.28:
                    continue
                nail_pts.append((x, z))
        for idx, (nx, nz) in enumerate(nail_pts):
            bpy.ops.mesh.primitive_cylinder_add(vertices=10, radius=0.022, depth=0.34, location=(nx, -0.03, nz))
            nail = bpy.context.active_object
            nail.rotation_euler = (math.pi * 0.5, 0.0, 0.0)
            nail.data.materials.append(m_brass)
            if idx % 3 == 0:
                bpy.ops.mesh.primitive_uv_sphere_add(segments=10, ring_count=6, radius=0.034, location=(nx, -0.20, nz))
                head = bpy.context.active_object
                head.data.materials.append(m_brass)

        # Cascading silver steel balls
        rng = random.Random(101)
        ball_spots = [
            (-1.45, 0.92),
            (-1.22, 0.62),
            (-1.62, 0.25),
            (-1.34, -0.12),
            (-1.18, -0.48),
            (-1.52, -0.78),
            (1.38, 1.04),
            (1.58, 0.54),
            (1.26, 0.16),
            (1.48, -0.24),
            (1.22, -0.60),
            (1.62, -0.88),
            (-0.68, -0.64),
            (-0.42, -0.70),
            (0.0, -0.68),
            (0.38, -0.70),
            (0.66, -0.62),
            (-0.32, -0.94),
            (0.08, -0.96),
            (0.32, -0.92),
            (-0.12, -1.16),
            (0.14, -1.18),
            (-0.88, 1.24),
            (-0.28, 1.28),
            (0.36, 1.24),
            (0.94, 1.22),
            (-2.05, -0.10),
            (-1.92, -0.62),
            (1.96, 0.05),
            (1.88, -0.52),
        ]
        for bx, bz in ball_spots:
            bpy.ops.mesh.primitive_uv_sphere_add(
                segments=22,
                ring_count=14,
                radius=0.082,
                location=(bx + rng.uniform(-0.02, 0.02), -0.06, bz + rng.uniform(-0.02, 0.02)),
            )
            ball = bpy.context.active_object
            ball.data.materials.append(m_steel)
            bpy.ops.object.shade_smooth()

        # Left/right glowing vertical emerald & gold LED tubes
        for sx, mat_led in ((-2.48, m_led_g), (2.48, m_led_y)):
            bpy.ops.mesh.primitive_cylinder_add(vertices=18, radius=0.075, depth=3.4, location=(sx, -0.14, 0.0))
            tube = bpy.context.active_object
            tube.data.materials.append(mat_led)
            bpy.ops.object.shade_smooth()

        render_to(scene, "thumb_pachinko.png")

    # ========================== 5. POKER ========================== #
    def render_poker() -> None:
        scene = clear_scene(exposure=0.28)
        add_cam(scene, (0.0, -4.05, 1.98), (0.0, 0.25, 0.14), lens=44.0, fstop=2.6)
        add_spot(
            scene, "PkSpot", (0.0, 0.0, 5.4), (0.0, 0.2, 0.0), energy=480.0, color=(1.0, 0.90, 0.72), spot_size_deg=54
        )
        add_area(scene, "PkRimL", (-3.8, 2.2, 2.4), (-0.4, 0.2, 0.1), energy=80.0, color=(0.24, 0.90, 0.68), size=2.8)
        add_area(scene, "PkRimR", (3.8, 1.8, 2.2), (0.4, 0.2, 0.1), energy=75.0, color=(0.95, 0.36, 0.32), size=2.6)

        m_felt = make_mat("PkFelt", (0.014, 0.135, 0.088), roughness=0.88, bump_scale=160.0, bump_strength=0.14)
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=8.0)
        link_mesh(scene, "Felt", bm, m_felt, smooth=False)

        m_leather = make_mat(
            "PkLeather", (0.075, 0.028, 0.020), roughness=0.32, coat=0.45, bump_scale=75.0, bump_strength=0.06
        )
        m_brass = make_mat("PkBrass", (0.90, 0.68, 0.22), metallic=0.96, roughness=0.20)
        rail_prof = [(0.92, 0.0), (0.93, 0.24), (0.98, 0.32), (1.03, 0.24), (1.04, 0.0)]
        build_elliptical_profile(scene, "PkRail", 4.6, 2.3, rail_prof, m_leather, center_xy=(0.0, 0.55), segs=128)
        build_elliptical_profile(
            scene,
            "PkBrass",
            4.22,
            1.94,
            [(0.992, 0.0), (0.992, 0.04), (1.008, 0.04), (1.008, 0.0)],
            m_brass,
            center_xy=(0.0, 0.55),
            segs=128,
        )

        # 5 fanned Royal Flush community cards at center
        comm = ("card_10S.png", "card_JS.png", "card_QS.png", "card_KS.png", "card_AS.png")
        for idx, tex_nm in enumerate(comm):
            t = idx - 2
            add_textured_card(
                scene,
                f"Comm_{idx}",
                TEX_DIR / tex_nm,
                0.76,
                1.08,
                0.018,
                (t * 0.68, -0.05 + abs(t) * -0.04, 0.015 + idx * 0.008),
                (0.0, 0.0, math.radians(-t * 5.0)),
            )

        # Massive center chip pot behind community cards
        cm = make_chip_mats()
        add_chip_stack(scene, "PotG1", -0.58, 1.04, 0.0, 12, cm, "gold", radius=0.26, seed=1)
        add_chip_stack(scene, "PotC1", 0.02, 1.18, 0.0, 14, cm, "crimson", radius=0.26, seed=2)
        add_chip_stack(scene, "PotO1", 0.58, 1.02, 0.0, 10, cm, "obsidian", radius=0.26, seed=3)
        add_chip_stack(scene, "PotG2", 0.28, 0.78, 0.0, 7, cm, "gold", radius=0.26, seed=4)
        add_chip_stack(scene, "PotC2", -0.28, 0.76, 0.0, 6, cm, "crimson", radius=0.26, seed=5)
        add_chip_stack(scene, "Side1", -1.98, 0.68, 0.0, 8, cm, "obsidian", radius=0.25, seed=6)
        add_chip_stack(scene, "Side2", 1.98, 0.58, 0.0, 9, cm, "crimson", radius=0.25, seed=7)

        # 2 slightly lifted foreground hole cards on bottom-left
        add_textured_card(
            scene,
            "Hole_1",
            VISUAL / "card_back_luxury.png",
            0.78,
            1.10,
            0.018,
            (-1.26, -1.24, 0.14),
            (math.radians(18), math.radians(-8), math.radians(18)),
        )
        add_textured_card(
            scene,
            "Hole_2",
            TEX_DIR / "card_KD.png",
            0.78,
            1.10,
            0.018,
            (-0.88, -1.16, 0.19),
            (math.radians(15), math.radians(-4), math.radians(-4)),
        )

        # Heavy brass Dealer button puck
        build_elliptical_profile(
            scene,
            "DealerPuck",
            0.28,
            0.28,
            [(0.0, 0.0), (0.94, 0.0), (1.0, 0.04), (1.0, 0.10), (0.92, 0.13), (0.0, 0.13)],
            m_brass,
            center_xy=(1.22, -0.92),
            segs=48,
            closed=False,
        )
        render_to(scene, "thumb_poker.png")

    # ========================== 6. E-CARD ========================== #
    def render_ecard() -> None:
        scene = clear_scene(exposure=0.35)
        add_cam(scene, (0.0, -4.35, 1.82), (0.0, 0.15, 0.45), lens=46.0, fstop=2.8)
        add_spot(
            scene,
            "EcGoldSpot",
            (-2.2, -1.4, 4.4),
            (-0.75, 0.1, 0.6),
            energy=360.0,
            color=(1.0, 0.86, 0.56),
            spot_size_deg=44,
        )
        add_spot(
            scene,
            "EcRedSpot",
            (2.2, -1.4, 4.4),
            (0.75, 0.1, 0.6),
            energy=340.0,
            color=(1.0, 0.36, 0.38),
            spot_size_deg=44,
        )
        add_area(scene, "EcFront", (0.0, -3.2, 2.2), (0.0, -0.4, 0.2), energy=85.0, color=(1.0, 0.92, 0.80), size=3.4)

        m_felt = make_mat("EcFelt", (0.058, 0.014, 0.018), roughness=0.84, bump_scale=150.0, bump_strength=0.14)
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=8.0)
        link_mesh(scene, "Felt", bm, m_felt, smooth=False)

        m_brass = make_mat("EcBrass", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.16)
        build_rounded_rect_frame(
            scene, "Arena", (-2.65, -1.75, 2.65, 1.85), (-2.55, -1.65, 2.55, 1.75), 0.0, 0.05, 0.24, 0.18, m_brass
        )

        # Two propped hero E-Cards facing off (lifted cleanly above felt)!
        add_textured_card(
            scene,
            "Card_Emperor",
            VISUAL / "ecard_emperor.png",
            1.28,
            1.78,
            0.032,
            (-0.88, 0.16, 0.85),
            (math.radians(66), math.radians(-4), math.radians(-18)),
            back_path=VISUAL / "card_back_luxury.png",
            roughness=0.18,
            coat=0.70,
            emission_strength=0.22,
        )
        add_textured_card(
            scene,
            "Card_Slave",
            VISUAL / "ecard_slave.png",
            1.28,
            1.78,
            0.032,
            (0.88, 0.16, 0.85),
            (math.radians(66), math.radians(4), math.radians(18)),
            back_path=VISUAL / "card_back_luxury.png",
            roughness=0.18,
            coat=0.70,
            emission_strength=0.24,
        )
        # Subtle face-down decks receding behind
        for i in range(4):
            add_textured_card(
                scene,
                f"EmpDeck_{i}",
                VISUAL / "card_back_luxury.png",
                1.02,
                1.42,
                0.022,
                (-2.05, 1.15, 0.02 + i * 0.028),
                (0.0, 0.0, math.radians(-12 + i * 1.5)),
            )
            add_textured_card(
                scene,
                f"SlvDeck_{i}",
                VISUAL / "card_back_luxury.png",
                1.02,
                1.42,
                0.022,
                (2.05, 1.15, 0.02 + i * 0.028),
                (0.0, 0.0, math.radians(12 - i * 1.5)),
            )

        # Tonegawa's engraved antique brass pocket watch in the foreground
        wx, wy = 0.0, -1.04
        build_elliptical_profile(
            scene,
            "WatchCase",
            0.52,
            0.52,
            [(0.0, 0.0), (0.90, 0.0), (1.0, 0.06), (1.0, 0.16), (0.92, 0.21), (0.86, 0.21), (0.86, 0.16), (0.0, 0.16)],
            m_brass,
            center_xy=(wx, wy),
            segs=64,
            closed=False,
        )
        # Dial face
        bm_d = bmesh.new()
        uv_l = bm_d.loops.layers.uv.new("UVMap")
        vs = []
        for s in range(48):
            a = 2.0 * math.pi * s / 48
            vs.append((bm_d.verts.new((wx + 0.44 * math.cos(a), wy + 0.44 * math.sin(a), 0.175)), a))
        f = bm_d.faces.new([v for v, _ in vs])
        for loop, (_, a) in zip(f.loops, vs, strict=True):
            loop[uv_l].uv = (0.5 + 0.46 * math.cos(a), 0.5 + 0.46 * math.sin(a))
        link_mesh(
            scene,
            "WatchDial",
            bm_d,
            make_tex_mat(
                "WatchDialM", VISUAL / "watch_tonegawa.png", roughness=0.20, coat=0.80, emission_strength=0.25
            ),
            smooth=False,
        )
        # Open gold crown ring
        bpy.ops.mesh.primitive_torus_add(
            major_segments=32, minor_segments=12, major_radius=0.11, minor_radius=0.025, location=(wx, wy + 0.60, 0.11)
        )
        ring = bpy.context.active_object
        ring.data.materials.append(m_brass)
        bpy.ops.object.shade_smooth()
        render_to(scene, "thumb_ecard.png")

    # ========================== 7. CHINCHIRO TABLE ========================== #
    def render_chinchiro_table() -> None:
        scene = clear_scene(exposure=0.32)
        add_cam(scene, (0.0, -5.05, 3.88), (0.0, 0.10, 0.22), lens=41.0, fstop=4.2)
        add_spot(
            scene, "CtSpot", (0.0, 0.0, 5.6), (0.0, 0.0, 0.1), energy=560.0, color=(1.0, 0.90, 0.72), spot_size_deg=60
        )
        add_area(scene, "CtRimL", (-4.2, 2.2, 2.6), (0.0, 0.0, 0.2), energy=80.0, color=(1.0, 0.36, 0.28), size=3.2)
        add_area(scene, "CtRimR", (4.2, -1.8, 2.4), (0.0, 0.0, 0.2), energy=65.0, color=(0.88, 0.92, 1.0), size=3.0)

        m_wood = make_mat(
            "CtWood",
            (0.068, 0.036, 0.020),
            roughness=0.50,
            coat=0.22,
            bump_scale=28.0,
            bump_strength=0.16,
            aniso_stretch=(0.15, 7.0, 1.0),
        )
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=9.0)
        link_mesh(scene, "Table", bm, m_wood, smooth=False)

        m_red = make_mat("CtRed", (0.44, 0.026, 0.030), roughness=0.18, coat=0.90, coat_roughness=0.08)
        m_blk = make_mat("CtBlk", (0.020, 0.016, 0.018), roughness=0.12, coat=1.0, coat_roughness=0.05)
        m_gold = make_mat("CtGold", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.16)
        m_paper_edge = make_mat("BillEdge", (0.58, 0.50, 0.32), roughness=0.68)
        m_strap = make_mat("BillStrap", (0.78, 0.58, 0.20), roughness=0.45, metallic=0.25)

        inner_prof = [
            (0.0, 0.10),
            (0.42, 0.11),
            (0.82, 0.22),
            (1.12, 0.48),
            (1.26, 0.78),
            (1.22, 0.79),
            (1.06, 0.46),
            (0.72, 0.16),
            (0.0, 0.06),
        ]
        build_elliptical_profile(scene, "BowlIn", 1.0, 1.0, inner_prof, m_red, segs=96, closed=False)
        outer_prof = [
            (1.24, 0.72),
            (1.27, 0.80),
            (1.36, 0.80),
            (1.39, 0.66),
            (1.24, 0.34),
            (0.92, 0.08),
            (0.0, 0.0),
            (0.0, 0.07),
        ]
        build_elliptical_profile(scene, "BowlOut", 1.0, 1.0, outer_prof, m_blk, segs=96, closed=False)
        build_elliptical_profile(
            scene, "BowlGold", 1.0, 1.0, [(1.26, 0.78), (1.28, 0.835), (1.35, 0.835), (1.36, 0.78)], m_gold, segs=96
        )

        # 3 metallic-gold dice showing PINZORO (1-1-1)!
        add_die_3d(scene, "GD1", (-0.36, 0.20, 0.30), (0.06, -0.05, 0.38), mat_key="gold", scale=0.38)
        add_die_3d(scene, "GD2", (0.36, 0.18, 0.30), (-0.08, 0.06, -0.45), mat_key="gold", scale=0.38)
        add_die_3d(scene, "GD3", (0.0, -0.34, 0.29), (0.05, 0.04, 0.14), mat_key="gold", scale=0.38)

        # 6 radial thick strapped bundles of 10,000-Perica banknotes
        for k in range(6):
            ang = math.radians(30 + k * 60)
            bx = math.cos(ang) * 2.18
            by = math.sin(ang) * 1.65
            add_textured_card(
                scene,
                f"Bill_{k}",
                TEX_DIR / "perica_bill.png",
                1.18,
                0.59,
                0.22,
                (bx, by, 0.11),
                (0.0, 0.0, ang + math.pi * 0.5),
                edge_mat=m_paper_edge,
                roughness=0.58,
                coat=0.05,
            )
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(bx, by, 0.115))
            strap = bpy.context.active_object
            strap.scale = (0.14, 0.61, 0.23)
            strap.rotation_euler = (0.0, 0.0, ang + math.pi * 0.5)
            strap.data.materials.append(m_strap)

        # Player chip stacks at corners
        cm = make_chip_mats()
        add_chip_stack(scene, "CtC1", -1.95, -0.95, 0.0, 7, cm, "crimson", radius=0.23, seed=10)
        add_chip_stack(scene, "CtC2", 2.02, -0.88, 0.0, 8, cm, "obsidian", radius=0.23, seed=11)
        add_chip_stack(scene, "CtC3", -2.15, 0.92, 0.0, 9, cm, "gold", radius=0.23, seed=12)
        add_chip_stack(scene, "CtC4", 2.15, 0.88, 0.0, 6, cm, "crimson", radius=0.23, seed=13)
        render_to(scene, "thumb_chinchiro_table.png")

    # ========================== 8. MANHUNT ========================== #
    def render_manhunt() -> None:
        scene = clear_scene(exposure=0.35)
        add_cam(scene, (-0.18, -3.95, 0.88), (-0.02, -0.45, 0.14), lens=44.0, fstop=2.8)
        # Dramatic warm overhead key illuminating both solid-brass revolver cartridges
        add_spot(
            scene,
            "MhKey",
            (-1.2, -2.5, 2.85),
            (-0.08, -1.05, 0.12),
            energy=390.0,
            color=(1.0, 0.90, 0.72),
            spot_size_deg=46,
        )
        # Moody corridor amber/crimson depth backlighting
        add_area(scene, "MhBack", (0.0, 9.5, 1.8), (0.0, 0.5, 0.5), energy=220.0, color=(0.95, 0.44, 0.18), size=2.4)
        add_area(scene, "MhRed", (2.8, 0.4, 1.25), (-0.1, -1.05, 0.14), energy=120.0, color=(1.0, 0.08, 0.12), size=2.0)

        m_steel = make_mat(
            "MhSteel",
            (0.048, 0.052, 0.062),
            metallic=0.86,
            roughness=0.28,
            bump_scale=130.0,
            bump_strength=0.07,
        )
        m_concrete = make_mat("MhConc", (0.044, 0.042, 0.048), roughness=0.88, bump_scale=45.0, bump_strength=0.24)
        m_door_glow = make_mat(
            "MhGlow", (1.0, 0.34, 0.12), roughness=0.25, emission=(1.0, 0.34, 0.12), emission_strength=2.8
        )
        m_laser = make_mat(
            "MhLaser", (0.95, 0.02, 0.04), roughness=0.1, emission=(0.95, 0.02, 0.04), emission_strength=4.2
        )

        # Brushed gunmetal steel floor receding into the corridor
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 2.5, -0.05))
        floor = bpy.context.active_object
        floor.scale = (9.0, 20.0, 0.1)
        floor.data.materials.append(m_steel)

        # Repeating concrete corridor archways + slim warm doorway slits (no toy figures!)
        for idx, ay in enumerate((1.2, 3.8, 6.4, 9.0)):
            for side in (-1.0, 1.0):
                bpy.ops.mesh.primitive_cube_add(size=1.0, location=(side * 2.25, ay, 1.65))
                pillar = bpy.context.active_object
                pillar.scale = (0.80, 0.60, 3.4)
                pillar.data.materials.append(m_concrete)
                if idx in (0, 1, 2):
                    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(side * 1.82, ay + 1.15, 1.2))
                    strip = bpy.context.active_object
                    strip.scale = (0.04, 0.42, 2.2)
                    strip.data.materials.append(m_door_glow)
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, ay, 3.35))
            beam = bpy.context.active_object
            beam.scale = (5.3, 0.60, 0.65)
            beam.data.materials.append(m_concrete)

        # Sleek brushed-steel sniper/revolver cylinder resting dimly in mid-ground
        m_gun = make_mat("MhGun", (0.09, 0.095, 0.11), metallic=0.96, roughness=0.22)
        bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=0.42, depth=0.62, location=(0.68, 0.12, 0.42))
        cyl = bpy.context.active_object
        cyl.rotation_euler = (math.radians(82), 0.0, math.radians(-26))
        cyl.data.materials.append(m_gun)
        bpy.ops.object.shade_smooth()
        for k in range(6):
            ang = k * math.pi / 3.0
            bpy.ops.mesh.primitive_cylinder_add(
                vertices=20,
                radius=0.11,
                depth=0.66,
                location=(0.68 + math.cos(ang) * 0.24, 0.12, 0.42 + math.sin(ang) * 0.24),
            )
            hole = bpy.context.active_object
            hole.rotation_euler = cyl.rotation_euler
            hole.data.materials.append(make_mat(f"MhHole_{k}", (0.008, 0.008, 0.010), roughness=0.9))

        # Two hero photorealistic lathed 3D solid-brass revolver cartridges fully framed in center-left
        m_brass = make_mat("MhBrass", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.14)
        m_copper = make_mat("MhCopper", (0.88, 0.44, 0.22), metallic=0.98, roughness=0.16)
        m_primer = make_mat("MhPrimer", (0.82, 0.84, 0.88), metallic=0.96, roughness=0.18)

        def add_cartridge(name: str, loc: tuple[float, float, float], rot: tuple[float, float, float]) -> None:
            parent = bpy.data.objects.new(name, None)
            parent.location = loc
            parent.rotation_euler = rot
            scene.collection.objects.link(parent)

            casing_prof = [
                (0.0, 0.0),
                (0.145, 0.0),
                (0.145, 0.045),
                (0.118, 0.062),
                (0.128, 0.082),
                (0.122, 0.62),
                (0.112, 0.635),
                (0.0, 0.635),
            ]
            c = build_elliptical_profile(scene, f"{name}_C", 1.0, 1.0, casing_prof, m_brass, segs=48, closed=False)
            c.parent = parent
            bullet_prof = [
                (0.112, 0.62),
                (0.112, 0.74),
                (0.104, 0.84),
                (0.082, 0.92),
                (0.046, 0.97),
                (0.0, 0.99),
            ]
            b = build_elliptical_profile(scene, f"{name}_B", 1.0, 1.0, bullet_prof, m_copper, segs=48, closed=False)
            b.parent = parent
            bpy.ops.mesh.primitive_cylinder_add(vertices=24, radius=0.052, depth=0.014, location=(0.0, 0.0, 0.0))
            pr = bpy.context.active_object
            pr.data.materials.append(m_primer)
            pr.parent = parent

        add_cartridge("Round_1", (-0.82, -1.26, 0.145), (math.radians(90), 0.0, math.radians(-118)))
        add_cartridge("Round_2", (-0.18, -1.52, 0.145), (math.radians(90), 0.0, math.radians(-78)))

        # Crisp crimson tactical crosshair ring + thin laser line on gunmetal steel
        bpy.ops.mesh.primitive_torus_add(
            major_segments=48, minor_segments=12, major_radius=0.38, minor_radius=0.010, location=(0.56, -1.16, 0.012)
        )
        reticle = bpy.context.active_object
        reticle.data.materials.append(m_laser)
        for rx, ry, sx, sy in (
            (0.56, -1.16, 1.05, 0.012),
            (0.56, -1.16, 0.012, 1.05),
        ):
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(rx, ry, 0.010))
            xh = bpy.context.active_object
            xh.scale = (sx, sy, 0.008)
            xh.data.materials.append(m_laser)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=18, ring_count=12, radius=0.024, location=(0.56, -1.16, 0.018))
        dot = bpy.context.active_object
        dot.data.materials.append(m_laser)
        render_to(scene, "thumb_manhunt.png")

    # ========================== 9. BALANCE (TEIAI BLACK CARD) ========================== #
    def render_balance() -> None:
        scene = clear_scene(exposure=0.40)
        add_cam(scene, (-0.42, -4.65, 1.24), (0.04, 0.05, 0.56), lens=48.0, fstop=3.4)
        add_spot(
            scene,
            "BcSpot",
            (-1.6, -2.8, 4.4),
            (-0.1, 0.0, 0.58),
            energy=560.0,
            color=(1.0, 0.92, 0.78),
            spot_size_deg=54,
        )
        add_area(scene, "BcRim", (3.6, 1.8, 2.2), (0.2, 0.0, 0.5), energy=140.0, color=(0.82, 0.90, 1.0), size=2.8)
        add_area(scene, "BcWarm", (-3.2, -0.4, 1.4), (-0.5, 0.0, 0.55), energy=115.0, color=(1.0, 0.74, 0.30), size=2.2)

        # Dark luxury velvet stone surface
        m_velvet = make_mat("BcVelvet", (0.018, 0.018, 0.024), roughness=0.78, bump_scale=180.0, bump_strength=0.14)
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=8.5)
        link_mesh(scene, "Floor", bm, m_velvet, smooth=False)

        m_gold = make_mat("BcGold", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.16)
        m_groove = make_mat("BcGroove", (0.14, 0.09, 0.03), metallic=0.65, roughness=0.42)
        m_titanium = make_mat(
            "BcTi", (0.06, 0.064, 0.078), metallic=0.94, roughness=0.28, aniso_stretch=(0.25, 40.0, 1.0)
        )

        # Propped 3D Teiai Black Card assembly
        card_grp = bpy.data.objects.new("BlackCardGroup", None)
        card_grp.location = (-0.02, 0.08, 0.72)
        card_grp.rotation_euler = (math.radians(66), math.radians(-8), math.radians(16))
        scene.collection.objects.link(card_grp)

        face_obj = add_textured_card(
            scene,
            "BlackCardFace",
            TEX_DIR / "blackcard_face.png",
            2.42,
            1.52,
            0.055,
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            edge_mat=m_gold,
            metallic=0.68,
            roughness=0.24,
            coat=0.70,
            emission_strength=0.14,
        )
        face_obj.parent = card_grp

        # Real 3D Gold EMV IC Chip seated on the left-middle of the card face
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(-0.74, -0.02, 0.036))
        chip = bpy.context.active_object
        chip.scale = (0.42, 0.32, 0.028)
        bev = chip.modifiers.new("Bevel", type="BEVEL")
        bev.width = 0.06
        bev.segments = 4
        bpy.ops.object.modifier_apply(modifier="Bevel")
        chip.data.materials.append(m_gold)
        bpy.ops.object.shade_smooth()
        chip.parent = card_grp

        for gx, gy, sx, sy in (
            (-0.08, 0.0, 0.015, 0.28),
            (0.08, 0.0, 0.015, 0.28),
            (-0.14, 0.07, 0.12, 0.015),
            (-0.14, -0.07, 0.12, 0.015),
            (0.14, 0.07, 0.12, 0.015),
            (0.14, -0.07, 0.12, 0.015),
            (0.0, 0.0, 0.15, 0.015),
        ):
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(-0.74 + gx, -0.02 + gy, 0.052))
            gr = bpy.context.active_object
            gr.scale = (sx, sy, 0.012)
            gr.data.materials.append(m_groove)
            gr.parent = card_grp

        # Flanking brushed-gold bullion ingots & titanium bar
        for ix, iy, iz, yaw, mat_i in (
            (1.62, 0.32, 0.14, math.radians(-22), m_gold),
            (1.78, 0.42, 0.38, math.radians(-16), m_gold),
            (-1.68, 0.52, 0.14, math.radians(24), m_titanium),
        ):
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(ix, iy, iz))
            ing = bpy.context.active_object
            ing.scale = (1.10, 0.48, 0.24)
            bev_i = ing.modifiers.new("Bevel", type="BEVEL")
            bev_i.width = 0.05
            bev_i.segments = 3
            bpy.ops.object.modifier_apply(modifier="Bevel")
            ing.rotation_euler = (0.0, 0.0, yaw)
            ing.data.materials.append(mat_i)
            bpy.ops.object.shade_smooth()

        cm = make_chip_mats()
        add_chip_stack(scene, "BcCh", 1.38, -0.62, 0.0, 6, cm, "gold", radius=0.24, seed=77)
        render_to(scene, "thumb_balance.png")

    tasks = {
        "blackjack": render_blackjack,
        "slot": render_slot,
        "chinchiro": render_chinchiro,
        "pachinko": render_pachinko,
        "poker": render_poker,
        "ecard": render_ecard,
        "chinchiro_table": render_chinchiro_table,
        "manhunt": render_manhunt,
        "balance": render_balance,
    }
    for name, fn in tasks.items():
        if only is None or name in only:
            fn()


if __name__ == "__main__":
    if "--prep-textures" in sys.argv:
        _prep_textures()
    elif "--finalize" in sys.argv:
        _finalize_outputs()
    else:
        _run_blender()
