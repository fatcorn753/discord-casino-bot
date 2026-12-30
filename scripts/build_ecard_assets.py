#!/usr/bin/env python3
"""Eカード3札（皇帝・市民・奴隷）と利根川の懐中時計を Blender Cycles + Pillow で生成する。

使い方:
    /Applications/Blender.app/Contents/MacOS/Blender --background --python scripts/build_ecard_assets.py
    uv run --locked python scripts/build_ecard_assets.py --finalize
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
VISUAL = ROOT / "assets" / "visual"
FONTS = ROOT / "assets" / "fonts"
RAW_DIR = Path("/tmp/teiai_ecard_raw")


def _run_blender() -> None:
    import bmesh
    import bpy
    from mathutils import Vector

    RAW_DIR.mkdir(parents=True, exist_ok=True)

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
        scene.view_settings.view_transform = "AgX"
        try:
            scene.view_settings.look = "AgX - Medium High Contrast"
        except TypeError:
            scene.view_settings.look = "None"
        scene.view_settings.exposure = exposure
        world = bpy.data.worlds.new("ECardWorld")
        scene.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg is not None:
            bg.inputs["Color"].default_value = (0.015, 0.013, 0.015, 1.0)
            bg.inputs["Strength"].default_value = 0.35
        return scene

    def setup_render(scene: Any, w: int, h: int, samples: int, *, transparent: bool) -> None:
        scene.render.resolution_x = w
        scene.render.resolution_y = h
        scene.render.resolution_percentage = 100
        scene.render.film_transparent = transparent
        scene.cycles.samples = samples
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA" if transparent else "RGB"
        scene.render.image_settings.compression = 6

    def render_to(scene: Any, name: str) -> None:
        out_path = RAW_DIR / name
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True)
        print(f"Rendered {name} ({out_path.stat().st_size // 1024} KB)")

    def look_at(obj: Any, target: tuple[float, float, float]) -> None:
        direction = Vector(target) - obj.location
        obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    def add_persp_cam(
        scene: Any, loc: tuple[float, float, float], target: tuple[float, float, float], lens: float = 55.0
    ) -> Any:
        cd = bpy.data.cameras.new("Cam")
        cd.type = "PERSP"
        cd.lens = lens
        co = bpy.data.objects.new("Cam", cd)
        scene.collection.objects.link(co)
        co.location = loc
        look_at(co, target)
        scene.camera = co
        return co

    def add_ortho_cam(scene: Any, scale: float, *, z: float = 8.0) -> Any:
        cd = bpy.data.cameras.new("OrthoCam")
        cd.type = "ORTHO"
        cd.ortho_scale = scale
        co = bpy.data.objects.new("OrthoCam", cd)
        scene.collection.objects.link(co)
        co.location = (0.0, 0.0, z)
        co.rotation_euler = (0.0, 0.0, 0.0)
        scene.camera = co
        return co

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
        spot_size_deg: float = 45.0,
        blend: float = 0.45,
    ) -> Any:
        ld = bpy.data.lights.new(name, type="SPOT")
        ld.energy = energy
        ld.color = color
        ld.spot_size = math.radians(spot_size_deg)
        ld.spot_blend = blend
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
        coat_roughness: float = 0.05,
        transmission: float = 0.0,
        ior: float = 1.5,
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
            noise.inputs["Roughness"].default_value = 0.6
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

    # ========================== 1. EMPEROR ========================== #
    def render_emperor() -> None:
        scene = clear_scene(exposure=0.18)
        setup_render(scene, 780, 840, 72, transparent=False)
        add_persp_cam(scene, (0.0, -6.3, 1.85), (0.0, 0.0, 0.25), lens=54.0)
        add_spot(
            scene,
            "EmpKey",
            (-1.8, -3.2, 5.2),
            (0.0, 0.0, 0.30),
            energy=540.0,
            color=(1.0, 0.90, 0.64),
            spot_size_deg=50,
        )
        add_area(scene, "EmpRimR", (3.2, 1.0, 2.8), (0.0, 0.0, 0.35), energy=190.0, color=(1.0, 0.78, 0.38), size=2.4)
        add_area(scene, "EmpRimL", (-3.0, 1.6, 2.4), (0.0, 0.0, 0.35), energy=95.0, color=(0.86, 0.91, 1.0), size=2.4)
        add_area(scene, "EmpFront", (0.2, -3.8, 1.5), (0.0, 0.0, 0.2), energy=90.0, color=(1.0, 0.86, 0.58), size=2.6)
        add_area(scene, "EmpBack", (0.0, 2.8, 1.5), (0.0, 0.0, 0.5), energy=110.0, color=(1.0, 0.64, 0.18), size=3.4)

        m_bg = make_mat(
            "EmpBg",
            (0.042, 0.028, 0.014),
            metallic=0.35,
            roughness=0.55,
            bump_scale=42.0,
            bump_strength=0.14,
            aniso_stretch=(2.0, 0.2, 1.0),
        )
        m_gold = make_mat(
            "EmpGold",
            (0.96, 0.74, 0.24),
            metallic=0.98,
            roughness=0.18,
            coat=0.35,
            bump_scale=95.0,
            bump_strength=0.05,
        )
        m_gold_dark = make_mat("EmpGoldDark", (0.64, 0.44, 0.12), metallic=0.96, roughness=0.28)
        m_ruby = make_mat(
            "EmpRuby",
            (0.42, 0.008, 0.024),
            metallic=0.08,
            roughness=0.04,
            coat=1.0,
            coat_roughness=0.02,
            transmission=0.45,
            ior=1.77,
            emission=(0.55, 0.01, 0.03),
            emission_strength=0.18,
        )
        m_emerald = make_mat(
            "EmpEmer",
            (0.015, 0.34, 0.12),
            metallic=0.05,
            roughness=0.05,
            coat=0.95,
            transmission=0.42,
            ior=1.58,
            emission=(0.02, 0.32, 0.1),
            emission_strength=0.14,
        )
        m_velvet = make_mat("EmpVelvet", (0.28, 0.02, 0.045), roughness=0.88, bump_scale=160.0, bump_strength=0.12)
        m_pedestal = make_mat("EmpPed", (0.045, 0.038, 0.034), roughness=0.35, coat=0.45)

        # Back fluted obsidian wall + radiating sun rays behind crown
        bm_w = bmesh.new()
        bmesh.ops.create_grid(bm_w, x_segments=1, y_segments=1, size=6.0)
        for v in bm_w.verts:
            v.co = Vector((v.co.x * 1.4, 2.2, v.co.y + 0.5))
        link_mesh(scene, "Wall", bm_w, m_bg, smooth=False)

        for i in range(16):
            ang = math.radians(i * 22.5)
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(math.sin(ang) * 0.9, 1.85, 0.55 + math.cos(ang) * 0.9))
            ray = bpy.context.active_object
            ray.scale = (0.028, 0.02, 2.3)
            ray.rotation_euler = (0.0, ang, 0.0)
            ray.data.materials.append(m_gold_dark)

        # Stepped obsidian plinth
        bpy.ops.mesh.primitive_cylinder_add(vertices=64, radius=1.9, depth=0.36, location=(0.0, 0.0, -0.58))
        pl = bpy.context.active_object
        pl.data.materials.append(m_pedestal)
        bpy.ops.object.shade_smooth()
        bpy.ops.mesh.primitive_torus_add(
            major_segments=64, minor_segments=16, major_radius=1.88, minor_radius=0.04, location=(0.0, 0.0, -0.40)
        )
        pl_r = bpy.context.active_object
        pl_r.data.materials.append(m_gold)
        bpy.ops.object.shade_smooth()

        # Crown root empty slightly tilted for heroic 3D majesty
        root = bpy.data.objects.new("CrownRoot", None)
        scene.collection.objects.link(root)
        root.location = (0.0, 0.0, 0.12)
        root.rotation_euler = (math.radians(8), math.radians(-5), math.radians(-8))

        def parent(o: Any) -> Any:
            o.parent = root
            return o

        # Base molded gold circlet
        bm_c = bmesh.new()
        segs = 64
        prof = [
            (1.10, -0.42),
            (1.22, -0.36),
            (1.24, -0.22),
            (1.18, -0.10),
            (1.28, 0.02),
            (1.30, 0.10),
            (1.16, 0.12),
            (1.10, -0.42),
        ]
        rings = []
        for r, z in prof:
            ring = []
            for s in range(segs):
                a = 2.0 * math.pi * s / segs
                ring.append(bm_c.verts.new((r * math.cos(a), r * math.sin(a), z)))
            rings.append(ring)
        for j in range(len(rings) - 1):
            for s in range(segs):
                sn = (s + 1) % segs
                bm_c.faces.new((rings[j][s], rings[j][sn], rings[j + 1][sn], rings[j + 1][s]))
        parent(link_mesh(scene, "CrownBand", bm_c, m_gold))

        # Inner crimson velvet cap
        bpy.ops.mesh.primitive_uv_sphere_add(segments=40, ring_count=20, radius=1.08, location=(0.0, 0.0, 0.10))
        cap = bpy.context.active_object
        cap.scale = (1.0, 1.0, 0.72)
        cap.data.materials.append(m_velvet)
        bpy.ops.object.shade_smooth()
        parent(cap)

        # 8 sculpted crown spires + finials
        n_pts = 8
        for i in range(n_pts):
            a = 2.0 * math.pi * i / n_pts - math.pi / 2.0
            tall = i % 2 == 0
            h = 1.18 if tall else 0.78
            r_base = 1.18
            r_tip = 1.38 if tall else 1.24
            # Curved spike cone
            bpy.ops.mesh.primitive_cone_add(
                vertices=20,
                radius1=0.34 if tall else 0.24,
                radius2=0.055,
                depth=h,
                location=(r_base * math.cos(a) * 1.04, r_base * math.sin(a) * 1.04, 0.10 + h * 0.45),
            )
            sp = bpy.context.active_object
            sp.scale = (1.0, 0.46, 1.0)
            tilt = -0.22 if tall else -0.10
            sp.rotation_euler = (math.sin(a) * tilt, -math.cos(a) * tilt, a + math.pi / 2.0)
            sp.data.materials.append(m_gold)
            bpy.ops.object.shade_smooth()
            parent(sp)

            # Finial pearl/gold orb
            fx = r_tip * math.cos(a)
            fy = r_tip * math.sin(a)
            fz = 0.12 + h * 0.92
            bpy.ops.mesh.primitive_uv_sphere_add(
                segments=24, ring_count=16, radius=0.115 if tall else 0.085, location=(fx, fy, fz)
            )
            orb = bpy.context.active_object
            orb.data.materials.append(m_ruby if i == 0 else m_gold)
            bpy.ops.object.shade_smooth()
            parent(orb)

            # Band jewel (ruby on front, alternating emerald/ruby around)
            jx = 1.24 * math.cos(a)
            jy = 1.24 * math.sin(a)
            jz = -0.22
            if i == 0:
                bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=0.19, location=(jx, jy - 0.03, jz))
                gem = bpy.context.active_object
                gem.scale = (1.0, 0.55, 1.28)
                gem.data.materials.append(m_ruby)
                parent(gem)
                bpy.ops.mesh.primitive_torus_add(
                    major_segments=28,
                    minor_segments=12,
                    major_radius=0.19,
                    minor_radius=0.032,
                    location=(jx, jy - 0.02, jz),
                    rotation=(math.pi / 2.0, 0.0, 0.0),
                )
                bz = bpy.context.active_object
                bz.scale = (1.0, 1.26, 1.0)
                bz.data.materials.append(m_gold_dark)
                bpy.ops.object.shade_smooth()
                parent(bz)
            else:
                bpy.ops.mesh.primitive_uv_sphere_add(segments=20, ring_count=14, radius=0.10, location=(jx, jy, jz))
                gem = bpy.context.active_object
                gem.scale = (1.0, 0.65, 1.15)
                gem.rotation_euler = (0.0, 0.0, a + math.pi / 2.0)
                gem.data.materials.append(m_emerald if i % 2 == 0 else m_ruby)
                bpy.ops.object.shade_smooth()
                parent(gem)

        # Central imperial cross orb rising from velvet cap
        bpy.ops.mesh.primitive_uv_sphere_add(segments=28, ring_count=18, radius=0.22, location=(0.0, 0.0, 0.92))
        top_orb = bpy.context.active_object
        top_orb.data.materials.append(m_gold)
        bpy.ops.object.shade_smooth()
        parent(top_orb)
        for sx, sz in ((0.065, 0.42), (0.30, 0.065)):
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 1.24))
            bar = bpy.context.active_object
            bar.scale = (sx, 0.055, sz)
            bar.data.materials.append(m_gold)
            parent(bar)

        # Top/bottom filigree bead rings
        for rz in (-0.36, 0.06):
            for s in range(36):
                a = 2.0 * math.pi * s / 36
                bpy.ops.mesh.primitive_uv_sphere_add(
                    segments=10,
                    ring_count=8,
                    radius=0.036,
                    location=(1.23 * math.cos(a), 1.23 * math.sin(a), rz),
                )
                bd = bpy.context.active_object
                bd.data.materials.append(m_gold)
                bpy.ops.object.shade_smooth()
                parent(bd)

        render_to(scene, "emperor_art.png")

    # ========================== 2. CITIZEN ========================== #
    def render_citizen() -> None:
        scene = clear_scene(exposure=0.24)
        setup_render(scene, 780, 840, 72, transparent=False)
        add_persp_cam(scene, (0.0, -5.8, 1.1), (0.0, 0.0, 0.35), lens=54.0)
        add_spot(
            scene,
            "CitKey",
            (-2.0, -3.0, 4.8),
            (0.0, 0.0, 0.35),
            energy=360.0,
            color=(0.86, 0.92, 1.0),
            spot_size_deg=52,
        )
        add_area(scene, "CitRim", (3.0, 1.4, 2.4), (0.0, 0.0, 0.35), energy=150.0, color=(1.0, 0.84, 0.56), size=2.6)
        add_area(scene, "CitBack", (0.0, 2.4, 1.2), (0.0, 0.0, 0.35), energy=80.0, color=(0.68, 0.80, 1.0), size=3.2)

        m_bg = make_mat("CitBg", (0.032, 0.036, 0.046), roughness=0.68, bump_scale=38.0, bump_strength=0.14)
        m_brass = make_mat(
            "CitBrass", (0.86, 0.72, 0.42), metallic=0.96, roughness=0.22, bump_scale=80.0, bump_strength=0.05
        )
        m_silver = make_mat("CitSilver", (0.76, 0.80, 0.86), metallic=0.98, roughness=0.19)
        m_bronze = make_mat("CitBronze", (0.36, 0.28, 0.18), metallic=0.92, roughness=0.34)
        m_stone = make_mat("CitStone", (0.075, 0.082, 0.098), roughness=0.45, coat=0.25)

        bm_w = bmesh.new()
        bmesh.ops.create_grid(bm_w, x_segments=1, y_segments=1, size=6.0)
        for v in bm_w.verts:
            v.co = Vector((v.co.x * 1.4, 2.1, v.co.y + 0.4))
        link_mesh(scene, "Wall", bm_w, m_bg, smooth=False)

        # Halo ring behind scales
        bpy.ops.mesh.primitive_torus_add(
            major_segments=72,
            minor_segments=16,
            major_radius=1.55,
            minor_radius=0.032,
            location=(0.0, 1.25, 0.55),
            rotation=(math.pi / 2.0, 0.0, 0.0),
        )
        halo = bpy.context.active_object
        halo.data.materials.append(m_silver)
        bpy.ops.object.shade_smooth()

        # Stepped circular pedestal
        for r, h, z, m in (
            (0.95, 0.18, -1.06, m_stone),
            (0.76, 0.14, -0.90, m_brass),
            (0.54, 0.14, -0.76, m_bronze),
            (0.32, 0.12, -0.63, m_brass),
        ):
            bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=r, depth=h, location=(0.0, 0.0, z))
            obj = bpy.context.active_object
            obj.data.materials.append(m)
            bpy.ops.object.shade_smooth()

        # Central fluted column
        bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=0.085, depth=2.15, location=(0.0, 0.0, 0.42))
        col = bpy.context.active_object
        col.data.materials.append(m_brass)
        bpy.ops.object.shade_smooth()
        for kz in (-0.30, 0.35, 1.22):
            bpy.ops.mesh.primitive_torus_add(
                major_segments=32, minor_segments=12, major_radius=0.115, minor_radius=0.026, location=(0.0, 0.0, kz)
            )
            kn = bpy.context.active_object
            kn.data.materials.append(m_silver)
            bpy.ops.object.shade_smooth()

        # Finial diamond spearhead
        bpy.ops.mesh.primitive_cone_add(vertices=4, radius1=0.14, radius2=0.0, depth=0.36, location=(0.0, 0.0, 1.72))
        fin = bpy.context.active_object
        fin.scale = (1.0, 0.55, 1.0)
        fin.data.materials.append(m_silver)

        # Balance beam
        beam_z = 1.38
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=24,
            radius=0.048,
            depth=2.55,
            location=(0.0, 0.0, beam_z),
            rotation=(0.0, math.pi / 2.0, 0.0),
        )
        beam = bpy.context.active_object
        beam.data.materials.append(m_brass)
        bpy.ops.object.shade_smooth()
        for sx in (-1.28, 1.28):
            bpy.ops.mesh.primitive_uv_sphere_add(segments=20, ring_count=14, radius=0.085, location=(sx, 0.0, beam_z))
            cap = bpy.context.active_object
            cap.data.materials.append(m_silver)
            bpy.ops.object.shade_smooth()

        # Two balanced suspended curved brass pans
        for side_x in (-1.24, 1.24):
            pan_z = 0.08
            # Curved saucer profile via bmesh lathe
            bm_p = bmesh.new()
            segs = 48
            prof = [(0.0, -0.14), (0.28, -0.12), (0.48, -0.05), (0.58, 0.04), (0.55, 0.06), (0.45, -0.01), (0.0, -0.08)]
            rings = []
            for r, dz in prof:
                ring = []
                for s in range(segs):
                    a = 2.0 * math.pi * s / segs
                    ring.append(bm_p.verts.new((side_x + r * math.cos(a), r * math.sin(a), pan_z + dz)))
                rings.append(ring)
            for j in range(len(rings) - 1):
                for s in range(segs):
                    sn = (s + 1) % segs
                    bm_p.faces.new((rings[j][s], rings[j][sn], rings[j + 1][sn], rings[j + 1][s]))
            link_mesh(scene, f"Pan_{side_x}", bm_p, m_silver)

            # 3 tension chains from crossbar tip to rim
            top = Vector((side_x, 0.0, beam_z - 0.03))
            for k in range(3):
                ca = math.radians(k * 120.0 + 30.0)
                bot = Vector((side_x + 0.52 * math.cos(ca), 0.52 * math.sin(ca), pan_z + 0.04))
                mid = (top + bot) * 0.5
                vec = bot - top
                bpy.ops.mesh.primitive_cylinder_add(vertices=10, radius=0.014, depth=vec.length, location=mid)
                rod = bpy.context.active_object
                rod.rotation_euler = vec.to_track_quat("Z", "Y").to_euler()
                rod.data.materials.append(m_brass)
                bpy.ops.object.shade_smooth()

        # Subtle stacked silver coins on each pan to show parity
        for side_x in (-1.24, 1.24):
            for c in range(3):
                bpy.ops.mesh.primitive_cylinder_add(
                    vertices=32, radius=0.14, depth=0.038, location=(side_x + (c - 1) * 0.04, 0.0, 0.02 + c * 0.04)
                )
                coin = bpy.context.active_object
                coin.data.materials.append(m_brass)
                bpy.ops.object.shade_smooth()

        render_to(scene, "citizen_art.png")

    # ========================== 3. SLAVE ========================== #
    def render_slave() -> None:
        scene = clear_scene(exposure=0.22)
        setup_render(scene, 780, 840, 72, transparent=False)
        add_persp_cam(scene, (0.0, -5.0, 0.65), (0.0, 0.0, 0.35), lens=50.0)
        add_spot(
            scene,
            "SlvKey",
            (-1.8, -2.5, 4.4),
            (0.0, 0.0, 0.35),
            energy=340.0,
            color=(1.0, 0.58, 0.42),
            spot_size_deg=54,
        )
        add_area(scene, "SlvCore", (0.0, 0.1, 0.35), (0.0, -1.0, 0.35), energy=220.0, color=(1.0, 0.24, 0.12), size=1.1)
        add_area(scene, "SlvRim", (3.2, 1.0, 2.2), (0.0, 0.0, 0.35), energy=110.0, color=(0.82, 0.88, 1.0), size=2.4)

        m_bg = make_mat("SlvBg", (0.036, 0.012, 0.015), roughness=0.72, bump_scale=44.0, bump_strength=0.16)
        m_iron = make_mat(
            "SlvIron", (0.14, 0.14, 0.16), metallic=0.95, roughness=0.34, bump_scale=65.0, bump_strength=0.14
        )
        m_steel = make_mat("SlvSteel", (0.58, 0.58, 0.64), metallic=0.98, roughness=0.22)
        m_ember = make_mat(
            "SlvEmber",
            (0.68, 0.08, 0.02),
            metallic=0.4,
            roughness=0.28,
            emission=(1.0, 0.16, 0.02),
            emission_strength=2.6,
        )
        m_spark = make_mat(
            "SlvSpark",
            (0.96, 0.42, 0.06),
            roughness=0.16,
            emission=(1.0, 0.48, 0.08),
            emission_strength=3.6,
        )
        m_crack = make_mat("SlvCrack", (0.28, 0.12, 0.10), metallic=0.92, roughness=0.38)

        bm_w = bmesh.new()
        bmesh.ops.create_grid(bm_w, x_segments=1, y_segments=1, size=6.0)
        for v in bm_w.verts:
            v.co = Vector((v.co.x * 1.4, 2.2, v.co.y + 0.4))
        link_mesh(scene, "Wall", bm_w, m_bg, smooth=False)

        # Forged prison bars behind
        for bx in (-1.65, -0.99, -0.33, 0.33, 0.99, 1.65):
            bpy.ops.mesh.primitive_cylinder_add(vertices=20, radius=0.072, depth=5.6, location=(bx, 1.25, 0.4))
            bar = bpy.context.active_object
            bar.data.materials.append(m_iron)
            bpy.ops.object.shade_smooth()

        def make_link(
            loc: tuple[float, float, float], rot: tuple[float, float, float], *, sx: float = 1.0, mat: Any = m_steel
        ) -> Any:
            bpy.ops.mesh.primitive_torus_add(
                major_segments=40, minor_segments=16, major_radius=0.38, minor_radius=0.095, location=loc, rotation=rot
            )
            lk = bpy.context.active_object
            lk.scale = (sx, 0.72, 1.0)
            lk.data.materials.append(mat)
            bpy.ops.object.shade_smooth()
            return lk

        # Left heavy chain receding toward edge
        make_link((-1.92, 0.22, 0.96), (math.radians(78), math.radians(-18), math.radians(-22)), sx=1.25, mat=m_iron)
        make_link((-1.32, 0.08, 0.68), (math.radians(16), math.radians(28), math.radians(-18)), sx=1.22, mat=m_steel)
        make_link((-0.72, -0.05, 0.44), (math.radians(82), math.radians(12), math.radians(-14)), sx=1.18, mat=m_steel)

        # Right heavy chain snapping outward
        make_link((1.92, 0.20, -0.22), (math.radians(80), math.radians(16), math.radians(-22)), sx=1.25, mat=m_iron)
        make_link((1.30, 0.06, 0.02), (math.radians(18), math.radians(-24), math.radians(-16)), sx=1.22, mat=m_steel)
        make_link((0.70, -0.08, 0.24), (math.radians(84), math.radians(-14), math.radians(-12)), sx=1.18, mat=m_steel)

        # Forged snapped half-link shards + controlled crimson-amber molten break
        for i, (px, py, pz, rx, ry, rz, sx, sy, sz, mat) in enumerate(
            (
                (-0.22, -0.18, 0.46, 0.5, 0.3, 0.9, 0.19, 0.07, 0.06, m_crack),
                (0.24, -0.16, 0.22, -0.4, 0.6, 0.2, 0.18, 0.06, 0.05, m_steel),
                (-0.08, -0.24, 0.14, 0.2, -0.8, 0.5, 0.14, 0.05, 0.05, m_crack),
                (0.14, -0.22, 0.54, 0.9, 0.1, -0.4, 0.13, 0.04, 0.04, m_steel),
                (0.0, -0.12, 0.34, 0.1, 0.2, 0.3, 0.11, 0.07, 0.05, m_ember),
            )
        ):
            bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=1.0, location=(px, py, pz))
            sh = bpy.context.active_object
            sh.scale = (sx, sy, sz)
            sh.rotation_euler = (rx, ry, rz)
            sh.data.materials.append(mat)
            _ = i

        # Fine molten spark streaks exploding radially (no blown-out white polygons)
        for k in range(28):
            ang = 2.0 * math.pi * k / 28.0 + (k % 3) * 0.11
            dist = 0.20 + (k % 5) * 0.19
            px = math.cos(ang) * dist
            pz = 0.34 + math.sin(ang) * dist
            py = -0.26 + (k % 3 - 1) * 0.10
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(px, py, pz))
            sp = bpy.context.active_object
            sp.scale = (0.011 + (k % 2) * 0.006, 0.01, 0.075 + (k % 3) * 0.042)
            sp.rotation_euler = (0.0, ang - math.pi / 2.0, 0.0)
            sp.data.materials.append(m_spark if k % 3 == 0 else m_ember)

        # Massive forged shackle cuff in upper corner & lower corner framing the break
        bpy.ops.mesh.primitive_torus_add(
            major_segments=48,
            minor_segments=16,
            major_radius=0.58,
            minor_radius=0.11,
            location=(-1.98, 0.15, 1.15),
            rotation=(math.radians(74), math.radians(-18), math.radians(24)),
        )
        sh_l = bpy.context.active_object
        sh_l.data.materials.append(m_iron)
        bpy.ops.object.shade_smooth()

        bpy.ops.mesh.primitive_torus_add(
            major_segments=48,
            minor_segments=16,
            major_radius=0.58,
            minor_radius=0.11,
            location=(1.98, 0.15, -0.45),
            rotation=(math.radians(76), math.radians(20), math.radians(-18)),
        )
        sh_r = bpy.context.active_object
        sh_r.data.materials.append(m_iron)
        bpy.ops.object.shade_smooth()

        render_to(scene, "slave_art.png")

    # ========================== 4. POCKET WATCH ========================== #
    def render_watch() -> None:
        scene = clear_scene(exposure=0.15)
        setup_render(scene, 512, 512, 72, transparent=True)
        add_ortho_cam(scene, 2.75, z=8.0)
        add_area(scene, "WtKey", (-2.2, 2.6, 5.2), (0.0, 0.0, 0.0), energy=260.0, color=(1.0, 0.92, 0.78), size=3.4)
        add_area(scene, "WtRim", (2.6, -2.0, 3.6), (0.0, 0.0, 0.0), energy=150.0, color=(0.90, 0.95, 1.0), size=2.6)
        add_area(scene, "WtWarm", (-2.4, -2.0, 2.5), (0.0, 0.0, 0.0), energy=95.0, color=(1.0, 0.74, 0.36), size=2.4)

        m_gold = make_mat(
            "WtGold", (0.94, 0.72, 0.24), metallic=0.98, roughness=0.17, bump_scale=120.0, bump_strength=0.04
        )
        m_gold_dark = make_mat("WtGoldD", (0.58, 0.40, 0.11), metallic=0.96, roughness=0.30)
        m_dial = make_mat("WtDial", (0.90, 0.85, 0.73), roughness=0.32, coat=0.5)
        m_inner_ring = make_mat("WtRing", (0.14, 0.11, 0.08), roughness=0.45)
        m_blue_steel = make_mat("WtBlue", (0.06, 0.14, 0.34), metallic=0.92, roughness=0.16)
        m_crimson = make_mat("WtRed", (0.76, 0.08, 0.14), metallic=0.65, roughness=0.22)
        m_glass = make_mat(
            "WtGlass",
            (0.96, 0.98, 1.0),
            roughness=0.03,
            coat=1.0,
            coat_roughness=0.02,
            transmission=0.96,
            ior=1.52,
        )

        # Case rim profile
        bm_case = bmesh.new()
        segs = 72
        prof = [
            (0.0, -0.22),
            (0.88, -0.22),
            (1.02, -0.14),
            (1.04, 0.0),
            (1.01, 0.14),
            (0.93, 0.22),
            (0.84, 0.22),
            (0.82, 0.12),
            (0.0, 0.12),
        ]
        rings = []
        for r, z in prof:
            ring = []
            for s in range(segs):
                a = 2.0 * math.pi * s / segs
                ring.append(bm_case.verts.new((r * math.cos(a), r * math.sin(a), z)))
            rings.append(ring)
        for j in range(len(rings) - 1):
            for s in range(segs):
                sn = (s + 1) % segs
                bm_case.faces.new((rings[j][s], rings[j][sn], rings[j + 1][sn], rings[j + 1][s]))
        link_mesh(scene, "WatchBody", bm_case, m_gold)

        # Shift visual center slightly down so top crown/bow stays well inside frame
        watch_shift = -0.10
        for obj in list(scene.collection.objects):
            if obj.type == "MESH":
                obj.location.y += watch_shift

        # Knurled crown stem & winding knob at 12 o'clock
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=24, radius=0.095, depth=0.22, location=(0.0, 1.12 + watch_shift, 0.0), rotation=(math.pi / 2, 0, 0)
        )
        stem = bpy.context.active_object
        stem.data.materials.append(m_gold_dark)
        bpy.ops.object.shade_smooth()
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=18, radius=0.145, depth=0.14, location=(0.0, 1.24 + watch_shift, 0.0), rotation=(math.pi / 2, 0, 0)
        )
        knob = bpy.context.active_object
        knob.data.materials.append(m_gold)

        # Bow ring
        bpy.ops.mesh.primitive_torus_add(
            major_segments=48,
            minor_segments=16,
            major_radius=0.22,
            minor_radius=0.044,
            location=(0.0, 1.28 + watch_shift, 0.02),
        )
        bow = bpy.context.active_object
        bow.scale = (1.12, 0.88, 1.0)
        bow.data.materials.append(m_gold)
        bpy.ops.object.shade_smooth()

        # Enamel dial & inner chapter ring
        bpy.ops.mesh.primitive_cylinder_add(vertices=72, radius=0.84, depth=0.04, location=(0.0, watch_shift, 0.125))
        dial = bpy.context.active_object
        dial.data.materials.append(m_dial)
        bpy.ops.object.shade_smooth()
        bpy.ops.mesh.primitive_torus_add(
            major_segments=72,
            minor_segments=12,
            major_radius=0.77,
            minor_radius=0.012,
            location=(0.0, watch_shift, 0.15),
        )
        cring = bpy.context.active_object
        cring.data.materials.append(m_inner_ring)
        bpy.ops.object.shade_smooth()

        # 12 applied indices + 60 subtle minute ticks
        for m_idx in range(60):
            a = math.pi / 2.0 - 2.0 * math.pi * m_idx / 60.0
            is_hour = m_idx % 5 == 0
            r = 0.67 if is_hour else 0.72
            bpy.ops.mesh.primitive_cube_add(
                size=1.0,
                location=(r * math.cos(a), watch_shift + r * math.sin(a), 0.156),
                rotation=(0.0, 0.0, a),
            )
            tk = bpy.context.active_object
            if m_idx == 0:
                tk.scale = (0.14, 0.056, 0.018)
                tk.data.materials.append(m_gold_dark)
            elif is_hour:
                tk.scale = (0.115, 0.036, 0.016)
                tk.data.materials.append(m_inner_ring)
            else:
                tk.scale = (0.045, 0.012, 0.008)
                tk.data.materials.append(m_inner_ring)

        # Hands: dramatic 10:10 + crimson second hand at 4 o'clock
        def add_hand(angle_deg_cw: float, length: float, width: float, z: float, mat: Any) -> None:
            a = math.radians(90.0 - angle_deg_cw)
            bpy.ops.mesh.primitive_cube_add(
                size=1.0,
                location=(
                    (length * 0.42) * math.cos(a),
                    watch_shift + (length * 0.42) * math.sin(a),
                    z,
                ),
                rotation=(0.0, 0.0, a),
            )
            hd = bpy.context.active_object
            hd.scale = (length, width, 0.014)
            hd.data.materials.append(mat)

        add_hand(304.0, 0.46, 0.056, 0.172, m_blue_steel)  # Hour hand
        add_hand(58.0, 0.64, 0.038, 0.184, m_blue_steel)  # Minute hand
        add_hand(142.0, 0.72, 0.018, 0.196, m_crimson)  # Second hand

        # Center pinion cap
        bpy.ops.mesh.primitive_cylinder_add(vertices=24, radius=0.068, depth=0.042, location=(0.0, watch_shift, 0.192))
        pin = bpy.context.active_object
        pin.data.materials.append(m_gold)
        bpy.ops.object.shade_smooth()

        # Gently domed crystal glass (subtle highlight only, no heavy blur)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=20, radius=0.86, location=(0.0, watch_shift, 0.09))
        gl = bpy.context.active_object
        gl.scale = (1.0, 1.0, 0.14)
        gl.data.materials.append(m_glass)
        bpy.ops.object.shade_smooth()

        render_to(scene, "watch_raw.png")

    render_emperor()
    render_citizen()
    render_slave()
    render_watch()


def _finalize() -> None:
    """Blender レンダリング結果を 390×555 の Eカード3札と 192×192 懐中時計へ仕上げる。"""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    font_mincho = str(FONTS / "ZenOldMincho-Bold.ttf")
    font_sans = str(FONTS / "MPLUS1p-Bold.ttf")

    def f_mincho(size: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(font_mincho, size)

    def f_sans(size: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(font_sans, size)

    def render_grad_text(
        base: Image.Image,
        pos: tuple[int, int],
        text: str,
        font: ImageFont.FreeTypeFont,
        top_rgb: tuple[int, int, int],
        bot_rgb: tuple[int, int, int],
        anchor: str = "mm",
    ) -> None:
        w, h = base.size
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        sd.text((pos[0], pos[1] + 5), text, font=font, fill=(0, 0, 0, 215), anchor=anchor)
        base.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(7)))

        mask = Image.new("L", (w, h), 0)
        md = ImageDraw.Draw(mask)
        md.text(pos, text, font=font, fill=255, anchor=anchor)
        bbox = mask.getbbox()
        if bbox is None:
            return
        y0, y1 = bbox[1], max(bbox[1] + 1, bbox[3])
        grad = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grad)
        for y in range(y0, y1 + 1):
            t = (y - y0) / (y1 - y0)
            r = int(top_rgb[0] + (bot_rgb[0] - top_rgb[0]) * t)
            g = int(top_rgb[1] + (bot_rgb[1] - top_rgb[1]) * t)
            b = int(top_rgb[2] + (bot_rgb[2] - top_rgb[2]) * t)
            gd.line((bbox[0] - 4, y, bbox[2] + 4, y), fill=(r, g, b, 255))
        base.paste(grad, (0, 0), mask)

    specs = [
        {
            "src": "emperor_art.png",
            "out": "ecard_emperor.png",
            "jp": "皇帝",
            "en": "E M P E R O R",
            "base_rgb": (18, 12, 8),
            "outer_rim": (232, 188, 92, 255),
            "inner_rim": (162, 118, 42, 220),
            "top_rgb": (255, 246, 200),
            "bot_rgb": (196, 134, 34),
            "e_col": (244, 208, 122, 245),
        },
        {
            "src": "citizen_art.png",
            "out": "ecard_citizen.png",
            "jp": "市民",
            "en": "C I T I Z E N",
            "base_rgb": (14, 16, 22),
            "outer_rim": (184, 192, 206, 255),
            "inner_rim": (136, 124, 96, 210),
            "top_rgb": (248, 244, 232),
            "bot_rgb": (168, 158, 140),
            "e_col": (208, 216, 230, 240),
        },
        {
            "src": "slave_art.png",
            "out": "ecard_slave.png",
            "jp": "奴隷",
            "en": "S L A V E",
            "base_rgb": (20, 7, 10),
            "outer_rim": (212, 66, 78, 255),
            "inner_rim": (142, 42, 50, 220),
            "top_rgb": (255, 214, 196),
            "bot_rgb": (198, 44, 58),
            "e_col": (246, 112, 124, 245),
        },
    ]

    w2, h2 = 780, 1110
    for sp in specs:
        src_path = RAW_DIR / str(sp["src"])
        art = Image.open(src_path).convert("RGBA")
        # Crop artwork slightly wider & fade smoothly into card plaque
        art = art.resize((w2, int(h2 * 0.78)), Image.Resampling.LANCZOS)

        card = Image.new("RGBA", (w2, h2), (*sp["base_rgb"], 255))
        fade = Image.new("L", art.size, 255)
        fd = ImageDraw.Draw(fade)
        ah = art.height
        fade_start = int(ah * 0.72)
        for y in range(fade_start, ah):
            alpha = int(255 * (1.0 - (y - fade_start) / max(1, ah - fade_start)))
            fd.line((0, y, art.width, y), fill=alpha)
        card.paste(art, (0, 0), fade)

        # Subtle dark top vignette for crisp corner E legibility
        vig = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        vd = ImageDraw.Draw(vig)
        for y in range(170):
            a = int(175 * (1.0 - y / 170.0) ** 1.4)
            vd.line((0, y, w2, y), fill=(*sp["base_rgb"], a))
        card.alpha_composite(vig)

        dr = ImageDraw.Draw(card)
        # Beveled double gold/metal tarot frame
        dr.rounded_rectangle((12, 12, w2 - 12, h2 - 12), radius=48, outline=sp["outer_rim"], width=12)
        dr.rounded_rectangle((36, 36, w2 - 36, h2 - 36), radius=34, outline=sp["inner_rim"], width=4)

        # Corner E emblems
        efont = f_mincho(64)
        dr.text((86, 78), "E", font=efont, fill=sp["e_col"], anchor="mm")
        dr.text((w2 - 86, 78), "E", font=efont, fill=sp["e_col"], anchor="mm")

        # Divider bar above typography with center diamond
        div_y = 830
        dr.line((96, div_y, w2 // 2 - 28, div_y), fill=sp["outer_rim"], width=3)
        dr.line((w2 // 2 + 28, div_y, w2 - 96, div_y), fill=sp["outer_rim"], width=3)
        dr.polygon(
            [(w2 // 2, div_y - 12), (w2 // 2 + 16, div_y), (w2 // 2, div_y + 12), (w2 // 2 - 16, div_y)],
            fill=sp["outer_rim"],
        )

        # Kanji title & tracked Latin subtitle
        render_grad_text(card, (w2 // 2, 926), str(sp["jp"]), f_mincho(138), sp["top_rgb"], sp["bot_rgb"], anchor="mm")
        dr.text((w2 // 2, 1028), str(sp["en"]), font=f_sans(34), fill=sp["outer_rim"], anchor="mm")

        # Rounded-corner outer alpha mask
        corner_mask = Image.new("L", (w2, h2), 0)
        ImageDraw.Draw(corner_mask).rounded_rectangle((0, 0, w2 - 1, h2 - 1), radius=52, fill=255)
        out_img = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        out_img.paste(card, (0, 0), corner_mask)
        final = out_img.resize((390, 555), Image.Resampling.LANCZOS)
        out_path = VISUAL / str(sp["out"])
        final.save(out_path, format="PNG", optimize=True, compress_level=9)
        print(f"Finalized {out_path.name} ({out_path.stat().st_size / 1024:.1f} KB)")

    watch_raw = Image.open(RAW_DIR / "watch_raw.png").convert("RGBA")
    bbox = watch_raw.getbbox()
    if bbox is not None:
        pad = 12
        x0 = max(0, bbox[0] - pad)
        y0 = max(0, bbox[1] - pad)
        x1 = min(watch_raw.width, bbox[2] + pad)
        y1 = min(watch_raw.height, bbox[3] + pad)
        cropped = watch_raw.crop((x0, y0, x1, y1))
        side = max(cropped.width, cropped.height)
        sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        sq.alpha_composite(cropped, ((side - cropped.width) // 2, (side - cropped.height) // 2))
        watch_final = sq.resize((192, 192), Image.Resampling.LANCZOS)
    else:
        watch_final = watch_raw.resize((192, 192), Image.Resampling.LANCZOS)
    watch_out = VISUAL / "watch_tonegawa.png"
    watch_final.save(watch_out, format="PNG", optimize=True, compress_level=9)
    print(f"Finalized {watch_out.name} ({watch_out.stat().st_size / 1024:.1f} KB)")


def main() -> None:
    if "--finalize" in sys.argv:
        _finalize()
    else:
        _run_blender()


if __name__ == "__main__":
    main()
