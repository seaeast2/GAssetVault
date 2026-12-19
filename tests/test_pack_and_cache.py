"""Tests for size-based Storage Packs, safe extraction, PackCacheManager, SLRU eviction, and API/MCP."""

from __future__ import annotations

import os
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gasset_vault.api.app import create_app
from gasset_vault.cache.manager import PackCacheManager
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord, SearchQuery
from gasset_vault.db.repository import VaultRepository
from gasset_vault.mcp.server import create_mcp_server
from gasset_vault.pack.extractor import UnsafeArchivePathError, compute_sha256, validate_entry_path
from gasset_vault.pack.migrator import migrate_existing_vault
from gasset_vault.pack.packer import verify_storage_packs
from gasset_vault.service import import_asset_to_target


class FakePackDrive:
    """In-memory mock Google Drive that counts downloads per file_id and supports artificial latency."""

    def __init__(self, delay_sec: float = 0.0) -> None:
        self.files: dict[str, bytes] = {}
        self.download_counts: dict[str, int] = {}
        self.delay_sec = delay_sec
        self._lock = threading.Lock()

    def register(self, file_id: str, path: Path) -> None:
        self.files[file_id] = path.read_bytes()

    def upload_file(self, local_path: Path, name: str, parent_id: str | None = None) -> str:
        fid = f"fid-{name}"
        self.files[fid] = local_path.read_bytes()
        return fid

    def download_file(self, file_id: str, dest_path: Path) -> Path:
        if self.delay_sec > 0:
            time.sleep(self.delay_sec)
        with self._lock:
            self.download_counts[file_id] = self.download_counts.get(file_id, 0) + 1
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.files[file_id])
        return dest_path


def _seed_assets(
    tmp_path: Path,
    cfg: VaultConfig,
    repo: VaultRepository,
    count: int,
    payload_bytes: int,
    *,
    include_oversized: bool = False,
    duplicate_last: bool = False,
) -> list[AssetRecord]:
    src = tmp_path / "seed_src"
    src.mkdir(parents=True, exist_ok=True)
    pack = repo.get_or_create_pack("TestPack", source_engine="unity")
    assert pack.id is not None

    records: list[AssetRecord] = []
    last_data = b""
    for i in range(count):
        if duplicate_last and i == count - 1:
            data = last_data
        else:
            # Pseudo-random-ish incompressible bytes per asset so sizes stay close to payload_bytes
            data = os.urandom(payload_bytes)
            last_data = data
        p = src / f"prop_{i:02d}.glb"
        p.write_bytes(data)
        rec = AssetRecord(
            id=f"asset-{i:02d}",
            pack_id=pack.id,
            name=f"prop_{i:02d}",
            relative_path=f"Models/prop_{i:02d}.glb",
            asset_type="3d",
            ext="glb",
            sha256=compute_sha256(p),
            file_size=len(data),
            local_path=str(p),
            glb_path=str(p),
        )
        repo.upsert_asset(rec)
        records.append(rec)

    if include_oversized:
        big_data = os.urandom(cfg.pack_target_bytes + 4096)
        big_p = src / "huge_world.glb"
        big_p.write_bytes(big_data)
        big_rec = AssetRecord(
            id="asset-oversized",
            pack_id=pack.id,
            name="huge_world",
            relative_path="Models/huge_world.glb",
            asset_type="3d",
            ext="glb",
            sha256=compute_sha256(big_p),
            file_size=len(big_data),
            local_path=str(big_p),
            glb_path=str(big_p),
        )
        repo.upsert_asset(big_rec)
        records.append(big_rec)

    return records


def test_validate_entry_path_blocks_zip_slip() -> None:
    with pytest.raises(UnsafeArchivePathError):
        validate_entry_path("../evil.glb")
    with pytest.raises(UnsafeArchivePathError):
        validate_entry_path("objects/../../secret.txt")
    with pytest.raises(UnsafeArchivePathError):
        validate_entry_path("/etc/passwd")
    with pytest.raises(UnsafeArchivePathError):
        validate_entry_path("C:/Windows/System32/cmd.exe")
    assert validate_entry_path("objects/glb/abc.glb").as_posix() == "objects/glb/abc.glb"


