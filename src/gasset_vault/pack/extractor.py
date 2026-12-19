"""Safe ZIP extraction utilities with Zip Slip prevention and integrity checks."""

from __future__ import annotations

import hashlib
import os
import zipfile
from pathlib import Path, PurePosixPath


class UnsafeArchivePathError(ValueError):
    """Raised when an archive member attempts path traversal or uses an unsafe path."""


def validate_entry_path(entry_path: str) -> PurePosixPath:
    """Validate that an archive member path is relative and free of '..' traversal."""
    normalized = entry_path.replace("\\", "/")
    if not normalized or normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise UnsafeArchivePathError(f"Absolute archive path rejected: {entry_path}")
    pure = PurePosixPath(normalized)
    if any(part == ".." for part in pure.parts):
        raise UnsafeArchivePathError(f"Path traversal archive entry rejected: {entry_path}")
    if any(part == "" for part in pure.parts):
        raise UnsafeArchivePathError(f"Invalid empty segment in archive entry: {entry_path}")
    return pure


def compute_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def extract_entry_to_path(
    archive_path: Path,
    entry_path: str,
    dest_path: Path,
    expected_sha256: str | None = None,
) -> Path:
    """Safely extract a single member from a ZIP Storage Pack to dest_path atomically."""
    safe_rel = validate_entry_path(entry_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.{os.getpid()}.tmp")

    h = hashlib.sha256()
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            with zf.open(str(safe_rel), "r") as src, open(tmp_path, "wb") as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)
                    h.update(chunk)
        actual_sha = h.hexdigest()
        if expected_sha256 and actual_sha.lower() != expected_sha256.lower():
            raise ValueError(
                f"SHA-256 mismatch for '{entry_path}' in '{archive_path.name}': "
                f"expected {expected_sha256}, got {actual_sha}"
            )
        os.replace(tmp_path, dest_path)
        return dest_path
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def extract_zip_to_dir(archive_path: Path, dest_dir: Path) -> list[Path]:
    """Safely extract all valid members of a ZIP archive into dest_dir."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            safe_rel = validate_entry_path(info.filename)
            if safe_rel.name == "manifest.json" and len(safe_rel.parts) == 1:
                continue
            target = (dest_root / Path(*safe_rel.parts)).resolve()
            if not str(target).startswith(str(dest_root)):
                raise UnsafeArchivePathError(f"Extraction escapes target dir: {info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)
            extracted.append(target)
    return extracted
