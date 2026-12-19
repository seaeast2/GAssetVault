"""Resource path resolution supporting both editable dev layout and PyInstaller bundles."""

from __future__ import annotations

import sys
from pathlib import Path


def get_bundle_root() -> Path:
    """Return the root directory containing bundled data files (sys._MEIPASS or repo root)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass).resolve()
    return Path(__file__).resolve().parents[2]


def get_resource_path(relative_path: str) -> Path:
    """Resolve a bundled resource path cleanly in both dev and frozen PyInstaller builds."""
    root = get_bundle_root()
    candidate = root / relative_path
    if candidate.exists():
        return candidate
    # Dev layout fallback: package lives under src/gasset_vault/...
    src_candidate = root / "src" / relative_path
    if src_candidate.exists():
        return src_candidate
    return candidate