def test_pack_bin_packing_dedup_oversized_and_verify(tmp_path: Path) -> None:
    cfg = VaultConfig(
        data_dir=tmp_path / "vault",
        pack_target_bytes=100 * 1024,  # 100 KiB for fast unit test
        pack_hard_max_bytes=120 * 1024,
        pack_tier_mode="split",
    )
    repo = VaultRepository(cfg.db_path)
    _seed_assets(
        tmp_path,
        cfg,
        repo,
        count=6,
        payload_bytes=40 * 1024,
        include_oversized=True,
        duplicate_last=True,
    )

    summary = migrate_existing_vault(repo, cfg, dry_run=False, include_thumbnails=False, rebuild=True)
    assert summary.total_packs >= 3
    runtime_res = summary.results["runtime"]
    assert runtime_res.oversized_packs == 1
    assert runtime_res.deduplicated_entries == 1

    # Verify manifest.json exists inside every generated Storage Pack
    for sp in repo.list_storage_packs(tier="runtime"):
        zip_p = cfg.packed_dir / "runtime" / f"{sp.pack_key}.zip"
        assert zip_p.exists()
        with zipfile.ZipFile(zip_p, "r") as zf:
            assert "manifest.json" in zf.namelist()

    ver = verify_storage_packs(repo, cfg, sample_size=20)
    assert ver.errors == []
    assert ver.packs_ok == ver.packs_checked
    assert ver.entries_ok == ver.entries_sampled


