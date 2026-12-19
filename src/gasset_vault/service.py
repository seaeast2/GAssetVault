"""Shared business logic for asset search, Pack-Cache resolution, and engine-profile-aware import."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from gasset_vault.cache.manager import PackCacheManager
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetAccessLog, AssetRecord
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
    storage_pack_id: int | None = None
    cache_hit: bool = True
    download_ms: int = 0
    extract_ms: int = 0
    dependencies: list[str] = Field(default_factory=list)


def compute_scale_hint(source_unit: str, engine_profile: EngineProfile, is_normalized_glb: bool) -> float:
    """Compute recommended scale multiplier for the target engine."""
    effective_unit = "m" if is_normalized_glb else source_unit
    if engine_profile == "unreal":
        return 100.0 if effective_unit == "m" else 1.0
    # bevy, unity, generic all expect 1 unit = 1m
    return 0.01 if effective_unit == "cm" else 1.0


def _resolve_via_pack_or_legacy(
    asset: AssetRecord,
    repo: VaultRepository,
    config: VaultConfig,
    *,
    prefer_glb: bool,
    allow_download: bool = True,
    allow_local_packed: bool = True,
    cache_manager: PackCacheManager | None = None,
    drive_client: DriveClientProtocol | None = None,
) -> tuple[Path, int | None, bool, int, int]:
    """Resolve an asset file using Tier 2 / Tier 1 Storage Pack cache, or legacy loose files.

    Returns (local_path, storage_pack_id, cache_hit, download_ms, extract_ms).
    """
    variant_order = ["glb", "orig"] if prefer_glb else ["orig", "glb"]
    for variant in variant_order:
        entry = repo.get_asset_pack_entry(asset.id, variant)
        if entry is not None:
            cm = cache_manager or PackCacheManager(config, repo, drive_client=drive_client)
            ext = "glb" if variant == "glb" else asset.ext
            extracted = cm.extract_asset_entry(
                entry,
                ext=ext,
                allow_download=allow_download,
                allow_local_packed=allow_local_packed,
            )
            return (
                extracted.local_file_path,
                extracted.storage_pack_id,
                extracted.cache_hit,
                extracted.download_ms,
                extracted.extract_ms,
            )

    # Fallback: legacy local file or per-file Drive download
    local_candidates = (
        [asset.glb_path, asset.local_path] if prefer_glb else [asset.local_path, asset.glb_path]
    )
    for raw in local_candidates:
        if raw and Path(raw).exists():
            return Path(raw), None, True, 0, 0

    src_path = resolve_asset_file(asset, config, prefer_glb=prefer_glb, drive_client=drive_client)
    return src_path, None, False, 0, 0


def resolve_asset_for_serving(
    asset: AssetRecord,
    repo: VaultRepository,
    config: VaultConfig,
    *,
    prefer_glb: bool = True,
    allow_download: bool = True,
    cache_manager: PackCacheManager | None = None,
    drive_client: DriveClientProtocol | None = None,
) -> Path:
    path, storage_pack_id, cache_hit, download_ms, extract_ms = _resolve_via_pack_or_legacy(
        asset,
        repo,
        config,
        prefer_glb=prefer_glb,
        allow_download=allow_download,
        cache_manager=cache_manager,
        drive_client=drive_client,
    )
    repo.record_access_log(
        AssetAccessLog(
            asset_id=asset.id,
            storage_pack_id=storage_pack_id,
            cache_hit=cache_hit,
            download_ms=download_ms,
            extract_ms=extract_ms,
        )
    )
    return path


def _export_pbr_dependencies(
    asset: AssetRecord,
    dest_dir: Path,
    repo: VaultRepository,
    config: VaultConfig,
    *,
    cache_manager: PackCacheManager | None,
    drive_client: DriveClientProtocol | None,
) -> list[str]:
    if asset.asset_type != "texture":
        return []
    exported: list[str] = []
    for bundle in repo.list_texture_bundles(pack_id=asset.pack_id):
        if asset.relative_path not in bundle.maps.values():
            continue
        for _, rel_path in bundle.maps.items():
            if rel_path == asset.relative_path:
                continue
            dep = repo.find_asset_by_relative_path(asset.pack_id, rel_path)
            if dep is None:
                continue
            try:
                dep_path, _, _, _, _ = _resolve_via_pack_or_legacy(
                    dep,
                    repo,
                    config,
                    prefer_glb=False,
                    cache_manager=cache_manager,
                    drive_client=drive_client,
                )
                dep_dest = dest_dir / f"{dep.name}{dep_path.suffix.lower()}"
                shutil.copy2(dep_path, dep_dest)
                exported.append(dep_dest.name)
            except Exception:
                continue
    return exported


def import_asset_to_target(
    asset_id: str,
    target_dir: Path,
    repo: VaultRepository,
    config: VaultConfig,
    engine_profile: EngineProfile = "bevy",
    filename: str | None = None,
    project_id: str | None = None,
    include_dependencies: bool = True,
    allow_download: bool = True,
    allow_local_packed: bool = True,
    cache_manager: PackCacheManager | None = None,
    drive_client: DriveClientProtocol | None = None,
) -> ImportResult:
    """Resolve an asset (Tier 2/Tier 1 pack cache or Drive On-Demand) and copy to target_dir."""
    asset = repo.get_asset(asset_id)
    if asset is None:
        raise LookupError(f"Asset not found: {asset_id}")

    prefer_glb = engine_profile in ("bevy", "generic")
    src_path, storage_pack_id, cache_hit, download_ms, extract_ms = _resolve_via_pack_or_legacy(
        asset,
        repo,
        config,
        prefer_glb=prefer_glb,
        allow_download=allow_download,
        allow_local_packed=allow_local_packed,
        cache_manager=cache_manager,
        drive_client=drive_client,
    )
    is_glb = src_path.suffix.lower() in {".glb", ".gltf"}

    dest_dir = target_dir.expanduser().resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_name = filename or f"{asset.name}{src_path.suffix.lower()}"
    dest_path = dest_dir / dest_name
    shutil.copy2(src_path, dest_path)

    dependencies: list[str] = []
    if include_dependencies:
        dependencies = _export_pbr_dependencies(
            asset,
            dest_dir,
            repo,
            config,
            cache_manager=cache_manager,
            drive_client=drive_client,
        )

    repo.record_access_log(
        AssetAccessLog(
            asset_id=asset.id,
            storage_pack_id=storage_pack_id,
            project_id=project_id,
            engine_profile=engine_profile,
            cache_hit=cache_hit,
            download_ms=download_ms,
            extract_ms=extract_ms,
        )
    )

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
        storage_pack_id=storage_pack_id,
        cache_hit=cache_hit,
        download_ms=download_ms,
        extract_ms=extract_ms,
        dependencies=dependencies,
    )
