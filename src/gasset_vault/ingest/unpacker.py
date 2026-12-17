"""Archive unpackers for .zip, .unitypackage, and directories."""

from __future__ import annotations

import shutil
import tarfile
import zipfile
from pathlib import Path

MODEL_EXTS = {"fbx", "glb", "gltf", "obj"}
TEXTURE_EXTS = {"png", "jpg", "jpeg", "tga"}
AUDIO_EXTS = {"wav", "ogg", "mp3"}
STANDARD_EXTENSIONS = MODEL_EXTS | TEXTURE_EXTS | AUDIO_EXTS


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

    # First pass: map GUID -> pathname and GUID -> asset member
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