def test_cache_miss_hit_single_flight_and_corrupt_recovery(tmp_path: Path) -> None:
    # Build packs in origin vault
    origin_cfg = VaultConfig(
        data_dir=tmp_path / "origin",
        pack_target_bytes=50 * 1024,
        pack_hard_max_bytes=60 * 1024,
    )
    origin_repo = VaultRepository(origin_cfg.db_path)
    assets = _seed_assets(tmp_path, origin_cfg, origin_repo, count=2, payload_bytes=20 * 1024)
    migrate_existing_vault(origin_repo, origin_cfg, include_thumbnails=False, rebuild=True)

    # Register packs on FakePackDrive and point client DB at Drive IDs
    drive = FakePackDrive(delay_sec=0.05)
    packs = origin_repo.list_storage_packs(tier="runtime")
    assert len(packs) == 1
    sp = packs[0]
    assert sp.id is not None
    zip_path = origin_cfg.packed_dir / sp.tier / f"{sp.pack_key}.zip"
    drive.register("drive-sp-1", zip_path)
    origin_repo.update_storage_pack_drive_info(sp.id, "drive-sp-1", sp.drive_path)

    # Create isolated client vault with ONLY vault.db (no local assets or packed zips!)
    client_cfg = VaultConfig(
        data_dir=tmp_path / "client",
        cache_max_packs=5,
        cache_min_packs=3,
        min_free_disk_bytes=1024,
    )
    client_cfg.ensure_dirs()
    client_cfg.db_path.write_bytes(origin_cfg.db_path.read_bytes())
    client_repo = VaultRepository(client_cfg.db_path)
    cm = PackCacheManager(client_cfg, client_repo, drive_client=drive)

    # Concurrent Single-Flight requests for two different assets in the same pack
    results = []
    errors = []

    def worker(aid: str) -> None:
        try:
            r = import_asset_to_target(
                aid,
                tmp_path / "out",
                client_repo,
                client_cfg,
                engine_profile="bevy",
                cache_manager=cm,
                drive_client=drive,
            )
            results.append(r)
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=(assets[0].id,))
    t2 = threading.Thread(target=worker, args=(assets[1].id,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert not errors
    assert len(results) == 2
    assert drive.download_counts["drive-sp-1"] == 1  # Downloaded only ONCE!
    assert (tmp_path / "out" / "prop_00.glb").exists()
    assert (tmp_path / "out" / "prop_01.glb").exists()

    # Subsequent import hits cache (no extra download)
    r3 = import_asset_to_target(
        assets[0].id,
        tmp_path / "out2",
        client_repo,
        client_cfg,
        engine_profile="bevy",
        cache_manager=cm,
        drive_client=drive,
    )
    assert r3.cache_hit is True
    assert drive.download_counts["drive-sp-1"] == 1

    # Corrupt local pack zip and clear Tier 2 micro-cache -> auto re-download recovery
    cached_zip = client_cfg.pack_cache_dir / f"{sp.pack_key}.zip"
    cached_zip.write_bytes(b"corrupted-zip-data")
    for f in client_cfg.extracted_cache_dir.glob("*"):
        f.unlink()

    r4 = import_asset_to_target(
        assets[0].id,
        tmp_path / "out3",
        client_repo,
        client_cfg,
        engine_profile="bevy",
        cache_manager=cm,
        drive_client=drive,
    )
    assert Path(r4.exported_file).exists()
    assert drive.download_counts["drive-sp-1"] == 2


def test_weighted_slru_eviction_and_pin_protection(tmp_path: Path) -> None:
    origin_cfg = VaultConfig(
        data_dir=tmp_path / "origin_evict",
        pack_target_bytes=20 * 1024,
        pack_hard_max_bytes=25 * 1024,
    )
    origin_repo = VaultRepository(origin_cfg.db_path)
    assets = _seed_assets(tmp_path, origin_cfg, origin_repo, count=4, payload_bytes=20 * 1024)
    migrate_existing_vault(origin_repo, origin_cfg, include_thumbnails=False, rebuild=True)

    packs = origin_repo.list_storage_packs(tier="runtime")
    assert len(packs) == 4
    drive = FakePackDrive()
    for sp in packs:
        assert sp.id is not None
        fid = f"fid-{sp.id}"
        drive.register(fid, origin_cfg.packed_dir / sp.tier / f"{sp.pack_key}.zip")
        origin_repo.update_storage_pack_drive_info(sp.id, fid, sp.drive_path)

    client_cfg = VaultConfig(
        data_dir=tmp_path / "client_evict",
        cache_max_packs=2,
        cache_min_packs=2,
        cache_policy="weighted_slru",
        min_free_disk_bytes=1024,
    )
    client_cfg.ensure_dirs()
    client_cfg.db_path.write_bytes(origin_cfg.db_path.read_bytes())
    client_repo = VaultRepository(client_cfg.db_path)
    cm = PackCacheManager(client_cfg, client_repo, drive_client=drive)

    # Access pack 0 repeatedly -> promoted to protected AND pin it
    e0 = client_repo.get_asset_pack_entry(assets[0].id, "glb")
    assert e0 is not None
    cm.ensure_pack_cached(e0.storage_pack_id, allow_local_packed=False)
    cm.ensure_pack_cached(e0.storage_pack_id, allow_local_packed=False)
    cm.pin_pack(e0.storage_pack_id, reason="Core dungeon pack")

    # Access pack 1, 2, 3 once each (probation scans)
    for idx in (1, 2, 3):
        ei = client_repo.get_asset_pack_entry(assets[idx].id, "glb")
        assert ei is not None
        cm.ensure_pack_cached(ei.storage_pack_id, allow_local_packed=False)

    status = cm.get_status()
    assert status["cached_pack_count"] == 2
    cached_ids = {p["storage_pack_id"] for p in status["packs"]}
    assert e0.storage_pack_id in cached_ids  # Pinned + protected pack survived!


def test_api_cache_endpoints_and_mcp_tools(tmp_path: Path) -> None:
    cfg = VaultConfig(
        data_dir=tmp_path / "api_vault",
        pack_target_bytes=50 * 1024,
        pack_hard_max_bytes=60 * 1024,
    )
    repo = VaultRepository(cfg.db_path)
    assets = _seed_assets(tmp_path, cfg, repo, count=1, payload_bytes=8 * 1024)
    migrate_existing_vault(repo, cfg, include_thumbnails=False, rebuild=True)

    app = create_app(cfg)
    client = TestClient(app)

    r_search = client.post("/search", json={"query": "prop_00"})
    assert r_search.status_code == 200
    item = r_search.json()["items"][0]
    assert item["storage_pack_id"] is not None
    assert item["pack_size_bytes"] > 0

    r_imp = client.post(
        "/import",
        json={
            "asset_id": assets[0].id,
            "target_dir": str(tmp_path / "game_assets"),
            "engine_profile": "bevy",
            "project_id": "REngine:test",
        },
    )
    assert r_imp.status_code == 200
    assert r_imp.json()["storage_pack_id"] == item["storage_pack_id"]

    r_status = client.get("/cache/status")
    assert r_status.status_code == 200
    assert r_status.json()["cached_pack_count"] == 1

    sp_id = item["storage_pack_id"]
    assert client.post(f"/cache/packs/{sp_id}/pin", json={"reason": "test"}).status_code == 200
    assert client.delete(f"/cache/packs/{sp_id}/pin").status_code == 200

    # MCP registers new cache tools
    mcp = create_mcp_server(cfg)
    tool_names = {t.name for t in mcp._tool_manager.list_tools()}
    assert {"search_assets", "import_asset", "get_cache_status", "pin_pack"} <= tool_names
