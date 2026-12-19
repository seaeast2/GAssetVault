"""PackCacheManager: Single-Flight pack download, atomic commit, SLRU eviction, and Tier 2 micro-cache."""

from __future__ import annotations

import os
import shutil
import threading
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gasset_vault.cache.policy import (
    compute_decayed_frequency,
    select_eviction_victims,
    should_promote_to_protected,
)
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetPackEntry, PackCacheState, StoragePackRecord
from gasset_vault.db.repository import VaultRepository
from gasset_vault.drive.storage import DriveClientProtocol, DriveStorage
from gasset_vault.pack.extractor import compute_sha256, extract_entry_to_path


class InsufficientCacheSpaceError(RuntimeError):
    """Raised when local disk lacks space and no non-pinned packs can be evicted."""


@dataclass
class CacheResolveResult:
    local_pack_path: Path
    cache_hit: bool
    download_ms: int
    storage_pack_id: int


@dataclass
class ExtractedFileResult:
    local_file_path: Path
    storage_pack_id: int
    cache_hit: bool
    download_ms: int
    extract_ms: int


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_dt().isoformat()


class PackCacheManager:
    """Manages Tier 1 (~100 MiB Storage Pack archives) and Tier 2 extracted asset micro-cache."""

    def __init__(
        self,
        config: VaultConfig,
        repo: VaultRepository,
        drive_client: DriveClientProtocol | None = None,
    ) -> None:
        self.config = config
        self.repo = repo
        self._drive_client = drive_client
        self._global_lock = threading.Lock()
        self._pack_locks: dict[int, threading.Lock] = {}
        self._in_flight: dict[int, int] = {}
        self.config.ensure_dirs()
        self._cleanup_stale_part_files()

    def update_config(self, config: VaultConfig) -> None:
        with self._global_lock:
            self.config = config
            self.config.ensure_dirs()

    def _get_drive_client(self) -> DriveClientProtocol:
        if self._drive_client is not None:
            return self._drive_client
        backend = self.config.effective_storage_backend
        if backend == "local":
            from gasset_vault.drive.local import LocalStorageClient

            if not self.config.local_storage_path:
                raise RuntimeError(
                    "Local storage path is not configured. Set local_storage_path in Settings."
                )
            return LocalStorageClient(self.config.local_storage_path)
        if backend == "rclone":
            from gasset_vault.drive.rclone import RcloneDriveClient

            return RcloneDriveClient(self.config)
        return DriveStorage(self.config)

    def _pack_lock(self, storage_pack_id: int) -> threading.Lock:
        with self._global_lock:
            lock = self._pack_locks.get(storage_pack_id)
            if lock is None:
                lock = threading.Lock()
                self._pack_locks[storage_pack_id] = lock
            return lock

    def _inc_in_flight(self, storage_pack_id: int) -> None:
        with self._global_lock:
            self._in_flight[storage_pack_id] = self._in_flight.get(storage_pack_id, 0) + 1

    def _dec_in_flight(self, storage_pack_id: int) -> None:
        with self._global_lock:
            cnt = self._in_flight.get(storage_pack_id, 0) - 1
            if cnt <= 0:
                self._in_flight.pop(storage_pack_id, None)
            else:
                self._in_flight[storage_pack_id] = cnt

    def _in_flight_ids(self) -> set[int]:
        with self._global_lock:
            return set(self._in_flight.keys())

    def _cleanup_stale_part_files(self) -> None:
        dl_dir = self.config.pack_cache_dir / ".downloading"
        if not dl_dir.exists():
            return
        for part in dl_dir.glob("*.part"):
            try:
                part.unlink()
            except OSError:
                pass

    def _pack_cache_path(self, pack: StoragePackRecord) -> Path:
        return self.config.pack_cache_dir / f"{pack.pack_key}.zip"

    def _record_pack_hit(self, storage_pack_id: int, cached_path: Path, is_new_download: bool = False) -> None:
        now = _now_dt()
        now_iso = now.isoformat()
        state = self.repo.get_pack_cache_state(storage_pack_id)
        distinct_hits = self.repo.count_distinct_assets_hit_for_pack(storage_pack_id)
        if state is None:
            size = cached_path.stat().st_size if cached_path.exists() else 0
            state = PackCacheState(
                storage_pack_id=storage_pack_id,
                local_path=str(cached_path),
                cached_bytes=size,
                segment="probation",
                state="cached",
                access_count=1,
                decayed_score=1.0,
                distinct_assets_hit=max(distinct_hits, 1),
                first_cached_at=now_iso,
                last_accessed_at=now_iso,
                last_verified_at=now_iso if is_new_download else None,
            )
        else:
            state.local_path = str(cached_path)
            state.cached_bytes = cached_path.stat().st_size if cached_path.exists() else state.cached_bytes
            state.state = "cached"
            state.decayed_score = compute_decayed_frequency(
                state.decayed_score,
                state.last_accessed_at,
                now,
                half_life_days=self.config.cache_half_life_days,
            )
            state.access_count += 1
            state.distinct_assets_hit = max(state.distinct_assets_hit, distinct_hits)
            state.last_accessed_at = now_iso
            if is_new_download:
                state.last_verified_at = now_iso
            if should_promote_to_protected(state.access_count, state.distinct_assets_hit):
                state.segment = "protected"
        self.repo.upsert_pack_cache_state(state)

    def _check_disk_space_and_evict(self, needed_bytes: int) -> None:
        # First evict according to pack count/byte budget
        self.evict_if_needed(extra_bytes_needed=needed_bytes)

        usage = shutil.disk_usage(self.config.pack_cache_dir)
        if usage.free >= needed_bytes + self.config.min_free_disk_bytes:
            return

        # Try evicting additional non-pinned packs to free disk space
        states = self.repo.list_pack_cache_states(state="cached")
        locked = self._in_flight_ids()
        candidates = sorted(
            [s for s in states if not s.is_pinned and s.storage_pack_id not in locked],
            key=lambda s: (0 if s.segment == "probation" else 1, s.decayed_score),
        )
        for cand in candidates:
            self._remove_cached_pack(cand)
            usage = shutil.disk_usage(self.config.pack_cache_dir)
            if usage.free >= needed_bytes + self.config.min_free_disk_bytes:
                return

        raise InsufficientCacheSpaceError(
            f"Not enough free disk space on {self.config.pack_cache_dir}: "
            f"free={usage.free}, needed={needed_bytes + self.config.min_free_disk_bytes}"
        )

    def _remove_cached_pack(self, state: PackCacheState) -> int:
        freed = 0
        p = Path(state.local_path)
        if p.exists():
            try:
                freed = p.stat().st_size
                p.unlink()
            except OSError:
                return 0
        self.repo.delete_pack_cache_state(state.storage_pack_id)
        return freed

    def evict_if_needed(self, extra_bytes_needed: int = 0) -> dict[str, Any]:
        """Run eviction policy to stay within cache_max_packs and cache_max_bytes."""
        with self._global_lock:
            states = self.repo.list_pack_cache_states(state="cached")
            victims = select_eviction_victims(
                states,
                policy=self.config.cache_policy,
                max_packs=self.config.cache_max_packs,
                min_packs=self.config.cache_min_packs,
                max_bytes=self.config.cache_max_bytes,
                probation_ratio=self.config.cache_probation_ratio,
                in_flight_ids=set(self._in_flight.keys()),
                extra_bytes_needed=extra_bytes_needed,
                half_life_days=self.config.cache_half_life_days,
                weight_frequency=self.config.cache_weight_frequency,
                weight_distinct=self.config.cache_weight_distinct,
            )
            evicted_ids: list[int] = []
            freed_bytes = 0
            for v in victims:
                freed = self._remove_cached_pack(v)
                evicted_ids.append(v.storage_pack_id)
                freed_bytes += freed
            return {"evicted_pack_ids": evicted_ids, "freed_bytes": freed_bytes}

    def ensure_pack_cached(
        self,
        storage_pack_id: int,
        *,
        allow_download: bool = True,
        allow_local_packed: bool = True,
        force_redownload: bool = False,
    ) -> CacheResolveResult:
        """Ensure the given Storage Pack zip is cached locally (Single-Flight download on miss)."""
        pack = self.repo.get_storage_pack(storage_pack_id)
        if pack is None:
            raise LookupError(f"StoragePack not found: {storage_pack_id}")

        cache_path = self._pack_cache_path(pack)
        lock = self._pack_lock(storage_pack_id)
        self._inc_in_flight(storage_pack_id)
        try:
            with lock:
                if not force_redownload and cache_path.exists():
                    self._record_pack_hit(storage_pack_id, cache_path)
                    return CacheResolveResult(
                        local_pack_path=cache_path,
                        cache_hit=True,
                        download_ms=0,
                        storage_pack_id=storage_pack_id,
                    )

                if force_redownload and cache_path.exists():
                    try:
                        cache_path.unlink()
                    except OSError:
                        pass
                    self.repo.delete_pack_cache_state(storage_pack_id)

                # Check local packed_dir if present (e.g. primary indexing machine)
                if allow_local_packed:
                    packed_src = self.config.packed_dir / pack.tier / f"{pack.pack_key}.zip"
                    if packed_src.exists():
                        self._record_pack_hit(storage_pack_id, packed_src)
                        return CacheResolveResult(
                            local_pack_path=packed_src,
                            cache_hit=True,
                            download_ms=0,
                            storage_pack_id=storage_pack_id,
                        )

                if not allow_download:
                    raise FileNotFoundError(
                        f"StoragePack '{pack.pack_key}' is not cached locally and download is disabled."
                    )

                backend = self.config.effective_storage_backend
                if not pack.drive_file_id and not (backend in ("rclone", "local") and pack.drive_path):
                    raise FileNotFoundError(
                        f"StoragePack '{pack.pack_key}' has no remote location (drive_file_id/drive_path)."
                    )

                self._check_disk_space_and_evict(max(pack.actual_bytes, 0))
                part_path = self.config.pack_cache_dir / ".downloading" / f"{pack.pack_key}.{os.getpid()}.part"
                part_path.parent.mkdir(parents=True, exist_ok=True)

                t0 = time.perf_counter()
                client = self._get_drive_client()
                remote_ref = (
                    (pack.drive_path or pack.drive_file_id or "")
                    if backend == "local"
                    else (pack.drive_file_id or pack.drive_path or "")
                )
                try:
                    client.download_file(remote_ref, part_path)
                    if pack.sha256:
                        actual_sha = compute_sha256(part_path)
                        if actual_sha.lower() != pack.sha256.lower():
                            raise ValueError(
                                f"Downloaded StoragePack SHA-256 mismatch for {pack.pack_key}: "
                                f"expected {pack.sha256}, got {actual_sha}"
                            )
                    os.replace(part_path, cache_path)
                finally:
                    if part_path.exists():
                        try:
                            part_path.unlink()
                        except OSError:
                            pass

                download_ms = int((time.perf_counter() - t0) * 1000)
                self._record_pack_hit(storage_pack_id, cache_path, is_new_download=True)
                self.evict_if_needed()
                return CacheResolveResult(
                    local_pack_path=cache_path,
                    cache_hit=False,
                    download_ms=download_ms,
                    storage_pack_id=storage_pack_id,
                )
        finally:
            self._dec_in_flight(storage_pack_id)

    def _evict_extracted_micro_cache(self, extra_bytes: int = 0) -> None:
        max_bytes = self.config.extracted_cache_max_bytes
        if max_bytes <= 0:
            return
        files = [p for p in self.config.extracted_cache_dir.rglob("*") if p.is_file()]
        total = sum(p.stat().st_size for p in files)
        if total + extra_bytes <= max_bytes:
            return
        files.sort(key=lambda p: p.stat().st_atime)
        target = int(max_bytes * 0.85)
        for p in files:
            if total + extra_bytes <= target:
                break
            try:
                sz = p.stat().st_size
                p.unlink()
                total -= sz
            except OSError:
                pass

    def extract_asset_entry(
        self,
        entry: AssetPackEntry,
        ext: str,
        *,
        allow_download: bool = True,
        allow_local_packed: bool = True,
    ) -> ExtractedFileResult:
        """Return a locally extracted file for entry, using Tier 2 micro-cache and Tier 1 pack cache."""
        ext_clean = ext.lower().lstrip(".") or "bin"
        micro_path = self.config.extracted_cache_dir / f"{entry.asset_id}_{entry.variant}.{ext_clean}"
        if micro_path.exists():
            try:
                os.utime(micro_path, None)
            except OSError:
                pass
            pack = self.repo.get_storage_pack(entry.storage_pack_id)
            if pack is not None:
                c_path = self._pack_cache_path(pack)
                if c_path.exists():
                    self._record_pack_hit(entry.storage_pack_id, c_path)
            return ExtractedFileResult(
                local_file_path=micro_path,
                storage_pack_id=entry.storage_pack_id,
                cache_hit=True,
                download_ms=0,
                extract_ms=0,
            )

        # Resolve pack (retry once if corrupt zip detected)
        for attempt in range(2):
            resolve = self.ensure_pack_cached(
                entry.storage_pack_id,
                allow_download=allow_download,
                allow_local_packed=allow_local_packed,
                force_redownload=(attempt == 1),
            )
            t_ext = time.perf_counter()
            try:
                self._evict_extracted_micro_cache(extra_bytes=entry.uncompressed_size)
                extract_entry_to_path(
                    resolve.local_pack_path,
                    entry.entry_path,
                    micro_path,
                    expected_sha256=entry.sha256,
                )
                extract_ms = int((time.perf_counter() - t_ext) * 1000)
                return ExtractedFileResult(
                    local_file_path=micro_path,
                    storage_pack_id=entry.storage_pack_id,
                    cache_hit=resolve.cache_hit,
                    download_ms=resolve.download_ms,
                    extract_ms=extract_ms,
                )
            except (zipfile.BadZipFile, ValueError):
                if attempt == 1 or not allow_download:
                    raise
                # Fall through to retry with force_redownload=True
        raise RuntimeError(f"Failed to extract {entry.entry_path}")

    def pin_pack(self, storage_pack_id: int, reason: str | None = None) -> bool:
        return self.repo.set_pack_pin(storage_pack_id, True, reason=reason)

    def unpin_pack(self, storage_pack_id: int) -> bool:
        return self.repo.set_pack_pin(storage_pack_id, False, reason=None)

    def prewarm(self, top_k: int = 5, pack_ids: list[int] | None = None) -> list[dict[str, Any]]:
        targets = pack_ids if pack_ids is not None else self.repo.get_top_pack_ids_by_score(top_k)
        results: list[dict[str, Any]] = []
        for pid in targets:
            try:
                res = self.ensure_pack_cached(pid, allow_download=True)
                results.append(
                    {
                        "storage_pack_id": pid,
                        "status": "cached",
                        "cache_hit": res.cache_hit,
                        "download_ms": res.download_ms,
                    }
                )
            except Exception as exc:
                results.append({"storage_pack_id": pid, "status": "error", "error": str(exc)})
        return results

    def get_status(self) -> dict[str, Any]:
        states = self.repo.list_pack_cache_states()
        hits, misses = self.repo.get_cache_hit_stats()
        total_req = hits + misses
        hit_rate = round(hits / total_req, 4) if total_req > 0 else 0.0
        cached_bytes = sum(s.cached_bytes for s in states if s.state == "cached")
        packs_info: list[dict[str, Any]] = []
        for s in states:
            sp = self.repo.get_storage_pack(s.storage_pack_id)
            packs_info.append(
                {
                    "storage_pack_id": s.storage_pack_id,
                    "pack_key": sp.pack_key if sp else None,
                    "tier": sp.tier if sp else None,
                    "source_pack_hint": sp.source_pack_hint if sp else None,
                    "cached_bytes": s.cached_bytes,
                    "segment": s.segment,
                    "state": s.state,
                    "access_count": s.access_count,
                    "decayed_score": round(s.decayed_score, 4),
                    "distinct_assets_hit": s.distinct_assets_hit,
                    "is_pinned": s.is_pinned,
                    "pin_reason": s.pin_reason,
                    "last_accessed_at": s.last_accessed_at,
                }
            )
        return {
            "policy": self.config.cache_policy,
            "cached_pack_count": len([s for s in states if s.state == "cached"]),
            "max_packs": self.config.cache_max_packs,
            "min_packs": self.config.cache_min_packs,
            "cached_bytes": cached_bytes,
            "max_bytes": self.config.cache_max_bytes,
            "hit_count": hits,
            "miss_count": misses,
            "hit_rate": hit_rate,
            "packs": packs_info,
        }
