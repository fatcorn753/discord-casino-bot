#!/usr/bin/env python3
"""帝愛・地下カジノ用 Blender PBR 3D 素材を Cycles で焼き込むビルドスクリプト。

使い方:
    /Applications/Blender.app/Contents/MacOS/Blender --background --python scripts/build_3d_assets.py
    # 続けて Pillow でステージ画像を JPEG (q=93, 4:4:4)、透過スプライトを最適 PNG へ変換:
    uv run python scripts/build_3d_assets.py --optimize-only

依存:
    Blender 5.x (Cycles / Metal GPU または CPU) + 最適化パスのみ Pillow。
    生成済み素材は assets/visual/3d/ に同梱し、本番ランタイムは Pillow のみで動作する。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "visual" / "3d"

WHEEL_ORDER: tuple[int, ...] = (
    0,
    32,
    15,
    19,
    4,
    21,
    2,
    25,
    17,
    34,
    6,
    27,
    13,
    36,
    11,
    30,
    8,
    23,
    10,
    5,
    24,
    16,
    33,
    1,
    20,
    14,
    31,
    9,
    22,
    18,
    29,
    7,
    28,
    12,
    35,
    3,
    26,
)
RED_NUMBERS = frozenset({1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36})

PIPS: dict[int, tuple[tuple[float, float], ...]] = {
    1: ((0.0, 0.0),),
    2: ((-0.34, 0.34), (0.34, -0.34)),
    3: ((-0.34, 0.34), (0.0, 0.0), (0.34, -0.34)),
    4: ((-0.34, 0.34), (0.34, 0.34), (-0.34, -0.34), (0.34, -0.34)),
    5: ((-0.34, 0.34), (0.34, 0.34), (0.0, 0.0), (-0.34, -0.34), (0.34, -0.34)),
    6: ((-0.34, 0.37), (0.34, 0.37), (-0.34, 0.0), (0.34, 0.0), (-0.34, -0.37), (0.34, -0.37)),
}


def _optimize_outputs() -> None:
    """Blender が出力した一時 PNG を、ステージ用 JPEG 4:4:4 と最適透過 PNG へ仕上げる。"""
    from PIL import Image

    raw_stages = [
        ("stage_blackjack_3d.png", "stage_blackjack_3d.jpg"),
        ("stage_ecard_3d.png", "stage_ecard_3d.jpg"),
        ("balance_metal_bg.png", "balance_metal_bg.jpg"),
    ]
    for src_name, dst_name in raw_stages:
        src = OUT / src_name
        if not src.exists():
            continue
        dst = OUT / dst_name
        img = Image.open(src).convert("RGB")
        img.save(dst, format="JPEG", quality=93, subsampling=0, optimize=True)
        src.unlink()
        print(f"Optimized stage -> {dst.name} ({dst.stat().st_size // 1024} KB)")

    for png in sorted(OUT.glob("*.png")):
        img = Image.open(png).convert("RGBA")
        img.save(png, format="PNG", optimize=True, compress_level=9)
    total = sum(p.stat().st_size for p in OUT.iterdir() if p.is_file())
    print(f"Total assets/visual/3d size: {total / 1024:.1f} KB")


def _run_blender() -> None:
    import bmesh
    import bpy
    from mathutils import Vector

    OUT.mkdir(parents=True, exist_ok=True)

    def px_to_bu(px: float, py: float, w: int, h: int) -> tuple[float, float]:
        return ((px - w / 2.0) / 100.0, (h / 2.0 - py) / 100.0)

    def clear_scene() -> Any:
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
        scene.view_settings.exposure = 0.0
        world = bpy.data.worlds.new("TeiaiStudio")
        scene.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg is not None:
            bg.inputs["Color"].default_value = (0.04, 0.036, 0.032, 1.0)
            bg.inputs["Strength"].default_value = 0.45
        return scene

    def setup_render(scene: Any, width: int, height: int, samples: int, *, transparent: bool) -> None:
        scene.render.resolution_x = width
        scene.render.resolution_y = height
        scene.render.resolution_percentage = 100
        scene.render.film_transparent = transparent
        scene.cycles.samples = samples
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA" if transparent else "RGB"
        scene.render.image_settings.compression = 6

    def render_to(scene: Any, filename: str) -> None:
        out_path = OUT / filename
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True)
        print(f"Rendered {filename} ({out_path.stat().st_size // 1024} KB)")

    def add_ortho_cam(scene: Any, width: int, height: int, *, z: float = 10.0) -> Any:
        cam_data = bpy.data.cameras.new("OrthoCam")
        cam_data.type = "ORTHO"
        cam_data.sensor_fit = "HORIZONTAL"
        cam_data.ortho_scale = width / 100.0
        cam_data.clip_start = 0.1
        cam_data.clip_end = 50.0
        cam_obj = bpy.data.objects.new("OrthoCam", cam_data)
        scene.collection.objects.link(cam_obj)
        cam_obj.location = (0.0, 0.0, z)
        cam_obj.rotation_euler = (0.0, 0.0, 0.0)
        scene.camera = cam_obj
        return cam_obj

    def look_at(obj: Any, target: tuple[float, float, float]) -> None:
        direction = Vector(target) - obj.location
        rot_quat = direction.to_track_quat("-Z", "Y")
        obj.rotation_euler = rot_quat.to_euler()

    def add_persp_cam(
        scene: Any, loc: tuple[float, float, float], target: tuple[float, float, float], *, lens: float = 65.0
    ) -> Any:
        cam_data = bpy.data.cameras.new("PerspCam")
        cam_data.type = "PERSP"
        cam_data.lens = lens
        cam_obj = bpy.data.objects.new("PerspCam", cam_data)
        scene.collection.objects.link(cam_obj)
        cam_obj.location = loc
        look_at(cam_obj, target)
        scene.camera = cam_obj
        return cam_obj

    def add_area_light(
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
        ldata = bpy.data.lights.new(name, type="AREA")
        ldata.energy = energy
        ldata.color = color
        if size_y is not None:
            ldata.shape = "RECTANGLE"
            ldata.size = size
            ldata.size_y = size_y
        else:
            ldata.shape = "DISK"
            ldata.size = size
        lobj = bpy.data.objects.new(name, ldata)
        scene.collection.objects.link(lobj)
        lobj.location = loc
        look_at(lobj, target)
        return lobj

    def add_studio_rig(scene: Any, *, scale: float = 1.0, key_energy: float = 280.0) -> None:
        add_area_light(
            scene,
            "KeyWarm",
            (-1.2 * scale, 1.5 * scale, 5.2 * scale),
            (0.0, 0.0, 0.0),
            energy=key_energy,
            color=(1.0, 0.91, 0.75),
            size=3.8 * scale,
        )
        add_area_light(
            scene,
            "RimCool",
            (2.8 * scale, 2.2 * scale, 3.0 * scale),
            (0.0, 0.0, 0.0),
            energy=key_energy * 0.55,
            color=(0.90, 0.95, 1.0),
            size=3.0 * scale,
        )
        add_area_light(
            scene,
            "FillAmber",
            (-2.6 * scale, -2.4 * scale, 2.4 * scale),
            (0.0, 0.0, 0.0),
            energy=key_energy * 0.35,
            color=(1.0, 0.77, 0.44),
            size=3.2 * scale,
        )

    def make_mat(
        name: str,
        color: tuple[float, float, float],
        *,
        metallic: float = 0.0,
        roughness: float = 0.35,
        coat: float = 0.0,
        coat_roughness: float = 0.06,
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
        segs: int = 128,
        closed: bool = True,
    ) -> Any:
        bm = bmesh.new()
        rings: list[list[Any]] = []
        cx, cy = center_xy
        for i in range(segs):
            ang = 2.0 * math.pi * i / segs
            ca, sa = math.cos(ang), math.sin(ang)
            ring = [bm.verts.new((cx + r * rx_scale * ca, cy + r * ry_scale * sa, z)) for r, z in profile]
            rings.append(ring)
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
        def rr_pts(box: tuple[float, float, float, float], rad: float, steps: int = 10) -> list[tuple[float, float]]:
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
        bevel = 0.045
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

    # ------------------------- 1. Poker Oval Table ------------------------- #
    def render_poker_table() -> None:
        scene = clear_scene()
        setup_render(scene, 960, 560, 64, transparent=True)
        add_ortho_cam(scene, 960, 560)
        add_studio_rig(scene, scale=2.2, key_energy=950.0)
        cx, cy = px_to_bu(480, 291, 960, 560)
        # Emerald felt base
        mat_felt = make_mat("PokerFelt", (0.018, 0.145, 0.095), roughness=0.88, bump_scale=160.0, bump_strength=0.14)
        bm = bmesh.new()
        verts = []
        for i in range(128):
            ang = 2.0 * math.pi * i / 128
            verts.append(bm.verts.new((cx + 3.99 * math.cos(ang), cy + 1.32 * math.sin(ang), 0.0)))
        bm.faces.new(verts)
        link_mesh(scene, "Felt", bm, mat_felt, smooth=False)

        # Padded leather rail
        mat_rail = make_mat(
            "PokerRail",
            (0.095, 0.036, 0.024),
            roughness=0.34,
            coat=0.45,
            coat_roughness=0.18,
            bump_scale=75.0,
            bump_strength=0.06,
        )
        rail_prof = [
            (0.92, 0.0),
            (0.925, 0.10),
            (0.94, 0.22),
            (0.968, 0.27),
            (1.0, 0.25),
            (1.02, 0.16),
            (1.025, 0.02),
            (0.92, 0.0),
        ]
        build_elliptical_profile(scene, "Rail", 4.10, 1.44, rail_prof, mat_rail, center_xy=(cx, cy), segs=128)

        # Inlaid brushed brass ring
        mat_brass = make_mat("Brass", (0.86, 0.65, 0.22), metallic=0.96, roughness=0.22)
        brass_prof = [(0.985, 0.01), (0.985, 0.065), (1.0, 0.075), (1.015, 0.065), (1.015, 0.01)]
        build_elliptical_profile(scene, "BrassTrim", 3.86, 1.24, brass_prof, mat_brass, center_xy=(cx, cy), segs=128)
        render_to(scene, "poker_table_3d.png")

    # ------------------------- 2. Chinchiro Bowl ------------------------- #
    def render_chinchiro_bowl() -> None:
        scene = clear_scene()
        setup_render(scene, 420, 420, 72, transparent=True)
        add_ortho_cam(scene, 420, 420)
        add_area_light(
            scene, "BowlKey", (-1.8, 1.9, 5.2), (0.0, 0.0, -0.3), energy=340.0, color=(1.0, 0.90, 0.74), size=4.6
        )
        add_area_light(
            scene, "BowlRim", (2.4, -1.8, 3.8), (0.0, 0.0, 0.0), energy=120.0, color=(0.94, 0.96, 1.0), size=4.2
        )

        mat_vermilion = make_mat("UrushiRed", (0.24, 0.022, 0.025), roughness=0.22, coat=0.75, coat_roughness=0.14)
        mat_black = make_mat("UrushiBlack", (0.022, 0.018, 0.018), roughness=0.14, coat=1.0, coat_roughness=0.06)
        mat_gold = make_mat("GoldRim", (0.92, 0.70, 0.22), metallic=0.98, roughness=0.18)

        # Interior vermilion curve (solid bottom cap — zero pinhole!)
        inner_prof = [
            (0.0, -0.82),
            (0.42, -0.80),
            (0.86, -0.71),
            (1.22, -0.53),
            (1.48, -0.26),
            (1.62, 0.04),
            (1.67, 0.20),
            (1.63, 0.22),
            (1.57, 0.06),
            (1.41, -0.28),
            (1.12, -0.58),
            (0.0, -0.86),
        ]
        build_elliptical_profile(scene, "InnerBowl", 1.0, 1.0, inner_prof, mat_vermilion, segs=128, closed=False)

        # Outer black lacquer rim
        outer_prof = [
            (1.65, 0.16),
            (1.68, 0.23),
            (1.80, 0.23),
            (1.89, 0.12),
            (1.90, -0.10),
            (1.66, -0.10),
        ]
        build_elliptical_profile(scene, "OuterRim", 1.0, 1.0, outer_prof, mat_black, segs=128)

        # Gold lip ring
        gold_prof = [(1.685, 0.225), (1.70, 0.258), (1.78, 0.258), (1.795, 0.225)]
        build_elliptical_profile(scene, "GoldLip", 1.0, 1.0, gold_prof, mat_gold, segs=128)
        render_to(scene, "chinchiro_bowl_3d.png")

    # ------------------------- 3. Roulette Wheel & Ball ------------------------- #
    def render_roulette_wheel() -> None:
        scene = clear_scene()
        setup_render(scene, 512, 512, 72, transparent=True)
        add_ortho_cam(scene, 512, 512)
        add_area_light(
            scene, "WhKey", (-1.8, 2.0, 5.0), (0.0, 0.0, 0.0), energy=520.0, color=(1.0, 0.92, 0.78), size=3.4
        )
        add_area_light(
            scene, "WhRim", (2.6, -2.1, 3.6), (0.0, 0.0, 0.0), energy=260.0, color=(0.94, 0.96, 1.0), size=2.8
        )

        mat_mahog = make_mat(
            "Mahogany",
            (0.145, 0.048, 0.022),
            roughness=0.22,
            coat=0.85,
            coat_roughness=0.10,
            bump_scale=28.0,
            bump_strength=0.05,
        )
        mat_track = make_mat("Track", (0.075, 0.032, 0.018), roughness=0.20, coat=0.7, coat_roughness=0.12)
        mat_brass = make_mat("WheelBrass", (0.90, 0.68, 0.22), metallic=0.98, roughness=0.18)
        mat_green = make_mat("PktGreen", (0.02, 0.26, 0.11), roughness=0.35, coat=0.4)
        mat_red = make_mat("PktRed", (0.48, 0.032, 0.052), roughness=0.35, coat=0.4)
        mat_black = make_mat("PktBlack", (0.025, 0.025, 0.032), roughness=0.32, coat=0.5)

        # Outer mahogany bowl
        bowl_prof = [
            (2.02, -0.04),
            (2.04, 0.04),
            (2.31, 0.26),
            (2.43, 0.28),
            (2.47, 0.18),
            (2.47, -0.10),
            (2.02, -0.10),
        ]
        build_elliptical_profile(scene, "OuterBowl", 1.0, 1.0, bowl_prof, mat_mahog, segs=128)
        # Outer brass trim ring & inner brass track ring
        build_elliptical_profile(
            scene, "LipBrass", 1.0, 1.0, [(2.39, 0.26), (2.41, 0.305), (2.46, 0.305), (2.47, 0.26)], mat_brass, segs=128
        )
        build_elliptical_profile(
            scene, "MidBrass", 1.0, 1.0, [(2.01, 0.02), (2.02, 0.09), (2.06, 0.09), (2.07, 0.02)], mat_brass, segs=128
        )
        build_elliptical_profile(
            scene, "ConeBrass", 1.0, 1.0, [(1.38, 0.02), (1.39, 0.10), (1.43, 0.10), (1.44, 0.02)], mat_brass, segs=128
        )

        # 8 diamond ball deflectors along the track
        for k in range(8):
            ang = k * (math.pi / 4.0) + math.pi / 8.0
            bm = bmesh.new()
            bmesh.ops.create_cube(bm, size=0.11)
            obj = link_mesh(scene, f"Deflector_{k}", bm, mat_brass, smooth=False)
            obj.scale = (0.65, 1.15, 0.55)
            obj.location = (math.cos(ang) * 2.19, math.sin(ang) * 2.19, 0.19)
            obj.rotation_euler = (0.0, 0.0, ang + math.pi / 4.0)

        # 37 pockets (green 0 at 12 o'clock, clockwise!) + raised brass fret bars
        step = 2.0 * math.pi / 37.0
        for idx, num in enumerate(WHEEL_ORDER):
            mid = math.pi / 2.0 - idx * step
            a0 = mid + step * 0.5
            a1 = mid - step * 0.5
            pmat = mat_green if num == 0 else (mat_red if num in RED_NUMBERS else mat_black)
            bm = bmesh.new()
            v = [
                bm.verts.new((1.43 * math.cos(a0), 1.43 * math.sin(a0), -0.02)),
                bm.verts.new((2.02 * math.cos(a0), 2.02 * math.sin(a0), 0.03)),
                bm.verts.new((2.02 * math.cos(a1), 2.02 * math.sin(a1), 0.03)),
                bm.verts.new((1.43 * math.cos(a1), 1.43 * math.sin(a1), -0.02)),
            ]
            bm.faces.new(v)
            link_mesh(scene, f"Pocket_{num}", bm, pmat, smooth=False)

            # Raised thin brass fret bar dividing each pocket
            bm_f = bmesh.new()
            bmesh.ops.create_cube(bm_f, size=1.0)
            fret = link_mesh(scene, f"Fret_{idx}", bm_f, mat_brass, smooth=False)
            fret.scale = (0.29, 0.018, 0.055)
            fret.location = (math.cos(a0) * 1.56, math.sin(a0) * 1.56, 0.018)
            fret.rotation_euler = (0.0, 0.0, a0)

        # Inner dark trough rim below pockets for depth
        build_elliptical_profile(
            scene,
            "InnerTrack",
            1.0,
            1.0,
            [(1.68, -0.01), (1.69, 0.032), (1.72, 0.032), (1.73, -0.01)],
            mat_track,
            segs=128,
        )

        # Central mahogany beveled cone
        cone_prof = [(0.02, 0.36), (0.52, 0.28), (1.16, 0.14), (1.39, 0.03), (1.39, -0.05), (0.02, -0.05)]
        build_elliptical_profile(scene, "CenterCone", 1.0, 1.0, cone_prof, mat_mahog, segs=128, closed=False)

        # Spun-brass 4-spoke turret hub + finials
        bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=24, radius=0.44, location=(0.0, 0.0, 0.30))
        hub = bpy.context.active_object
        hub.scale = (1.0, 1.0, 0.55)
        hub.data.materials.append(mat_brass)
        bpy.ops.object.shade_smooth()

        for k in range(4):
            ang = math.pi / 4.0 + k * (math.pi / 2.0)
            bpy.ops.mesh.primitive_cylinder_add(
                vertices=24, radius=0.048, depth=1.02, location=(math.cos(ang) * 0.52, math.sin(ang) * 0.52, 0.42)
            )
            arm = bpy.context.active_object
            arm.rotation_euler = (0.0, math.pi / 2.0, ang)
            arm.data.materials.append(mat_brass)
            bpy.ops.object.shade_smooth()

            bpy.ops.mesh.primitive_uv_sphere_add(
                segments=24, ring_count=16, radius=0.105, location=(math.cos(ang) * 1.02, math.sin(ang) * 1.02, 0.42)
            )
            fin = bpy.context.active_object
            fin.data.materials.append(mat_brass)
            bpy.ops.object.shade_smooth()

        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=0.14, location=(0.0, 0.0, 0.58))
        top_fin = bpy.context.active_object
        top_fin.data.materials.append(mat_brass)
        bpy.ops.object.shade_smooth()

        render_to(scene, "roulette_wheel_3d.png")

    def render_roulette_ball() -> None:
        scene = clear_scene()
        setup_render(scene, 64, 64, 48, transparent=True)
        add_ortho_cam(scene, 64, 64, z=4.0)
        add_area_light(scene, "BKey", (-0.8, 0.9, 2.2), (0.0, 0.0, 0.0), energy=45.0, color=(1.0, 0.96, 0.88), size=1.2)
        add_area_light(scene, "BRim", (1.2, -0.8, 1.5), (0.0, 0.0, 0.0), energy=20.0, color=(0.90, 0.95, 1.0), size=1.0)
        mat_ball = make_mat("PearlBall", (0.95, 0.93, 0.88), roughness=0.05, coat=1.0, coat_roughness=0.02)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=24, radius=0.25, location=(0.0, 0.0, 0.0))
        ball = bpy.context.active_object
        ball.data.materials.append(mat_ball)
        bpy.ops.object.shade_smooth()
        render_to(scene, "roulette_ball_3d.png")

    # ------------------------- 4. 3D PBR Dice (5x6) ------------------------- #
    def render_all_dice() -> None:
        materials_spec: dict[str, dict[str, Any]] = {
            "ivory": {
                "body": ((0.88, 0.82, 0.68), {"roughness": 0.24, "coat": 0.45, "coat_roughness": 0.16}),
                "pip": ((0.032, 0.028, 0.028), {"roughness": 0.30, "coat": 0.35}),
                "one": ((0.58, 0.020, 0.038), {"roughness": 0.30, "coat": 0.35, "coat_roughness": 0.2}),
            },
            "gold": {
                "body": ((0.88, 0.63, 0.16), {"metallic": 0.98, "roughness": 0.24, "coat": 0.15}),
                "pip": ((0.06, 0.032, 0.010), {"roughness": 0.36, "metallic": 0.1}),
                "one": ((0.58, 0.020, 0.034), {"roughness": 0.28, "coat": 0.35}),
            },
            "ruby": {
                "body": (
                    (0.56, 0.025, 0.052),
                    {"roughness": 0.14, "transmission": 0.58, "ior": 1.56, "coat": 0.6, "coat_roughness": 0.14},
                ),
                "pip": ((0.96, 0.93, 0.88), {"roughness": 0.28, "coat": 0.3}),
                "one": ((0.98, 0.78, 0.22), {"metallic": 0.96, "roughness": 0.22}),
            },
            "obsidian": {
                "body": ((0.042, 0.045, 0.058), {"roughness": 0.28, "coat": 0.45, "coat_roughness": 0.18}),
                "pip": ((0.90, 0.68, 0.22), {"metallic": 0.96, "roughness": 0.22}),
                "one": (
                    (0.72, 0.04, 0.08),
                    {"roughness": 0.28, "coat": 0.35, "emission": (0.5, 0.03, 0.05), "emission_strength": 0.15},
                ),
            },
            "frost": {
                "body": (
                    (0.58, 0.80, 0.94),
                    {"roughness": 0.26, "transmission": 0.45, "ior": 1.31, "coat": 0.5, "coat_roughness": 0.16},
                ),
                "pip": ((0.04, 0.11, 0.24), {"roughness": 0.28, "coat": 0.3}),
                "one": ((0.64, 0.03, 0.07), {"roughness": 0.28, "coat": 0.35}),
            },
        }
        side_pips_map = {1: (2, 3), 2: (1, 4), 3: (2, 5), 4: (2, 6), 5: (1, 3), 6: (2, 3)}
        for mat_name, spec in materials_spec.items():
            for face in range(1, 7):
                scene = clear_scene()
                setup_render(scene, 140, 140, 48, transparent=True)
                add_persp_cam(scene, (0.55, -1.25, 4.15), (0.0, 0.0, 0.0), lens=65.0)
                add_area_light(
                    scene, "DKey", (-2.2, 2.0, 4.8), (0.0, 0.0, 0.0), energy=190.0, color=(1.0, 0.92, 0.78), size=5.2
                )
                add_area_light(
                    scene, "DRim", (2.8, 1.8, 3.2), (0.0, 0.0, 0.0), energy=105.0, color=(0.90, 0.95, 1.0), size=4.6
                )
                add_area_light(
                    scene, "DFill", (-2.4, -2.4, 2.8), (0.0, 0.0, 0.0), energy=65.0, color=(1.0, 0.78, 0.46), size=4.4
                )
                m_body = make_mat(f"Die_{mat_name}", spec["body"][0], **spec["body"][1])
                m_pip = make_mat(f"Pip_{mat_name}", spec["pip"][0], **spec["pip"][1])
                m_one = make_mat(f"One_{mat_name}", spec["one"][0], **spec["one"][1])

                bpy.ops.mesh.primitive_cube_add(size=1.36, location=(0.0, 0.0, 0.0))
                cube = bpy.context.active_object
                cube.data.materials.append(m_body)
                bev = cube.modifiers.new("Bevel", type="BEVEL")
                bev.width = 0.18
                bev.segments = 5
                bev.limit_method = "NONE"
                bpy.ops.object.modifier_apply(modifier="Bevel")
                bpy.ops.object.shade_smooth()

                # Top face (+Z) recessed enamel pip discs
                p_r = 0.22 if face == 1 else 0.135
                p_mat = m_one if face == 1 else m_pip
                for px, py in PIPS[face]:
                    bpy.ops.mesh.primitive_uv_sphere_add(
                        segments=24, ring_count=12, radius=p_r, location=(px, py, 0.678)
                    )
                    pip = bpy.context.active_object
                    pip.scale = (1.0, 1.0, 0.18)
                    pip.data.materials.append(p_mat)
                    bpy.ops.object.shade_smooth()

                # Subtle adjacent side pips on -Y and +X faces for 3D authenticity
                front_n, right_n = side_pips_map[face]
                sr = 0.125
                for px, pz in PIPS[front_n]:
                    bpy.ops.mesh.primitive_uv_sphere_add(
                        segments=16, ring_count=8, radius=sr, location=(px, -0.678, pz)
                    )
                    sp = bpy.context.active_object
                    sp.scale = (1.0, 0.18, 1.0)
                    sp.data.materials.append(m_one if front_n == 1 else m_pip)
                    bpy.ops.object.shade_smooth()
                for py, pz in PIPS[right_n]:
                    bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=8, radius=sr, location=(0.678, py, pz))
                    sp = bpy.context.active_object
                    sp.scale = (0.18, 1.0, 1.0)
                    sp.data.materials.append(m_one if right_n == 1 else m_pip)
                    bpy.ops.object.shade_smooth()

                render_to(scene, f"dice_{mat_name}_{face}.png")

    # ------------------------- 5. 3D Casino Chips ------------------------- #
    def render_chips() -> None:
        specs = {
            "chip_gold_3d.png": ((0.38, 0.27, 0.08), (0.94, 0.72, 0.24), (0.98, 0.90, 0.64), 0.55),
            "chip_crimson_3d.png": ((0.50, 0.036, 0.060), (0.92, 0.70, 0.22), (0.96, 0.92, 0.84), 0.0),
            "chip_obsidian_3d.png": ((0.055, 0.060, 0.080), (0.88, 0.66, 0.24), (0.92, 0.86, 0.72), 0.15),
        }
        for fname, (body_c, rim_c, inlay_c, body_metal) in specs.items():
            scene = clear_scene()
            setup_render(scene, 128, 128, 48, transparent=True)
            add_persp_cam(scene, (0.0, -2.55, 3.65), (0.0, 0.0, 0.0), lens=65.0)
            add_studio_rig(scene, scale=1.2, key_energy=240.0)

            m_body = make_mat("ChipBody", body_c, metallic=body_metal, roughness=0.30, coat=0.40, coat_roughness=0.16)
            m_rim = make_mat("ChipRim", rim_c, metallic=0.96, roughness=0.20)
            m_inlay = make_mat("ChipInlay", inlay_c, roughness=0.28, coat=0.4)

            prof = [(0.0, -0.09), (0.94, -0.09), (1.0, -0.055), (1.0, 0.055), (0.94, 0.09), (0.0, 0.09)]
            build_elliptical_profile(scene, "ChipDisc", 1.0, 1.0, prof, m_body, segs=96, closed=False)
            # Raised brass ring
            build_elliptical_profile(
                scene,
                "ChipRing",
                1.0,
                1.0,
                [(0.62, 0.075), (0.63, 0.105), (0.72, 0.105), (0.73, 0.075)],
                m_rim,
                segs=96,
            )
            # 8 flush edge stripe markers
            for k in range(8):
                ang = k * math.pi / 4.0
                bm = bmesh.new()
                bmesh.ops.create_cube(bm, size=1.0)
                st = link_mesh(scene, f"Stripe_{k}", bm, m_inlay, smooth=False)
                st.scale = (0.14, 0.22, 0.155)
                st.location = (math.cos(ang) * 0.935, math.sin(ang) * 0.935, 0.012)
                st.rotation_euler = (0.0, 0.0, ang)

            render_to(scene, fname)

    # ------------------------- 6. Slot 3D Cabinet & Drums ------------------------- #
    def render_slot_cabinet() -> None:
        scene = clear_scene()
        setup_render(scene, 960, 540, 64, transparent=True)
        add_ortho_cam(scene, 960, 540)
        add_studio_rig(scene, scale=2.2, key_energy=820.0)

        mat_mahog = make_mat("SlotMahog", (0.11, 0.042, 0.022), roughness=0.26, coat=0.75, coat_roughness=0.10)
        mat_brass = make_mat("SlotBrass", (0.88, 0.66, 0.22), metallic=0.96, roughness=0.20)
        mat_well = make_mat("SlotWell", (0.018, 0.015, 0.018), roughness=0.45)
        mat_drum = make_mat("SlotDrum", (0.93, 0.88, 0.76), roughness=0.24, coat=0.55, coat_roughness=0.12)

        ox0, oy1 = px_to_bu(156, 82, 960, 540)
        ox1, oy0 = px_to_bu(804, 438, 960, 540)
        ix0, iy1 = px_to_bu(168, 94, 960, 540)
        ix1, iy0 = px_to_bu(792, 426, 960, 540)
        build_rounded_rect_frame(
            scene, "OuterBezel", (ox0, oy0, ox1, oy1), (ix0, iy0, ix1, iy1), 0.0, 0.24, 0.22, 0.14, mat_mahog
        )
        build_rounded_rect_frame(
            scene,
            "BrassBezel",
            (ox0 - 0.04, oy0 - 0.04, ox1 + 0.04, oy1 + 0.04),
            (ox0 + 0.03, oy0 + 0.03, ox1 - 0.03, oy1 - 0.03),
            0.0,
            0.27,
            0.24,
            0.20,
            mat_brass,
        )

        # Recessed dark backing plate
        bm_w = bmesh.new()
        bm_w.faces.new(
            [
                bm_w.verts.new((ix0, iy0, 0.01)),
                bm_w.verts.new((ix1, iy0, 0.01)),
                bm_w.verts.new((ix1, iy1, 0.01)),
                bm_w.verts.new((ix0, iy1, 0.01)),
            ]
        )
        link_mesh(scene, "WellBack", bm_w, mat_well, smooth=False)

        # 3x3 curved cylindrical ivory reel drums aligned to exact Pillow coordinates
        cw, ch, gap_x, gap_y = 186, 96, 18, 12
        grid_x, grid_y = 184, 104
        for row in range(3):
            for col in range(3):
                px0 = grid_x + col * (cw + gap_x)
                py0 = grid_y + row * (ch + gap_y)
                bx0, by1 = px_to_bu(px0, py0, 960, 540)
                bx1, by0 = px_to_bu(px0 + cw, py0 + ch, 960, 540)
                cy_ = (by0 + by1) * 0.5
                rad_y = (by1 - by0) * 0.5
                bm_d = bmesh.new()
                steps = 20
                left_vs = []
                right_vs = []
                for s in range(steps + 1):
                    t = -1.0 + 2.0 * s / steps
                    yy = cy_ + t * rad_y
                    zz = 0.04 + 0.14 * math.sqrt(max(0.0, 1.0 - t * t))
                    left_vs.append(bm_d.verts.new((bx0 + 0.02, yy, zz)))
                    right_vs.append(bm_d.verts.new((bx1 - 0.02, yy, zz)))
                for s in range(steps):
                    bm_d.faces.new((left_vs[s], right_vs[s], right_vs[s + 1], left_vs[s + 1]))
                link_mesh(scene, f"Drum_{row}_{col}", bm_d, mat_drum, smooth=True)
                build_rounded_rect_frame(
                    scene,
                    f"CellRim_{row}_{col}",
                    (bx0 - 0.025, by0 - 0.025, bx1 + 0.025, by1 + 0.025),
                    (bx0 + 0.02, by0 + 0.02, bx1 - 0.02, by1 - 0.02),
                    0.02,
                    0.19,
                    0.10,
                    0.07,
                    mat_brass,
                )

        render_to(scene, "slot_cabinet_3d.png")

    # ------------------------- 7. Pachinko 3D Cabinet ------------------------- #
    def render_pachinko_cabinet() -> None:
        scene = clear_scene()
        setup_render(scene, 960, 540, 64, transparent=True)
        add_ortho_cam(scene, 960, 540)
        add_studio_rig(scene, scale=2.2, key_energy=820.0)

        mat_chrome = make_mat("PachChrome", (0.14, 0.145, 0.175), metallic=0.92, roughness=0.22)
        mat_brass = make_mat("PachBrass", (0.88, 0.66, 0.22), metallic=0.96, roughness=0.20)
        mat_glass = make_mat("PachGlass", (0.012, 0.010, 0.018), roughness=0.58, coat=0.12, coat_roughness=0.38)

        # LCD outer bezel matching (112, 124, 848, 412)
        ox0, oy1 = px_to_bu(100, 114, 960, 540)
        ox1, oy0 = px_to_bu(860, 422, 960, 540)
        ix0, iy1 = px_to_bu(116, 128, 960, 540)
        ix1, iy0 = px_to_bu(844, 408, 960, 540)
        build_rounded_rect_frame(
            scene, "LcdBezel", (ox0, oy0, ox1, oy1), (ix0, iy0, ix1, iy1), 0.0, 0.22, 0.22, 0.14, mat_chrome
        )
        build_rounded_rect_frame(
            scene,
            "LcdBrassTrim",
            (ox0 + 0.06, oy0 + 0.06, ox1 - 0.06, oy1 - 0.06),
            (ix0 - 0.03, iy0 - 0.03, ix1 + 0.03, iy1 + 0.03),
            0.0,
            0.25,
            0.18,
            0.15,
            mat_brass,
        )
        bm_s = bmesh.new()
        bm_s.faces.new(
            [
                bm_s.verts.new((ix0, iy0, 0.01)),
                bm_s.verts.new((ix1, iy0, 0.01)),
                bm_s.verts.new((ix1, iy1, 0.01)),
                bm_s.verts.new((ix0, iy1, 0.01)),
            ]
        )
        link_mesh(scene, "LcdGlass", bm_s, mat_glass, smooth=False)

        # Side LED tube metallic housings centered at x=64 and x=896
        for px_c, side_name in ((64, "L"), (896, "R")):
            bx, by = px_to_bu(px_c, 270, 960, 540)
            build_rounded_rect_frame(
                scene,
                f"LedHousing_{side_name}",
                (bx - 0.14, by - 2.02, bx + 0.14, by + 2.02),
                (bx - 0.07, by - 1.92, bx + 0.07, by + 1.92),
                0.0,
                0.18,
                0.12,
                0.06,
                mat_chrome,
            )

        # 4 orb sockets centered at x=402,454,506,558, y=100
        for idx, px_c in enumerate((402, 454, 506, 558)):
            bx, by = px_to_bu(px_c, 100, 960, 540)
            build_elliptical_profile(
                scene,
                f"OrbSocket_{idx}",
                1.0,
                1.0,
                [(0.12, 0.0), (0.13, 0.06), (0.17, 0.06), (0.18, 0.0)],
                mat_brass,
                center_xy=(bx, by),
                segs=48,
            )

        render_to(scene, "pachinko_cabinet_3d.png")

    # ------------------------- 8. Stage Backdrops (Opaque) ------------------------- #
    def render_blackjack_stage() -> None:
        scene = clear_scene()
        setup_render(scene, 960, 540, 64, transparent=False)
        add_ortho_cam(scene, 960, 540)
        add_area_light(
            scene, "BjKey", (0.0, 0.3, 4.8), (0.0, -0.1, 0.0), energy=340.0, color=(1.0, 0.90, 0.72), size=5.2
        )
        add_area_light(
            scene, "BjRim", (-3.2, 2.2, 2.4), (0.0, 1.4, 0.0), energy=120.0, color=(0.88, 0.95, 1.0), size=3.4
        )

        mat_felt = make_mat("BjFelt", (0.008, 0.068, 0.044), roughness=0.92, bump_scale=200.0, bump_strength=0.16)
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=6.0)
        link_mesh(scene, "TableFelt", bm, mat_felt, smooth=False)

        # Curved mahogany rail near top edge behind dealer
        mat_mahog = make_mat("BjRail", (0.11, 0.04, 0.022), roughness=0.26, coat=0.72, coat_roughness=0.12)
        mat_brass = make_mat("BjBrass", (0.86, 0.66, 0.22), metallic=0.96, roughness=0.20)
        build_elliptical_profile(
            scene,
            "TopArcRail",
            6.2,
            2.3,
            [(0.96, 0.0), (0.97, 0.26), (1.02, 0.32), (1.08, 0.26), (1.12, 0.0)],
            mat_mahog,
            center_xy=(0.0, 4.5),
            segs=128,
        )
        build_elliptical_profile(
            scene,
            "TopArcBrass",
            5.95,
            2.15,
            [(0.992, 0.0), (0.994, 0.03), (1.006, 0.03), (1.008, 0.0)],
            mat_brass,
            center_xy=(0.0, 4.5),
            segs=128,
        )
        render_to(scene, "stage_blackjack_3d.png")

    def render_ecard_stage() -> None:
        scene = clear_scene()
        setup_render(scene, 960, 540, 64, transparent=False)
        add_ortho_cam(scene, 960, 540)
        add_area_light(
            scene, "EcKey", (0.0, 0.4, 4.6), (0.0, 0.0, 0.0), energy=260.0, color=(1.0, 0.78, 0.62), size=5.2
        )
        add_area_light(
            scene, "EcRed", (3.2, -1.6, 2.4), (0.0, 0.0, 0.0), energy=72.0, color=(0.95, 0.24, 0.30), size=3.8
        )
        add_area_light(
            scene, "EcGold", (-3.2, 1.4, 2.4), (0.0, 0.0, 0.0), energy=72.0, color=(1.0, 0.78, 0.40), size=3.8
        )

        mat_table = make_mat(
            "EcTable",
            (0.042, 0.012, 0.014),
            roughness=0.82,
            coat=0.10,
            coat_roughness=0.35,
            bump_scale=150.0,
            bump_strength=0.12,
        )
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=6.0)
        link_mesh(scene, "EcFelt", bm, mat_table, smooth=False)

        mat_brass = make_mat("EcBrass", (0.86, 0.64, 0.22), metallic=0.96, roughness=0.24)
        build_rounded_rect_frame(
            scene, "ArenaRing", (-2.42, -1.48, 2.42, 1.56), (-2.34, -1.40, 2.34, 1.48), 0.0, 0.04, 0.22, 0.16, mat_brass
        )
        render_to(scene, "stage_ecard_3d.png")

    # ------------------------- 9. Balance Card Metal & IC Chip ------------------------- #
    def render_balance_assets() -> None:
        scene = clear_scene()
        setup_render(scene, 960, 560, 64, transparent=False)
        add_ortho_cam(scene, 960, 560)
        add_area_light(
            scene,
            "MetalSweep",
            (-3.2, 2.6, 4.4),
            (0.8, -0.5, 0.0),
            energy=165.0,
            color=(0.98, 0.94, 0.86),
            size=9.0,
            size_y=4.5,
        )
        add_area_light(
            scene,
            "MetalFill",
            (3.6, -2.4, 4.0),
            (-0.4, 0.4, 0.0),
            energy=90.0,
            color=(0.82, 0.88, 0.98),
            size=8.0,
            size_y=4.5,
        )
        mat_metal = make_mat(
            "BrushedTitanium",
            (0.055, 0.058, 0.068),
            metallic=0.92,
            roughness=0.40,
            bump_scale=180.0,
            bump_strength=0.09,
            aniso_stretch=(0.25, 42.0, 1.0),
        )
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=6.0)
        link_mesh(scene, "MetalSlab", bm, mat_metal, smooth=False)
        render_to(scene, "balance_metal_bg.png")

        # 3D Gold EMV IC Chip (96x76 transparent)
        scene2 = clear_scene()
        setup_render(scene2, 96, 76, 48, transparent=True)
        add_ortho_cam(scene2, 96, 76, z=4.0)
        add_studio_rig(scene2, scale=0.6, key_energy=135.0)
        m_gold = make_mat("ChipGold", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.18)
        m_groove = make_mat("ChipGroove", (0.14, 0.09, 0.03), metallic=0.6, roughness=0.45)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        slab = bpy.context.active_object
        slab.scale = (0.78, 0.60, 0.08)
        bev = slab.modifiers.new("Bevel", type="BEVEL")
        bev.width = 0.09
        bev.segments = 4
        bpy.ops.object.modifier_apply(modifier="Bevel")
        slab.data.materials.append(m_gold)
        bpy.ops.object.shade_smooth()

        # Contact pad grooves
        for gx, gy, sx, sy in (
            (-0.14, 0.0, 0.022, 0.56),
            (0.14, 0.0, 0.022, 0.56),
            (-0.26, 0.11, 0.24, 0.022),
            (-0.26, -0.11, 0.24, 0.022),
            (0.26, 0.11, 0.24, 0.022),
            (0.26, -0.11, 0.24, 0.022),
            (0.0, 0.0, 0.24, 0.022),
        ):
            bm_g = bmesh.new()
            bmesh.ops.create_cube(bm_g, size=1.0)
            gr = link_mesh(scene2, "Groove", bm_g, m_groove, smooth=False)
            gr.scale = (sx, sy, 0.02)
            gr.location = (gx, gy, 0.042)
        render_to(scene2, "ic_chip_gold_3d.png")

    only = set(sys.argv[sys.argv.index("--only") + 1].split(",")) if "--only" in sys.argv else None
    tasks = {
        "poker": render_poker_table,
        "bowl": render_chinchiro_bowl,
        "wheel": render_roulette_wheel,
        "ball": render_roulette_ball,
        "dice": render_all_dice,
        "chips": render_chips,
        "slot": render_slot_cabinet,
        "pachinko": render_pachinko_cabinet,
        "blackjack": render_blackjack_stage,
        "ecard": render_ecard_stage,
        "balance": render_balance_assets,
    }
    for name, fn in tasks.items():
        if only is None or name in only:
            fn()


if __name__ == "__main__":
    if "--optimize-only" in sys.argv:
        _optimize_outputs()
    else:
        _run_blender()
