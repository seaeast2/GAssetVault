"""Main ingestion pipeline: unpack -> deduplicate -> extract metadata -> bundle PBR -> store in DB."""

from __future__ import annotations

import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord, TextureBundleRecord
from gasset_vault.db.repository import VaultRepository
from gasset_vault.ingest.metadata import (
    compute_sha256,
    detect_pbr_role,
    extract_3d_metadata,
    extract_audio_metadata,
    extract_image_metadata,
    generate_tags_from_path,
)
from gasset_vault.ingest.unpacker import classify_extension, unpack_source


@dataclass
class IngestResult:
    pack_name: str
    total_files: int = 0
    added_assets: int = 0
    deduplicated_assets: int = 0
    texture_bundles_created: int = 0
    errors: list[str] = field(default_factory=list)


def _try_blender_convert(
    blender_path: str | None,
    input_path: Path,
    output_glb: Path,
    output_thumb: Path,
) -> bool:
    exe = blender_path or shutil.which("blender")
    if not exe:
        return False
    script_path = Path(__file__).resolve().parents[3] / "scripts" / "blender_convert.py"
    if not script_path.exists():
        return False
    cmd = [
        exe,
        "--background",
        "--python",
        str(script_path),
        "--",
        str(input_path),
        str(output_glb),
        str(output_thumb),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    return proc.returncode == 0 and output_glb.exists()


def ingest_source(
    source_path: Path,
    repo: VaultRepository,
    config: VaultConfig,
    pack_name: str | None = None,
) -> IngestResult:
    """Ingest a .zip, .unitypackage, directory, or single file into the Asset Vault."""
    config.ensure_dirs()
    resolved = source_path.resolve()
    resolved_pack_name = pack_name or resolved.stem
    pack_dir = config.vault_dir / resolved_pack_name

    extracted_files, source_engine = unpack_source(resolved, pack_dir)
    pack = repo.get_or_create_pack(
        name=resolved_pack_name,
        source_path=str(resolved),
        source_engine=source_engine,
    )
    assert pack.id is not None

    result = IngestResult(pack_name=resolved_pack_name, total_files=len(extracted_files))
    # Track PBR bundles by (base_dir, material_name) -> {role: relative_path}
    pbr_groups: dict[tuple[str, str], dict[str, str]] = {}

    for file_path in extracted_files:
        try:
            rel_path = file_path.relative_to(pack_dir).as_posix()
            ext = file_path.suffix.lower().lstrip(".")
            asset_type = classify_extension(ext)
            sha256 = compute_sha256(file_path)

            existing = repo.find_by_sha256(sha256)
            if existing is not None and existing.pack_id == pack.id and existing.relative_path == rel_path:
                result.deduplicated_assets += 1
                continue
            if existing is not None and existing.pack_id != pack.id:
                result.deduplicated_assets += 1

            asset_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{resolved_pack_name}:{rel_path}"))
            thumb_path: Path | None = None
            glb_path: Path | None = None
            metadata: dict[str, object] = {}
            bounds_meters: list[float] | None = None
            source_unit = "m"
            pivot = "bottom_center"
            placement_type: str | None = None

            if asset_type == "texture":
                thumb_path = config.thumbnails_dir / f"{asset_id}.png"
                metadata = extract_image_metadata(file_path, thumbnail_path=thumb_path)
                pbr = detect_pbr_role(file_path.stem)
                if pbr is not None:
                    mat_name, role = pbr
                    base_dir = Path(rel_path).parent.as_posix()
                    pbr_groups.setdefault((base_dir, mat_name), {})[role] = rel_path

            elif asset_type == "audio":
                metadata = extract_audio_metadata(file_path)

            elif asset_type == "3d":
                if ext in {"glb", "gltf"}:
                    glb_path = file_path
                else:
                    candidate_glb = config.cache_dir / "glb" / f"{asset_id}.glb"
                    candidate_thumb = config.thumbnails_dir / f"{asset_id}.png"
                    if _try_blender_convert(config.blender_path, file_path, candidate_glb, candidate_thumb):
                        glb_path = candidate_glb
                        if candidate_thumb.exists():
                            thumb_path = candidate_thumb

                parse_target = glb_path if (glb_path and glb_path.exists()) else file_path
                metadata = extract_3d_metadata(parse_target, rel_path=rel_path)
                bounds_meters = metadata.get("bounds_meters")  # type: ignore[assignment]
                source_unit = str(metadata.get("source_unit", "m"))
                pivot = str(metadata.get("pivot", "bottom_center"))
                placement_type = metadata.get("placement_type")  # type: ignore[assignment]

            tags = generate_tags_from_path(rel_path, asset_type, extra_tags=[resolved_pack_name])
            record = AssetRecord(
                id=asset_id,
                pack_id=pack.id,
                pack_name=pack.name,
                name=file_path.stem,
                relative_path=rel_path,
                asset_type=asset_type,
                ext=ext,
                sha256=sha256,
                file_size=file_path.stat().st_size,
                local_path=str(file_path),
                glb_path=str(glb_path) if glb_path else None,
                thumbnail_path=str(thumb_path) if (thumb_path and thumb_path.exists()) else None,
                source_unit=source_unit,
                bounds_meters=bounds_meters,
                pivot=pivot,
                placement_type=placement_type,
                metadata=metadata,
                tags=tags,
            )
            repo.upsert_asset(record)
            result.added_assets += 1
        except Exception as exc:
            result.errors.append(f"{file_path.name}: {exc}")

    for (base_dir, mat_name), maps in pbr_groups.items():
        if len(maps) >= 1:
            repo.upsert_texture_bundle(
                TextureBundleRecord(
                    pack_id=pack.id,
                    material_name=mat_name,
                    base_dir=base_dir,
                    maps=maps,
                )
            )
            result.texture_bundles_created += 1

    return result
