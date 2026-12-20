"""Blender Headless script for FBX/OBJ -> 1m Y-up GLB conversion and textured thumbnail rendering.

Single-file usage:
    blender --background --python scripts/blender_convert.py -- <input_path> <output_glb> [output_thumb_png]

Batch usage:
    blender --background --python scripts/blender_convert.py -- --batch <manifest.json>
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

TEX_EXTS = {".png", ".jpg", ".jpeg", ".tga"}
_SKIP_TEX_WORDS = ("normal", "norm", "nrm", "rough", "metal", "ao", "mask", "spec", "height", "disp", "bump")


def _clear_scene() -> None:
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)


def _import_model(input_path: Path) -> None:
    import bpy

    ext = input_path.suffix.lower()
    if ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(input_path))
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=str(input_path))
    elif ext in {".glb", ".gltf"}:
        bpy.ops.import_scene.gltf(filepath=str(input_path))
    else:
        raise ValueError(f"Unsupported 3D format for Blender conversion: {ext}")


def _build_texture_indexes(pack_dir: Path | None) -> tuple[dict[str, Path], dict[str, Path], list[Path]]:
    by_name: dict[str, Path] = {}
    by_stem: dict[str, Path] = {}
    color_candidates: list[Path] = []
    if not pack_dir or not pack_dir.exists():
        return by_name, by_stem, color_candidates
    for p in sorted(pack_dir.rglob("*")):
        if not (p.is_file() and p.suffix.lower() in TEX_EXTS):
            continue
        name_l = p.name.lower()
        stem_l = p.stem.lower()
        by_name.setdefault(name_l, p)
        by_stem.setdefault(stem_l, p)
        if not any(w in stem_l for w in _SKIP_TEX_WORDS):
            color_candidates.append(p)
    # Prioritize albedo/basecolor/diffuse/texture_01_a style atlases
    def _rank(p: Path) -> tuple[int, str]:
        s = p.stem.lower()
        if any(k in s for k in ("albedo", "basecolor", "base_color", "diffuse")):
            return (0, s)
        if "texture_01_a" in s or "texture_01" in s:
            return (1, s)
        if "texture" in s or "atlas" in s or "color" in s:
            return (2, s)
        return (3, s)

    color_candidates.sort(key=_rank)
    return by_name, by_stem, color_candidates


def _get_or_create_principled_bsdf(mat):
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
        if out is None:
            out = nt.nodes.new("ShaderNodeOutputMaterial")
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return bsdf


def _assign_base_color_image(mat, img_path: Path) -> None:
    import bpy

    bsdf = _get_or_create_principled_bsdf(mat)
    nt = mat.node_tree
    tex_node = next((n for n in nt.nodes if n.type == "TEX_IMAGE" and n.name == "GAV_BaseColor"), None)
    if tex_node is None:
        tex_node = nt.nodes.new("ShaderNodeTexImage")
        tex_node.name = "GAV_BaseColor"
    img = bpy.data.images.load(str(img_path), check_existing=True)
    tex_node.image = img
    nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])


def _has_valid_base_color_image(mat) -> bool:
    if not mat.use_nodes or not mat.node_tree:
        return False
    bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return False
    inp = bsdf.inputs.get("Base Color")
    if inp is None or not inp.is_linked:
        return False
    from_node = inp.links[0].from_node
    if from_node.type == "TEX_IMAGE" and from_node.image is not None:
        abspath = Path(bpy_path_abspath(from_node.image.filepath))
        return abspath.exists() or from_node.image.packed_file is not None
    return False


def bpy_path_abspath(fp: str) -> str:
    import bpy

    return bpy.path.abspath(fp) if fp else ""


def _relink_and_assign_textures(
    pack_dir: Path | None,
    by_name: dict[str, Path],
    by_stem: dict[str, Path],
    color_candidates: list[Path],
    material_textures: dict[str, str],
) -> None:
    import bpy

    if not pack_dir or (not by_name and not by_stem):
        return

    # 1. Relink existing broken image references by exact name, then stem (e.g. .psd/.tga -> .png)
    for img in list(bpy.data.images):
        if not img.filepath:
            continue
        raw_name = img.filepath.replace("\\", "/").split("/")[-1]
        abspath = Path(bpy.path.abspath(img.filepath))
        if abspath.exists():
            continue
        matched = by_name.get(raw_name.lower()) or by_stem.get(Path(raw_name).stem.lower())
        if matched and matched.exists():
            img.filepath = str(matched)
            try:
                img.reload()
            except Exception:
                pass

    # 2. For materials still lacking a valid Base Color texture, apply .mat mapping or heuristic fallback
    for mat in bpy.data.materials:
        if _has_valid_base_color_image(mat):
            continue
        mat_key = mat.name.lower()
        mat_base = re.sub(r"\.\d+$", "", mat_key)  # strip Blender .001 suffix

        chosen: Path | None = None
        # 2a. Exact Unity .mat mapping
        mapped_name = material_textures.get(mat_key) or material_textures.get(mat_base)
        if mapped_name:
            chosen = by_name.get(mapped_name.lower()) or by_stem.get(Path(mapped_name).stem.lower())

        # 2b. Material name stem match
        if chosen is None:
            chosen = by_stem.get(mat_base)

        # 2c. If there's a clear pack atlas / primary color texture, fall back to it
        if chosen is None and color_candidates:
            # Prefer a texture whose name overlaps with the material name
            tokens = [t for t in re.split(r"[_\-\.\s]+", mat_base) if len(t) > 2]
            for cand in color_candidates:
                cs = cand.stem.lower()
                if any(t in cs for t in tokens):
                    chosen = cand
                    break
            if chosen is None:
                chosen = color_candidates[0]

        if chosen is not None and chosen.exists():
            try:
                _assign_base_color_image(mat, chosen)
            except Exception:
                pass

    # 3. Pack all valid images into memory so GLB export & thumbnail render reliably embed them
    for img in list(bpy.data.images):
        if img.packed_file is not None or not img.filepath:
            continue
        abspath = Path(bpy.path.abspath(img.filepath))
        if abspath.exists():
            try:
                img.pack()
            except Exception:
                pass


def _get_scene_bounds():
    import bpy
    from mathutils import Vector

    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if not meshes:
        return Vector((0.0, 0.0, 0.0)), Vector((1.0, 1.0, 1.0))

    min_co = Vector((float("inf"), float("inf"), float("inf")))
    max_co = Vector((float("-inf"), float("-inf"), float("-inf")))
    for obj in meshes:
        for corner in obj.bound_box:
            world_co = obj.matrix_world @ Vector(corner)
            min_co.x = min(min_co.x, world_co.x)
            min_co.y = min(min_co.y, world_co.y)
            min_co.z = min(min_co.z, world_co.z)
            max_co.x = max(max_co.x, world_co.x)
            max_co.y = max(max_co.y, world_co.y)
            max_co.z = max(max_co.z, world_co.z)
    return min_co, max_co


def _normalize_to_meters_bottom_center() -> None:
    import bpy

    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if not meshes:
        return

    min_co, max_co = _get_scene_bounds()
    center_x = (min_co.x + max_co.x) * 0.5
    center_y = (min_co.y + max_co.y) * 0.5
    min_z = min_co.z

    for obj in bpy.context.scene.objects:
        if obj.parent is None:
            obj.location.x -= center_x
            obj.location.y -= center_y
            obj.location.z -= min_z


def _setup_lighting_and_world(scene) -> None:
    import bpy

    # Neutral bright ambient world so shadowed faces remain clearly readable
    world = bpy.data.worlds.new("ThumbWorld")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs["Color"].default_value = (0.85, 0.88, 0.92, 1.0)
        bg.inputs["Strength"].default_value = 0.85

    # Key light
    key_data = bpy.data.lights.new(name="KeyLight", type="SUN")
    key_data.energy = 2.6
    key_obj = bpy.data.objects.new(name="KeyLight", object_data=key_data)
    key_obj.rotation_euler = (math.radians(48), 0.0, math.radians(42))
    scene.collection.objects.link(key_obj)

    # Soft fill light from opposite side
    fill_data = bpy.data.lights.new(name="FillLight", type="SUN")
    fill_data.energy = 1.1
    fill_obj = bpy.data.objects.new(name="FillLight", object_data=fill_data)
    fill_obj.rotation_euler = (math.radians(60), 0.0, math.radians(-135))
    scene.collection.objects.link(fill_obj)


def _render_thumbnail(output_thumb: Path) -> None:
    import bpy
    from mathutils import Vector

    scene = bpy.context.scene
    available_engines = {
        e.identifier for e in scene.render.bl_rna.properties["engine"].enum_items
    }
    for candidate in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "CYCLES", "BLENDER_WORKBENCH"):
        if candidate in available_engines:
            scene.render.engine = candidate
            break

    scene.render.resolution_x = 256
    scene.render.resolution_y = 256
    scene.render.film_transparent = True

    _setup_lighting_and_world(scene)

    min_co, max_co = _get_scene_bounds()
    center = (min_co + max_co) * 0.5
    size = max((max_co - min_co).length, 0.5)
    dist = size * 1.35

    cam_data = bpy.data.cameras.new(name="ThumbCam")
    cam_obj = bpy.data.objects.new(name="ThumbCam", object_data=cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    cam_obj.location = center + Vector((dist, -dist, dist * 0.72))
    direction = center - cam_obj.location
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    output_thumb.parent.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(output_thumb)
    bpy.ops.render.render(write_still=True)


def _process_one(
    input_path: Path,
    output_glb: Path,
    output_thumb: Path | None,
    pack_dir: Path | None = None,
    by_name: dict[str, Path] | None = None,
    by_stem: dict[str, Path] | None = None,
    color_candidates: list[Path] | None = None,
    material_textures: dict[str, str] | None = None,
) -> None:
    import bpy

    _clear_scene()
    _import_model(input_path)
    _relink_and_assign_textures(
        pack_dir,
        by_name or {},
        by_stem or {},
        color_candidates or [],
        material_textures or {},
    )
    _normalize_to_meters_bottom_center()

    output_glb.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(filepath=str(output_glb), export_format="GLB", export_yup=True)

    if output_thumb is not None:
        _render_thumbnail(output_thumb)


def main() -> None:
    argv = sys.argv
    if "--" not in argv:
        raise SystemExit("Expected arguments after '--'")
    args = argv[argv.index("--") + 1 :]
    if not args:
        raise SystemExit("No arguments provided after '--'")

    if args[0] == "--batch":
        manifest_path = Path(args[1]).resolve()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        pack_dir = Path(manifest["pack_dir"]).resolve() if manifest.get("pack_dir") else None
        material_textures = manifest.get("material_textures") or {}
        by_name, by_stem, color_candidates = _build_texture_indexes(pack_dir)

        jobs = manifest.get("jobs", [])
        total_jobs = len(jobs)
        for idx, job in enumerate(jobs, start=1):
            inp = Path(job["input"]).resolve()
            out_glb = Path(job["output_glb"]).resolve()
            out_thumb = Path(job["output_thumb"]).resolve() if job.get("output_thumb") else None
            print(f"[GAV_PROGRESS] {idx}/{total_jobs} {inp.name}", flush=True)
            try:
                _process_one(
                    inp,
                    out_glb,
                    out_thumb,
                    pack_dir=pack_dir,
                    by_name=by_name,
                    by_stem=by_stem,
                    color_candidates=color_candidates,
                    material_textures=material_textures,
                )
            except Exception as exc:
                print(f"[WARN] Failed {inp.name}: {exc}", file=sys.stderr, flush=True)
        return

    if len(args) < 2:
        raise SystemExit("Usage: blender --background --python blender_convert.py -- <input> <output_glb> [thumb_png]")

    input_path = Path(args[0]).resolve()
    output_glb = Path(args[1]).resolve()
    output_thumb = Path(args[2]).resolve() if len(args) > 2 else None
    _process_one(input_path, output_glb, output_thumb)


if __name__ == "__main__":
    main()
