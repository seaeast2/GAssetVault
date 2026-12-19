"""Size-based immutable Storage Pack builder (~100 MiB ZIP64 volumes)."""

from __future__ import annotations

import hashlib
import json
import os
import random
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetPackEntry, AssetVariant, StoragePackRecord, StoragePackTier
from gasset_vault.db.repository import VaultRepository
from gasset_vault.pack.extractor import compute_sha256, validate_entry_path

ALREADY_COMPRESSED_EXTS = {
    "png",
    "jpg",
    "jpeg",
    "webp",
    "ogg",
    "mp3",
    "zip",
    "gz",
    "zst",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _compression_for_path(file_path: Path) -> int:
    ext = file_path.suffix.lower().lstrip(".")
    if ext in ALREADY_COMPRESSED_EXTS:
        return zipfile.ZIP_STORED
    return zipfile.ZIP_DEFLATED


@dataclass
class PackCandidate:
    asset_id: str
    variant: AssetVariant
    tier: StoragePackTier
    source_path: Path
    source_pack_name: str
    relative_path: str
    asset_type: str
    name: str
    sha256: str
    file_size: int
    ext: str

    @property
    def entry_path(self) -> str:
        ext = self.ext.lower().lstrip(".")
        if self.variant == "glb":
            return f"objects/glb/{self.asset_id}.glb"
        if self.variant == "thumbnail":
            return f"thumbnails/{self.asset_id}.{ext or 'png'}"
        prefix = self.sha256[:2] if len(self.sha256) >= 2 else "00"
        return f"objects/orig/{prefix}/{self.asset_id}.{ext or 'bin'}"


@dataclass
class PackBuildResult:
    tier: StoragePackTier
    packs_created: int = 0
    total_files_packed: int = 0
    deduplicated_entries: int = 0
    oversized_packs: int = 0
    total_bytes: int = 0
    pack_keys: list[str] = field(default_factory=list)


@dataclass
class VerifyResult:
    packs_checked: int = 0
    packs_ok: int = 0
    entries_sampled: int = 0
    entries_ok: int = 0
    errors: list[str] = field(default_factory=list)


def _group_into_bins(
    candidates: list[PackCandidate],
    target_bytes: int,
    hard_max_bytes: int,
) -> tuple[list[tuple[list[PackCandidate], bool]], list[PackCandidate]]:
    """Sort candidates for locality and group into ~target_bytes bins.

    Returns (bins_with_oversized_flag, deduplicated_references).
    Note: Deduplicated references reuse an already-scheduled canonical candidate's sha256.
    """
    sorted_items = sorted(
        candidates,
        key=lambda c: (
            c.tier,
            c.source_pack_name,
            Path(c.relative_path).parent.as_posix(),
            c.asset_type,
            c.name,
            c.sha256,
        ),
    )

    bins: list[tuple[list[PackCandidate], bool]] = []
    current_bin: list[PackCandidate] = []
    current_size = 0
    seen_sha: set[str] = set()
    dedup_refs: list[PackCandidate] = []

    for item in sorted_items:
        if item.sha256 in seen_sha:
            dedup_refs.append(item)
            continue
        seen_sha.add(item.sha256)

        if item.file_size > target_bytes:
            # Flush oversized single file into its own dedicated Storage Pack
            bins.append(([item], True))
            continue

        if current_bin and (current_size + item.file_size > hard_max_bytes):
            bins.append((current_bin, False))
            current_bin = []
            current_size = 0

        current_bin.append(item)
        current_size += item.file_size

        if current_size >= target_bytes:
            bins.append((current_bin, False))
            current_bin = []
            current_size = 0

    if current_bin:
        bins.append((current_bin, False))

    return bins, dedup_refs


def _write_zip_pack(
    out_dir: Path,
    tier: StoragePackTier,
    seq: int,
    items: list[PackCandidate],
    target_bytes: int,
    is_oversized: bool,
) -> tuple[StoragePackRecord, list[AssetPackEntry]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = out_dir / f".sp_{tier}_{seq:06d}.{os.getpid()}.tmp"
    created_at = _now_iso()
    source_packs = sorted({it.source_pack_name for it in items})
    source_pack_hint = source_packs[0] if source_packs else None

    entries_meta: list[dict[str, object]] = []
    zip_info_map: dict[str, tuple[int, int, int, int | None]] = {}

    try:
        with zipfile.ZipFile(tmp_path, "w", allowZip64=True) as zf:
            for it in items:
                safe_entry = str(validate_entry_path(it.entry_path))
                comp = _compression_for_path(it.source_path)
                if comp == zipfile.ZIP_DEFLATED:
                    zf.write(it.source_path, arcname=safe_entry, compress_type=comp, compresslevel=6)
                else:
                    zf.write(it.source_path, arcname=safe_entry, compress_type=comp)
                zi = zf.getinfo(safe_entry)
                zip_info_map[safe_entry] = (
                    int(zi.file_size),
                    int(zi.compress_size),
                    int(zi.CRC),
                    int(zi.header_offset),
                )
                entries_meta.append(
                    {
                        "asset_id": it.asset_id,
                        "variant": it.variant,
                        "entry_path": safe_entry,
                        "sha256": it.sha256,
                        "uncompressed_size": int(zi.file_size),
                        "relative_path": it.relative_path,
                    }
                )

            manifest = {
                "schema_version": 1,
                "tier": tier,
                "seq": seq,
                "created_at": created_at,
                "source_packs": source_packs,
                "file_count": len(items),
                "is_oversized": is_oversized,
                "entries": entries_meta,
            }
            zf.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2),
                compress_type=zipfile.ZIP_DEFLATED,
            )

        pack_sha256 = compute_sha256(tmp_path)
        actual_bytes = tmp_path.stat().st_size
        pack_key = f"sp_{tier}_{seq:06d}_{pack_sha256[:8]}"
        final_path = out_dir / f"{pack_key}.zip"
        os.replace(tmp_path, final_path)

        drive_rel = f"thumbnails/{pack_key}.zip" if tier == "thumbnails" else f"packs/{tier}/{pack_key}.zip"
        pack_record = StoragePackRecord(
            pack_key=pack_key,
            tier=tier,
            format="zip",
            target_bytes=target_bytes,
            actual_bytes=actual_bytes,
            file_count=len(items),
            is_oversized=is_oversized,
            sha256=pack_sha256,
            drive_path=drive_rel,
            source_pack_hint=source_pack_hint,
            status="sealed",
            created_at=created_at,
        )

        db_entries: list[AssetPackEntry] = []
        for it in items:
            safe_entry = str(validate_entry_path(it.entry_path))
            uncomp, comp_sz, crc32, header_offset = zip_info_map[safe_entry]
            db_entries.append(
                AssetPackEntry(
                    asset_id=it.asset_id,
                    variant=it.variant,
                    storage_pack_id=0,  # populated after DB insert
                    entry_path=safe_entry,
                    uncompressed_size=uncomp,
                    compressed_size=comp_sz,
                    entry_crc32=crc32,
                    byte_offset=header_offset,
                    sha256=it.sha256,
                )
            )
        return pack_record, db_entries
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def pack_candidates(
    tier: StoragePackTier,
    candidates: list[PackCandidate],
    repo: VaultRepository,
    config: VaultConfig,
    dry_run: bool = False,
) -> PackBuildResult:
    """Group candidates into ~target_bytes immutable Storage Packs and register them in SQLite."""
    result = PackBuildResult(tier=tier)
    if not candidates:
        return result

    # Skip candidates whose sha256 is already packed in a sealed/uploaded pack of this tier
    unpacked: list[PackCandidate] = []
    reused_entries: list[AssetPackEntry] = []
    existing_by_sha = repo.list_packed_entries_by_sha256(tier) if not dry_run else {}
    for cand in candidates:
        if not dry_run:
            ex_entry = existing_by_sha.get(cand.sha256)
            if ex_entry is not None:
                reused_entries.append(
                    AssetPackEntry(
                        asset_id=cand.asset_id,
                        variant=cand.variant,
                        storage_pack_id=ex_entry.storage_pack_id,
                        entry_path=ex_entry.entry_path,
                        uncompressed_size=ex_entry.uncompressed_size,
                        compressed_size=ex_entry.compressed_size,
                        entry_crc32=ex_entry.entry_crc32,
                        byte_offset=ex_entry.byte_offset,
                        sha256=ex_entry.sha256,
                    )
                )
                result.deduplicated_entries += 1
                continue
        unpacked.append(cand)

    if reused_entries and not dry_run:
        repo.upsert_asset_pack_entries_bulk(reused_entries)

    bins, dedup_refs = _group_into_bins(
        unpacked,
        target_bytes=config.pack_target_bytes,
        hard_max_bytes=config.pack_hard_max_bytes,
    )

    if dry_run:
        result.packs_created = len(bins)
        result.oversized_packs = sum(1 for _, ov in bins if ov)
        result.total_files_packed = sum(len(items) for items, _ in bins)
        result.deduplicated_entries += len(dedup_refs)
        result.total_bytes = sum(it.file_size for items, _ in bins for it in items)
        return result

    out_dir = config.packed_dir / tier
    seq = repo.next_storage_pack_seq(tier)
    canonical_map: dict[str, AssetPackEntry] = {}

    for items, is_oversized in bins:
        pack_rec, db_entries = _write_zip_pack(
            out_dir=out_dir,
            tier=tier,
            seq=seq,
            items=items,
            target_bytes=config.pack_target_bytes,
            is_oversized=is_oversized,
        )
        seq += 1
        saved_pack = repo.upsert_storage_pack(pack_rec)
        assert saved_pack.id is not None
        print(
            f"[pack] {tier}: sealed {saved_pack.pack_key}.zip "
            f"({saved_pack.file_count} files, {saved_pack.actual_bytes / (1024 * 1024):.1f} MiB)",
            file=sys.stderr,
            flush=True,
        )

        for entry in db_entries:
            entry.storage_pack_id = saved_pack.id
            canonical_map.setdefault(entry.sha256, entry)

        repo.upsert_asset_pack_entries_bulk(db_entries)

        result.packs_created += 1
        result.total_files_packed += len(items)
        result.total_bytes += saved_pack.actual_bytes
        result.pack_keys.append(saved_pack.pack_key)
        if is_oversized:
            result.oversized_packs += 1

    # Map deduplicated entries to their canonical packed entry
    dedup_db_entries: list[AssetPackEntry] = []
    for ref in dedup_refs:
        canon = canonical_map.get(ref.sha256)
        if canon is None:
            continue
        dedup_db_entries.append(
            AssetPackEntry(
                asset_id=ref.asset_id,
                variant=ref.variant,
                storage_pack_id=canon.storage_pack_id,
                entry_path=canon.entry_path,
                uncompressed_size=canon.uncompressed_size,
                compressed_size=canon.compressed_size,
                entry_crc32=canon.entry_crc32,
                byte_offset=canon.byte_offset,
                sha256=canon.sha256,
            )
        )
    if dedup_db_entries:
        repo.upsert_asset_pack_entries_bulk(dedup_db_entries)
        result.deduplicated_entries += len(dedup_db_entries)

    return result


