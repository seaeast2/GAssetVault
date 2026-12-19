"""Archive unpackers for .zip, .unitypackage, and directories."""

from __future__ import annotations

import re
import shutil
import tarfile
import zipfile
from pathlib import Path

MODEL_EXTS = {"fbx", "glb", "gltf", "obj"}
TEXTURE_EXTS = {"png", "jpg", "jpeg", "tga"}
AUDIO_EXTS = {"wav", "ogg", "mp3"}
STANDARD_EXTENSIONS = MODEL_EXTS | TEXTURE_EXTS | AUDIO_EXTS

_UNITY_TEX_PROP_RE = re.compile(r"^\s*-\s*(?:_MainTex|_BaseMap|_BaseColorMap|_Albedo|_Diffuse|_Texture)\s*:\s*$")
_UNITY_MTEX_GUID_RE = re.compile(r"m_Texture:\s*\{fileID:\s*\d+,\s*guid:\s*([0-9a-fA-F]{32})")


def _find_unity_mat_texture_guid(content: str) -> str | None:
    """Linear-time O(n) parser for Unity .mat main texture GUID (no regex backtracking)."""
    lines = content.splitlines()
    for i, line in enumerate(lines):
        if not _UNITY_TEX_PROP_RE.match(line):
            continue
        for j in range(i + 1, min(i + 8, len(lines))):
            nxt = lines[j]
            m = _UNITY_MTEX_GUID_RE.search(nxt)
            if m:
                return m.group(1).lower()
            if nxt.lstrip().startswith("- "):
                break
    return None


def classify_extension(ext: str) -> str:
    ext = ext.lower().lstrip(".")
    if ext in MODEL_EXTS:
        return "3d"
    if ext in TEXTURE_EXTS:
        return "texture"
    if ext in AUDIO_EXTS:
        return "audio"
    return "other"


def _safe_rel_path(raw_path: str) -> Path | None:
    normalized = raw_path.replace("\\", "/").strip("/")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return None
    return Path(*parts)


def unpack_zip(archive_path: Path, dest_dir: Path) -> list[Path]:
    """Extract standard asset files from a .zip archive into dest_dir."""
    extracted: list[Path] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = _safe_rel_path(info.filename)
            if rel is None:
                continue
            ext = rel.suffix.lower().lstrip(".")
            if ext not in STANDARD_EXTENSIONS:
                continue
            target = (dest_dir / rel).resolve()
            if not str(target).startswith(str(dest_dir.resolve())):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted.append(target)
    return extracted


def unpack_unitypackage(package_path: Path, dest_dir: Path) -> list[Path]:
    """Extract standard asset files from a .unitypackage (tar.gz with GUID/pathname + GUID/asset)."""
    extracted: list[Path] = []
    dest_dir.mkdir(parents=True, exist_ok=True)

    pathnames: dict[str, str] = {}
    asset_members: dict[str, tarfile.TarInfo] = {}

    with tarfile.open(package_path, "r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            parts = member.name.replace("\\", "/").strip("/").split("/")
            if len(parts) < 2:
                continue
            guid, filename = parts[0], parts[1]
            if filename == "pathname":
                f = tf.extractfile(member)
                if f is not None:
                    raw = f.read().decode("utf-8", errors="replace").splitlines()[0].strip()
                    pathnames[guid] = raw
            elif filename == "asset":
                asset_members[guid] = member

        for guid, member in asset_members.items():
            raw_pathname = pathnames.get(guid)
            if not raw_pathname:
                continue
            rel = _safe_rel_path(raw_pathname)
            if rel is None:
                continue
            ext = rel.suffix.lower().lstrip(".")
            if ext not in STANDARD_EXTENSIONS:
                continue
            target = (dest_dir / rel).resolve()
            if not str(target).startswith(str(dest_dir.resolve())):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is not None:
                with src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted.append(target)

    return extracted


def extract_unitypackage_material_textures(package_path: Path) -> dict[str, str]:
    """Parse Unity .mat YAML files inside a .unitypackage and map material_name.lower() -> texture filename."""
    pathnames: dict[str, str] = {}
    mat_members: dict[str, tarfile.TarInfo] = {}
    mapping: dict[str, str] = {}

    with tarfile.open(package_path, "r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            parts = member.name.replace("\\", "/").strip("/").split("/")
            if len(parts) < 2:
                continue
            guid, filename = parts[0], parts[1]
            if filename == "pathname":
                f = tf.extractfile(member)
                if f is not None:
                    raw = f.read().decode("utf-8", errors="replace").splitlines()[0].strip()
                    pathnames[guid] = raw
            elif filename == "asset":
                mat_members[guid] = member

        for guid, member in mat_members.items():
            raw_path = pathnames.get(guid, "")
            if not raw_path.lower().endswith(".mat"):
                continue
            f = tf.extractfile(member)
            if f is None:
                continue
            try:
                content = f.read().decode("utf-8", errors="replace")
            except Exception:
                continue
            tex_guid = _find_unity_mat_texture_guid(content)
            if not tex_guid:
                continue
            tex_path = pathnames.get(tex_guid)
            if not tex_path:
                continue
            tex_ext = Path(tex_path).suffix.lower().lstrip(".")
            if tex_ext not in TEXTURE_EXTS:
                continue
            mat_name = Path(raw_path).stem.lower()
            tex_name = Path(tex_path).name
            mapping[mat_name] = tex_name
            if mat_name.endswith("_mat"):
                mapping.setdefault(mat_name[:-4], tex_name)

    return mapping


def copy_directory_assets(source_dir: Path, dest_dir: Path) -> list[Path]:
    """Copy standard asset files from a source directory into dest_dir preserving structure."""
    extracted: list[Path] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    for file_path in source_dir.rglob("*"):
        if not file_path.is_file():
            continue
        ext = file_path.suffix.lower().lstrip(".")
        if ext not in STANDARD_EXTENSIONS:
            continue
        rel = file_path.relative_to(source_dir)
        target = dest_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file_path, target)
        extracted.append(target)
    return extracted


def unpack_source(source_path: Path, dest_dir: Path) -> tuple[list[Path], str]:
    """Unpack a .zip, .unitypackage, directory, or single asset file.

    Returns (extracted_files, detected_source_engine).
    """
    if source_path.is_dir():
        return copy_directory_assets(source_path, dest_dir), "generic"

    suffix = source_path.suffix.lower()
    if suffix == ".zip":
        return unpack_zip(source_path, dest_dir), "generic"
    if suffix == ".unitypackage":
        return unpack_unitypackage(source_path, dest_dir), "unity"

    ext = suffix.lstrip(".")
    if ext in STANDARD_EXTENSIONS:
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / source_path.name
        shutil.copy2(source_path, target)
        return [target], "generic"

    raise ValueError(f"Unsupported asset source: {source_path}")
