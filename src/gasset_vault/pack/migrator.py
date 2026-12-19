"""Migrate existing local vault assets into ~100 MiB Storage Packs."""

from __future__ import annotations

import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord
from gasset_vault.db.repository import VaultRepository
from gasset_vault.pack.extractor import compute_sha256
from gasset_vault.pack.packer import PackBuildResult, PackCandidate, pack_candidates


@dataclass
class MigrationSummary:
    tier_mode: str
    dry_run: bool
    results: dict[str, PackBuildResult] = field(default_factory=dict)

    @property
    def total_packs(self) -> int:
        return sum(r.packs_created for r in self.results.values())

    @property
    def total_bytes(self) -> int:
        return sum(r.total_bytes for r in self.results.values())

    @property
    def total_files_packed(self) -> int:
        return sum(r.total_files_packed for r in self.results.values())

    @property
    def total_deduplicated(self) -> int:
        return sum(r.deduplicated_entries for r in self.results.values())


def _process_asset_candidates(
    asset: AssetRecord,
    tier_mode: str,
    include_thumbnails: bool,
    only_unpacked: bool,
    existing_keys: set[tuple[str, str]],
) -> list[PackCandidate]:
    out: list[PackCandidate] = []

    # 1. Normalized GLB (runtime tier in split mode, or mixed)
    if asset.glb_path and not (only_unpacked and (asset.id, "glb") in existing_keys):
        glb_p = Path(asset.glb_path)
        if glb_p.exists():
            target_tier = "runtime" if tier_mode == "split" else "mixed"
            glb_sha = (
                asset.sha256
                if (asset.local_path and Path(asset.local_path) == glb_p)
                else compute_sha256(glb_p)
            )
            out.append(
                PackCandidate(
                    asset_id=asset.id,
                    variant="glb",
                    tier=target_tier,  # type: ignore[arg-type]
                    source_path=glb_p,
                    source_pack_name=asset.pack_name,
                    relative_path=asset.relative_path,
                    asset_type=asset.asset_type,
                    name=asset.name,
                    sha256=glb_sha,
                    file_size=glb_p.stat().st_size,
                    ext="glb",
                )
            )

    # 2. Original file (source tier in split mode, or mixed)
    if asset.local_path and not (only_unpacked and (asset.id, "orig") in existing_keys):
        orig_p = Path(asset.local_path)
        if orig_p.exists():
            if tier_mode == "split":
                target_tier = "runtime" if asset.asset_type == "audio" else "source"
            else:
                target_tier = "mixed"
            out.append(
                PackCandidate(
                    asset_id=asset.id,
                    variant="orig",
                    tier=target_tier,  # type: ignore[arg-type]
                    source_path=orig_p,
                    source_pack_name=asset.pack_name,
                    relative_path=asset.relative_path,
                    asset_type=asset.asset_type,
                    name=asset.name,
                    sha256=asset.sha256,
                    file_size=orig_p.stat().st_size,
                    ext=asset.ext,
                )
            )

    # 3. Thumbnail archive (always kept in thumbnails tier for fast new-PC bootstrap)
    if (
        include_thumbnails
        and asset.thumbnail_path
        and not (only_unpacked and (asset.id, "thumbnail") in existing_keys)
    ):
        thumb_p = Path(asset.thumbnail_path)
        if thumb_p.exists():
            out.append(
                PackCandidate(
                    asset_id=asset.id,
                    variant="thumbnail",
                    tier="thumbnails",
                    source_path=thumb_p,
                    source_pack_name=asset.pack_name,
                    relative_path=asset.relative_path,
                    asset_type=asset.asset_type,
                    name=asset.name,
                    sha256=compute_sha256(thumb_p),
                    file_size=thumb_p.stat().st_size,
                    ext=thumb_p.suffix.lower().lstrip(".") or "png",
                )
            )

    return out


def _collect_candidates(
    repo: VaultRepository,
    config: VaultConfig,
    include_thumbnails: bool = True,
    only_unpacked: bool = False,
) -> dict[str, list[PackCandidate]]:
    grouped: dict[str, list[PackCandidate]] = {
        "runtime": [],
        "source": [],
        "thumbnails": [],
        "mixed": [],
    }
    tier_mode = config.pack_tier_mode
    existing_keys = repo.list_packed_entry_keys() if only_unpacked else set()
    assets = repo.list_all_assets()
    total = len(assets)
    print(f"[pack] Scanning & hashing {total} assets (8 threads)...", file=sys.stderr, flush=True)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = pool.map(
            lambda a: _process_asset_candidates(a, tier_mode, include_thumbnails, only_unpacked, existing_keys),
            assets,
            chunksize=64,
        )
        for idx, cands in enumerate(futures, start=1):
            for c in cands:
                grouped[c.tier].append(c)
            if idx % 2500 == 0 or idx == total:
                print(f"[pack] Scanned {idx}/{total} assets", file=sys.stderr, flush=True)

    return {k: v for k, v in grouped.items() if v}


def migrate_existing_vault(
    repo: VaultRepository,
    config: VaultConfig,
    dry_run: bool = False,
    include_thumbnails: bool = True,
    rebuild: bool = False,
) -> MigrationSummary:
    """Pack existing vault/, cache/glb/, and thumbnails/ into ~100 MiB Storage Packs."""
    config.ensure_dirs()
    if rebuild and not dry_run:
        if config.packed_dir.exists():
            shutil.rmtree(config.packed_dir)
        config.packed_dir.mkdir(parents=True, exist_ok=True)
        repo.clear_storage_packs()

    grouped = _collect_candidates(
        repo,
        config,
        include_thumbnails=include_thumbnails,
        only_unpacked=not rebuild,
    )
    summary = MigrationSummary(tier_mode=config.pack_tier_mode, dry_run=dry_run)
    for tier, cands in grouped.items():
        summary.results[tier] = pack_candidates(
            tier=tier,  # type: ignore[arg-type]
            candidates=cands,
            repo=repo,
            config=config,
            dry_run=dry_run,
        )
    return summary


def build_unpacked_assets(
    repo: VaultRepository,
    config: VaultConfig,
    include_thumbnails: bool = True,
) -> MigrationSummary:
    """Pack only newly ingested assets that do not yet have asset_pack_entries."""
    return migrate_existing_vault(
        repo=repo,
        config=config,
        dry_run=False,
        include_thumbnails=include_thumbnails,
        rebuild=False,
    )
