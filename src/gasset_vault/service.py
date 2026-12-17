"""Shared business logic for asset search and engine-profile-aware import."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from gasset_vault.config import VaultConfig
from gasset_vault.db.repository import VaultRepository
from gasset_vault.drive.storage import DriveClientProtocol, resolve_asset_file

EngineProfile = Literal["bevy", "unity", "unreal", "generic"]


class ImportResult(BaseModel):
    asset_id: str
    name: str
    engine_profile: EngineProfile
    exported_file: str
    relative_asset_path: str
    bounds_meters: list[float] | None = None
    pivot: str = "bottom_center"
    placement_type: str | None = None
    scale_hint: float = 1.0


def compute_scale_hint(source_unit: str, engine_profile: EngineProfile, is_normalized_glb: bool) -> float:
    """Compute recommended scale multiplier for the target engine."""
    effective_unit = "m" if is_normalized_glb else source_unit
    if engine_profile == "unreal":
        return 100.0 if effective_unit == "m" else 1.0
    # bevy, unity, generic all expect 1 unit = 1m
    return 0.01 if effective_unit == "cm" else 1.0


def import_asset_to_target(
    asset_id: str,
    target_dir: Path,
    repo: VaultRepository,
    config: VaultConfig,
    engine_profile: EngineProfile = "bevy",
    filename: str | None = None,
    drive_client: DriveClientProtocol | None = None,
) -> ImportResult:
    """Resolve an asset (local or Drive On-Demand) and copy it to target_dir for the given engine."""
    asset = repo.get_asset(asset_id)
    if asset is None:
        raise LookupError(f"Asset not found: {asset_id}")

    prefer_glb = engine_profile in ("bevy", "generic")
    src_path = resolve_asset_file(asset, config, prefer_glb=prefer_glb, drive_client=drive_client)
    is_glb = src_path.suffix.lower() in {".glb", ".gltf"}

    dest_dir = target_dir.expanduser().resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_name = filename or f"{asset.name}{src_path.suffix.lower()}"
    dest_path = dest_dir / dest_name
    shutil.copy2(src_path, dest_path)

    scale_hint = compute_scale_hint(asset.source_unit, engine_profile, is_normalized_glb=is_glb)

    return ImportResult(
        asset_id=asset.id,
        name=asset.name,
        engine_profile=engine_profile,
        exported_file=str(dest_path),
        relative_asset_path=dest_name,
        bounds_meters=asset.bounds_meters,
        pivot=asset.pivot,
        placement_type=asset.placement_type,
        scale_hint=scale_hint,
    )
