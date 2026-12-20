"""Metadata extraction, SHA-256 hashing, PBR texture bundling, and thumbnail generation."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from PIL import Image
import mutagen
import trimesh

PBR_ROLE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("albedo", re.compile(r"(?:_|-|\.)(albedo|basecolor|base_color|color|diffuse|col|bc)$", re.I)),
    ("normal", re.compile(r"(?:_|-|\.)(normal|norm|nrm|nor)$", re.I)),
    ("roughness", re.compile(r"(?:_|-|\.)(roughness|rough|rgh)$", re.I)),
    ("metallic", re.compile(r"(?:_|-|\.)(metallic|metalness|metal|met)$", re.I)),
    ("ao", re.compile(r"(?:_|-|\.)(ao|ambientocclusion|ambient_occlusion|occlusion)$", re.I)),
    ("emission", re.compile(r"(?:_|-|\.)(emission|emissive|emit)$", re.I)),
    ("height", re.compile(r"(?:_|-|\.)(height|disp|displacement|bump)$", re.I)),
]


def compute_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def extract_image_metadata(
    file_path: Path, thumbnail_path: Path | None = None, thumb_size: int = 256
) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    try:
        with Image.open(file_path) as img:
            meta["width"] = img.width
            meta["height"] = img.height
            meta["mode"] = img.mode
            meta["has_alpha"] = "A" in img.getbands()
            if thumbnail_path is not None:
                thumbnail_path.parent.mkdir(parents=True, exist_ok=True)
                thumb = img.copy()
                thumb.thumbnail((thumb_size, thumb_size))
                if thumb.mode not in ("RGB", "RGBA"):
                    thumb = thumb.convert("RGBA")
                thumb.save(thumbnail_path, format="PNG")
    except Exception as exc:
        meta["parse_error"] = str(exc)
    return meta


def extract_audio_metadata(file_path: Path) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    try:
        audio = mutagen.File(str(file_path))
        if audio is not None and audio.info is not None:
            meta["duration_sec"] = round(float(getattr(audio.info, "length", 0.0)), 3)
            if hasattr(audio.info, "sample_rate"):
                meta["sample_rate"] = int(audio.info.sample_rate)
            if hasattr(audio.info, "channels"):
                meta["channels"] = int(audio.info.channels)
    except Exception as exc:
        meta["parse_error"] = str(exc)
    return meta


def infer_placement_type(bounds_meters: list[float], name: str, rel_path: str) -> str:
    """Heuristically classify placement_type from bounding box ratios and path keywords."""
    lower = f"{name} {rel_path}".lower()
    w, h, d = bounds_meters
    if any(k in lower for k in ("floor", "tile", "ground", "pavement")):
        if h <= max(w, d) * 0.25:
            return "floor_tile"
    if any(k in lower for k in ("wall", "door", "window", "poster", "painting")):
        return "wall_mounted"
    if any(k in lower for k in ("ceiling", "chandelier", "lamp_ceiling")):
        return "ceiling"
    if h <= max(w, d) * 0.2 and max(w, d) >= 0.5:
        return "floor_tile"
    return "floor_prop"


_ANIM_PATH_KEYWORDS = (
    "/animation/",
    "/animations/",
    "/anim/",
    "/anims/",
    "/locomotion/",
    "/mocap/",
    "/mixamo/",
)


def extract_glb_animation_metadata(file_path: Path) -> dict[str, Any]:
    """Read animation clips, durations, skin/bone counts, and mesh presence from a GLB/GLTF via pygltflib."""
    ext = file_path.suffix.lower().lstrip(".")
    if ext not in {"glb", "gltf"} or not file_path.exists():
        return {}
    try:
        from pygltflib import GLTF2

        gltf = GLTF2().load(str(file_path))
        has_mesh = bool(gltf.meshes)
        animations = gltf.animations or []
        skins = gltf.skins or []

        animation_names = [a.name or f"clip_{i}" for i, a in enumerate(animations)]
        max_duration = 0.0
        accessors = gltf.accessors or []
        for anim in animations:
            for sampler in (anim.samplers or []):
                idx = sampler.input
                if idx is not None and 0 <= idx < len(accessors):
                    acc = accessors[idx]
                    if acc.max:
                        max_duration = max(max_duration, float(acc.max[0]))

        bone_count = sum(len(s.joints or []) for s in skins)
        meta: dict[str, Any] = {
            "has_mesh": has_mesh,
            "animation_count": len(animations),
            "skin_count": len(skins),
            "bone_count": bone_count,
        }
        if animation_names:
            meta["animation_names"] = animation_names[:20]
        if max_duration > 0.0:
            meta["duration_sec"] = round(max_duration, 3)
        return meta
    except Exception:
        return {}


def is_animation_asset(name: str, rel_path: str, anim_meta: dict[str, Any]) -> bool:
    """Determine whether a 3D file should be classified as asset_type='animation'."""
    norm = f"/{rel_path.replace(chr(92), '/').lower()}/"
    has_anim_keyword = any(k in norm for k in _ANIM_PATH_KEYWORDS) or ("@" in name)
    anim_count = int(anim_meta.get("animation_count", 0))
    has_mesh = anim_meta.get("has_mesh")

    # Pure animation clip (no mesh, has animation clips)
    if anim_count > 0 and has_mesh is False:
        return True
    # Path/Unity '@' naming explicitly indicates an animation clip
    if has_anim_keyword and (anim_count > 0 or has_mesh is not True):
        return True
    return False


def extract_3d_metadata(file_path: Path, rel_path: str = "") -> dict[str, Any]:
    """Extract 3D bounds, vertex/face counts, and detect cm-vs-m unit heuristics."""
    meta: dict[str, Any] = {}
    ext = file_path.suffix.lower().lstrip(".")
    if ext not in {"glb", "gltf", "obj"}:
        # FBX requires Blender Headless for full geometry parsing
        meta["requires_blender_conversion"] = True
        return meta

    try:
        loaded = trimesh.load(str(file_path), force="scene")
        if isinstance(loaded, trimesh.Scene):
            extents = loaded.extents if not loaded.is_empty else [0.0, 0.0, 0.0]
            geoms = list(loaded.geometry.values())
            vertex_count = sum(int(len(g.vertices)) for g in geoms if hasattr(g, "vertices"))
            face_count = sum(int(len(g.faces)) for g in geoms if hasattr(g, "faces"))
        else:
            extents = loaded.extents
            vertex_count = int(len(loaded.vertices))
            face_count = int(len(loaded.faces))

        raw_bounds = [round(float(extents[0]), 4), round(float(extents[1]), 4), round(float(extents[2]), 4)]
        max_dim = max(raw_bounds) if raw_bounds else 0.0

        # Heuristic: props/furniture larger than 30m are likely exported in cm
        source_unit = "m"
        bounds_meters = raw_bounds
        if max_dim > 30.0:
            source_unit = "cm"
            bounds_meters = [round(v * 0.01, 4) for v in raw_bounds]
            meta["unit_heuristic_applied"] = True

        meta["bounds_meters"] = bounds_meters
        meta["source_unit"] = source_unit
        meta["vertex_count"] = vertex_count
        meta["face_count"] = face_count
        meta["pivot"] = "bottom_center"
        meta["placement_type"] = infer_placement_type(bounds_meters, file_path.stem, rel_path)
    except Exception as exc:
        meta["parse_error"] = str(exc)

    return meta


def detect_pbr_role(stem: str) -> tuple[str, str] | None:
    """Return (material_name, role) if filename stem matches a PBR texture suffix."""
    for role, pattern in PBR_ROLE_PATTERNS:
        m = pattern.search(stem)
        if m:
            material_name = stem[: m.start()].strip("_-.")
            if material_name:
                return material_name, role
    return None


def generate_tags_from_path(rel_path: str, asset_type: str, extra_tags: list[str] | None = None) -> list[str]:
    """Extract searchable lowercase tags from relative file path and type."""
    tokens = re.split(r"[/\\_\-\.\s]+", rel_path.lower())
    stop = {"assets", "asset", "textures", "models", "audio", "prefabs", "materials", ""}
    seen: set[str] = set()
    tags: list[str] = []
    for t in [asset_type, *(extra_tags or []), *tokens]:
        if t and t not in stop and len(t) > 1 and t not in seen:
            seen.add(t)
            tags.append(t)
    return tags