def verify_storage_packs(
    repo: VaultRepository,
    config: VaultConfig,
    sample_size: int = 100,
    seed: int = 42,
) -> VerifyResult:
    """Verify SHA-256 checksums of sealed/uploaded local Storage Packs and sample random entries."""
    res = VerifyResult()
    packs = repo.list_storage_packs()
    all_entries: list[tuple[Path, AssetPackEntry]] = []

    for sp in packs:
        assert sp.id is not None
        local_zip = config.packed_dir / sp.tier / f"{sp.pack_key}.zip"
        if not local_zip.exists():
            res.errors.append(f"Missing Storage Pack file: {local_zip}")
            res.packs_checked += 1
            continue
        res.packs_checked += 1
        actual_sha = compute_sha256(local_zip)
        if sp.sha256 and actual_sha.lower() != sp.sha256.lower():
            res.errors.append(
                f"SHA-256 mismatch for {sp.pack_key}: expected {sp.sha256}, got {actual_sha}"
            )
            continue
        res.packs_ok += 1
        for entry in repo.list_asset_pack_entries_for_pack(sp.id):
            all_entries.append((local_zip, entry))

    if all_entries and sample_size > 0:
        rng = random.Random(seed)
        chosen = rng.sample(all_entries, min(sample_size, len(all_entries)))
        for zip_path, entry in chosen:
            res.entries_sampled += 1
            try:
                with zipfile.ZipFile(zip_path, "r") as zf:
                    h = hashlib.sha256()
                    with zf.open(str(validate_entry_path(entry.entry_path)), "r") as f:
                        while chunk := f.read(1024 * 1024):
                            h.update(chunk)
                    if h.hexdigest().lower() != entry.sha256.lower():
                        res.errors.append(
                            f"Entry SHA-256 mismatch: {zip_path.name}:{entry.entry_path}"
                        )
                    else:
                        res.entries_ok += 1
            except Exception as exc:
                res.errors.append(f"Entry read error {zip_path.name}:{entry.entry_path}: {exc}")

    return res
