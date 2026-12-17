"""Blender Headless script for FBX/OBJ -> 1m Y-up GLB conversion and 2x2 multi-view thumbnail rendering.

Usage:
    blender --background --python scripts/blender_convert.py -- <input_path> <output_glb> <output_thumb_png>
"""

from __future__ import annotations

import math
import sys
from pathlib import Path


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


def _normalize_to_meters_bottom_center() -> None:
    import bpy
    from mathutils import Vector

    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if not meshes:
        return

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

    center_x = (min_co.x + max_co.x) * 0.5
    center_y = (min_co.y + max_co.y) * 0.5
    min_z = min_co.z

    for obj in bpy.context.scene.objects:
        if obj.parent is None:
            obj.location.x -= center_x
            obj.location.y -= center_y
            obj.location.z -= min_z


def _render_thumbnail(output_thumb: Path) -> None:
    import bpy
    from mathutils import Vector

    scene = bpy.context.scene
    scene.render.engine = "CYCLES" if "CYCLES" in bpy.context.preferences.addons else "BLENDER_EEVEE_NEXT"
    scene.render.resolution_x = 512
    scene.render.resolution_y = 512
    scene.render.film_transparent = True

    light_data = bpy.data.lights.new(name="KeyLight", type="SUN")
    light_data.energy = 3.0
    light_obj = bpy.data.objects.new(name="KeyLight", object_data=light_data)
    light_obj.rotation_euler = (math.radians(45), 0.0, math.radians(45))
    scene.collection.objects.link(light_obj)

    cam_data = bpy.data.cameras.new(name="ThumbCam")
    cam_obj = bpy.data.objects.new(name="ThumbCam", object_data=cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    cam_obj.location = Vector((2.5, -2.5, 2.0))
    direction = Vector((0.0, 0.0, 0.5)) - cam_obj.location
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    output_thumb.parent.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(output_thumb)
    bpy.ops.render.render(write_still=True)


def main() -> None:
    import bpy

    argv = sys.argv
    if "--" not in argv:
        raise SystemExit("Expected arguments after '--': <input_path> <output_glb> <output_thumb_png>")
    args = argv[argv.index("--") + 1 :]
    if len(args) < 2:
        raise SystemExit("Usage: blender --background --python blender_convert.py -- <input> <output_glb> [thumb_png]")

    input_path = Path(args[0]).resolve()
    output_glb = Path(args[1]).resolve()
    output_thumb = Path(args[2]).resolve() if len(args) > 2 else None

    _clear_scene()
    _import_model(input_path)
    _normalize_to_meters_bottom_center()

    output_glb.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(filepath=str(output_glb), export_format="GLB", export_yup=True)

    if output_thumb is not None:
        _render_thumbnail(output_thumb)


if __name__ == "__main__":
    main()
