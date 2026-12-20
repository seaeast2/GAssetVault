"""Main ingestion pipeline: unpack -> deduplicate -> extract metadata -> bundle PBR -> store in DB."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord, TextureBundleRecord
from gasset_vault.db.repository import VaultRepository
from gasset_vault.ingest.metadata import (
    compute_sha256,
    detect_pbr_role,
    extract_3d_metadata,
    extract_audio_metadata,
    extract_glb_animation_metadata,
    extract_image_metadata,
    generate_tags_from_path,
    is_animation_asset,
)
from gasset_vault.ingest.unpacker import (
    classify_extension,
    extract_unitypackage_material_textures,
    unpack_source,
)
from gasset_vault.resources import get_resource_path


@dataclass
class IngestResult:
    pack_name: str
    total_files: int = 0
    added_assets: int = 0
    deduplicated_assets: int = 0
    texture_bundles_created: int = 0
    errors: list[str] = field(default_factory=list)
    pack_results: list[dict[str, object]] = field(default_factory=list)


def _find_blender_executable(blender_path: str | None) -> str | None:
    if blender_path:
        return blender_path
    found = shutil.which("blender")
    if found:
        return found
    candidates = [
        Path(r"D:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"),
        Path(r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"),
    ]
    for root in [Path(r"C:\Program Files\Blender Foundation"), Path(r"D:\Program Files\Blender Foundation")]:
        if root.exists():
            candidates.extend(sorted(root.glob("Blender*/blender.exe"), reverse=True))
    for cand in candidates:
        if cand.exists():
            return str(cand)
    return None


def _try_blender_convert(
    blender_path: str | None,
    input_path: Path,
    output_glb: Path,
    output_thumb: Path,
) -> bool:
    exe = _find_blender_executable(blender_path)
    if not exe:
        return False
    script_path = get_resource_path("scripts/blender_convert.py")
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


_BLENDER_PROGRESS_RE = re.compile(r"\[GAV_PROGRESS\]\s+(\d+)/(\d+)\s+(.*)")


def _emit(cb: Callable[[dict[str, Any]], None] | None, **event: Any) -> None:
    if cb is not None:
        try:
            cb(event)
        except Exception:
            pass


def _run_blender_batch(
    blender_path: str | None,
    pack_dir: Path,
    jobs: list[dict[str, str]],
    cache_dir: Path,
    material_textures: dict[str, str] | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    pack_name: str = "",
) -> None:
    if not jobs:
        return
    exe = _find_blender_executable(blender_path)
    if not exe:
        return
    script_path = get_resource_path("scripts/blender_convert.py")
    if not script_path.exists():
        return

    manifest_dir = cache_dir / "manifests"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = manifest_dir / f"{pack_dir.name}.json"
    manifest_path.write_text(
        json.dumps(
            {
                "pack_dir": str(pack_dir),
                "material_textures": material_textures or {},
                "jobs": jobs,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cmd = [
        exe,
        "--background",
        "--python",
        str(script_path),
        "--",
        "--batch",
        str(manifest_path),
    ]
    _emit(
        progress_callback,
        phase="blender",
        current_pack=pack_name or pack_dir.name,
        file_index=0,
        file_total=len(jobs),
        current_item="",
        message=f"Blender 변환 준비 중 ({len(jobs)}개)...",
    )
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            m = _BLENDER_PROGRESS_RE.search(line)
            if m:
                idx = int(m.group(1))
                total = int(m.group(2))
                name = m.group(3).strip()
                _emit(
                    progress_callback,
                    phase="blender",
                    current_pack=pack_name or pack_dir.name,
                    file_index=idx,
                    file_total=total,
                    current_item=name,
                    message=f"Blender GLB 변환 ({idx}/{total}): {name}",
                )
        proc.wait(timeout=1800)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def ingest_source(
    source_path: Path,
    repo: VaultRepository,
    config: VaultConfig,
    pack_name: str | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> IngestResult:
    """Ingest a .zip, .unitypackage, directory, or single file into the Asset Vault."""
    config.ensure_dirs()
    resolved = source_path.resolve()
    resolved_pack_name = pack_name or resolved.stem
    pack_dir = config.vault_dir / resolved_pack_name

    _emit(
        progress_callback,
        phase="unpack",
        current_pack=resolved_pack_name,
        file_index=0,
        file_total=0,
        current_item=resolved.name,
        message=f"압축 해제 / 파일 스캔 중: {resolved_pack_name}",
    )
    extracted_files, source_engine = unpack_source(resolved, pack_dir)
    material_textures: dict[str, str] = {}
    if source_engine == "unity" and resolved.suffix.lower() == ".unitypackage":
        try:
            material_textures = extract_unitypackage_material_textures(resolved)
        except Exception:
            material_textures = {}
    pack = repo.get_or_create_pack(
        name=resolved_pack_name,
        source_path=str(resolved),
        source_engine=source_engine,
    )
    assert pack.id is not None

    result = IngestResult(pack_name=resolved_pack_name, total_files=len(extracted_files))
    # Track PBR bundles by (base_dir, material_name) -> {role: relative_path}
    pbr_groups: dict[tuple[str, str], dict[str, str]] = {}

    # Pre-scan 3D files needing Blender conversion and run Blender once per pack
    blender_jobs: list[dict[str, str]] = []
    blender_targets: dict[Path, tuple[Path, Path]] = {}
    for file_path in extracted_files:
        rel_path = file_path.relative_to(pack_dir).as_posix()
        ext = file_path.suffix.lower().lstrip(".")
        if classify_extension(ext) == "3d" and ext not in {"glb", "gltf"}:
            asset_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{resolved_pack_name}:{rel_path}"))
            candidate_glb = config.cache_dir / "glb" / f"{asset_id}.glb"
            candidate_thumb = config.thumbnails_dir / f"{asset_id}.png"
            blender_targets[file_path] = (candidate_glb, candidate_thumb)
            if not candidate_glb.exists() or not candidate_thumb.exists():
                blender_jobs.append(
                    {
                        "input": str(file_path),
                        "output_glb": str(candidate_glb),
                        "output_thumb": str(candidate_thumb),
                    }
                )

    _run_blender_batch(
        config.blender_path,
        pack_dir,
        blender_jobs,
        config.cache_dir,
        material_textures=material_textures,
        progress_callback=progress_callback,
        pack_name=resolved_pack_name,
    )

    total_extracted = len(extracted_files)
    _emit(
        progress_callback,
        phase="index",
        current_pack=resolved_pack_name,
        file_index=0,
        file_total=total_extracted,
        current_item="",
        message=f"메타데이터 추출 및 DB 등록 중 (0/{total_extracted})",
    )

    for idx, file_path in enumerate(extracted_files, start=1):
        try:
            rel_path = file_path.relative_to(pack_dir).as_posix()
            ext = file_path.suffix.lower().lstrip(".")
            asset_type = classify_extension(ext)
            sha256 = compute_sha256(file_path)

            existing = repo.find_by_sha256(sha256)
            if existing is not None and existing.pack_id == pack.id and existing.relative_path == rel_path:
                result.deduplicated_assets += 1
                if idx == total_extracted or idx % 5 == 0 or total_extracted <= 20:
                    _emit(
                        progress_callback,
                        phase="index",
                        current_pack=resolved_pack_name,
                        file_index=idx,
                        file_total=total_extracted,
                        current_item=file_path.name,
                        pack_added=result.added_assets,
                        pack_dedup=result.deduplicated_assets,
                        message=f"인덱싱 ({idx}/{total_extracted}): {file_path.name}",
                    )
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
                elif file_path in blender_targets:
                    candidate_glb, candidate_thumb = blender_targets[file_path]
                    if candidate_glb.exists():
                        glb_path = candidate_glb
                    if candidate_thumb.exists():
                        thumb_path = candidate_thumb

                parse_target = glb_path if (glb_path and glb_path.exists()) else file_path
                metadata = extract_3d_metadata(parse_target, rel_path=rel_path)
                anim_meta = extract_glb_animation_metadata(parse_target)
                if anim_meta:
                    metadata.update(anim_meta)
                if is_animation_asset(file_path.stem, rel_path, anim_meta):
                    asset_type = "animation"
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
            if idx == total_extracted or idx % 5 == 0 or total_extracted <= 20:
                _emit(
                    progress_callback,
                    phase="index",
                    current_pack=resolved_pack_name,
                    file_index=idx,
                    file_total=total_extracted,
                    current_item=file_path.name,
                    pack_added=result.added_assets,
                    pack_dedup=result.deduplicated_assets,
                    message=f"인덱싱 ({idx}/{total_extracted}): {file_path.name}",
                )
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


def ingest_source_recursive(
    source_path: Path,
    repo: VaultRepository,
    config: VaultConfig,
    pack_name: str | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> IngestResult:
    """Ingest a file, directory of loose assets, or directory containing nested .unitypackage/.zip archives."""
    resolved = source_path.resolve()
    if not resolved.is_dir():
        _emit(
            progress_callback,
            phase="scan",
            pack_index=1,
            pack_total=1,
            current_pack=pack_name or resolved.stem,
            message=f"단일 파일 처리 준비: {resolved.name}",
        )
        return ingest_source(
            resolved,
            repo=repo,
            config=config,
            pack_name=pack_name,
            progress_callback=progress_callback,
        )

    archives = sorted(
        p for p in resolved.rglob("*") if p.is_file() and p.suffix.lower() in {".unitypackage", ".zip"}
    )
    if not archives:
        _emit(
            progress_callback,
            phase="scan",
            pack_index=1,
            pack_total=1,
            current_pack=pack_name or resolved.name,
            message=f"폴더 처리 준비: {resolved.name}",
        )
        return ingest_source(
            resolved,
            repo=repo,
            config=config,
            pack_name=pack_name,
            progress_callback=progress_callback,
        )

    from gasset_vault.ingest.unpacker import STANDARD_EXTENSIONS

    has_loose = any(
        p.is_file() and p.suffix.lower().lstrip(".") in STANDARD_EXTENSIONS for p in resolved.rglob("*")
    )
    pack_total = len(archives) + (1 if has_loose else 0)
    _emit(
        progress_callback,
        phase="scan",
        pack_index=0,
        pack_total=pack_total,
        current_pack="",
        message=f"총 {pack_total}개 팩/항목 발견 (아카이브 {len(archives)}개{', 개별 에셋 포함' if has_loose else ''})",
    )

    agg = IngestResult(pack_name=pack_name or resolved.name)
    for pack_idx, archive in enumerate(archives, start=1):
        def _archive_cb(ev: dict[str, Any], _pi: int = pack_idx, _pt: int = pack_total) -> None:
            _emit(progress_callback, pack_index=_pi, pack_total=_pt, **ev)

        try:
            sub = ingest_source(
                archive,
                repo=repo,
                config=config,
                pack_name=archive.stem,
                progress_callback=_archive_cb,
            )
            agg.total_files += sub.total_files
            agg.added_assets += sub.added_assets
            agg.deduplicated_assets += sub.deduplicated_assets
            agg.texture_bundles_created += sub.texture_bundles_created
            agg.errors.extend(f"[{archive.name}] {e}" for e in sub.errors)
            agg.pack_results.append(
                {
                    "pack_name": sub.pack_name,
                    "source": str(archive),
                    "total_files": sub.total_files,
                    "added_assets": sub.added_assets,
                    "deduplicated_assets": sub.deduplicated_assets,
                    "texture_bundles_created": sub.texture_bundles_created,
                    "errors": sub.errors,
                }
            )
            _emit(
                progress_callback,
                phase="pack_done",
                pack_index=pack_idx,
                pack_total=pack_total,
                current_pack=archive.stem,
                added_assets=agg.added_assets,
                deduplicated_assets=agg.deduplicated_assets,
                errors_count=len(agg.errors),
                message=f"팩 완료 ({pack_idx}/{pack_total}): {archive.stem}",
            )
        except Exception as exc:
            msg = f"[{archive.name}] {exc}"
            agg.errors.append(msg)
            agg.pack_results.append(
                {
                    "pack_name": archive.stem,
                    "source": str(archive),
                    "total_files": 0,
                    "added_assets": 0,
                    "deduplicated_assets": 0,
                    "texture_bundles_created": 0,
                    "errors": [str(exc)],
                }
            )
            _emit(
                progress_callback,
                phase="pack_done",
                pack_index=pack_idx,
                pack_total=pack_total,
                current_pack=archive.stem,
                added_assets=agg.added_assets,
                deduplicated_assets=agg.deduplicated_assets,
                errors_count=len(agg.errors),
                message=f"팩 실패 ({pack_idx}/{pack_total}): {archive.stem}",
            )

    # Also ingest any loose standard asset files inside the directory tree
    if has_loose:
        def _loose_cb(ev: dict[str, Any], _pi: int = pack_total, _pt: int = pack_total) -> None:
            _emit(progress_callback, pack_index=_pi, pack_total=_pt, **ev)

        loose_res = ingest_source(
            resolved,
            repo=repo,
            config=config,
            pack_name=pack_name or resolved.name,
            progress_callback=_loose_cb,
        )
        agg.total_files += loose_res.total_files
        agg.added_assets += loose_res.added_assets
        agg.deduplicated_assets += loose_res.deduplicated_assets
        agg.texture_bundles_created += loose_res.texture_bundles_created
        agg.errors.extend(loose_res.errors)
        agg.pack_results.append(
            {
                "pack_name": loose_res.pack_name,
                "source": str(resolved),
                "total_files": loose_res.total_files,
                "added_assets": loose_res.added_assets,
                "deduplicated_assets": loose_res.deduplicated_assets,
                "texture_bundles_created": loose_res.texture_bundles_created,
                "errors": loose_res.errors,
            }
        )

    return agg
