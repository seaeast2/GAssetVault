"""Tests for LocalStorageClient, settings.json persistence, Settings/Sync API, and tray icon."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from gasset_vault.api.app import create_app
from gasset_vault.cache.manager import PackCacheManager
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord
from gasset_vault.db.repository import VaultRepository
from gasset_vault.drive.local import LocalStorageClient
from gasset_vault.pack.extractor import compute_sha256
from gasset_vault.pack.migrator import migrate_existing_vault
from gasset_vault.service import import_asset_to_target
from gasset_vault.sync_service import sync_push_vault
from gasset_vault.tray import create_tray_icon_image


def test_local_storage_end_to_end_without_google_drive(tmp_path: Path) -> None:
    hdd_path = tmp_path / "hdd_archive"

    # 1. Build origin vault with 1 asset and push to Local HDD backend
    origin_cfg = VaultConfig(
        data_dir=tmp_path / "origin",
        storage_backend="local",
        local_storage_path=hdd_path,
        pack_target_bytes=50 * 1024,
        pack_hard_max_bytes=60 * 1024,
    )
    origin_repo = VaultRepository(origin_cfg.db_path)
    pack = origin_repo.get_or_create_pack("LocalPack", source_engine="generic")
    assert pack.id is not None

    src_glb = tmp_path / "chair.glb"
    src_glb.write_bytes(os.urandom(12 * 1024))
    origin_repo.upsert_asset(
        AssetRecord(
            id="local-chair-1",
            pack_id=pack.id,
            name="LocalChair",
            relative_path="Props/LocalChair.glb",
            asset_type="3d",
            ext="glb",
            sha256=compute_sha256(src_glb),
            file_size=src_glb.stat().st_size,
            local_path=str(src_glb),
            glb_path=str(src_glb),
        )
    )
    migrate_existing_vault(origin_repo, origin_cfg, include_thumbnails=False, rebuild=True)

    push_res = sync_push_vault(origin_cfg, origin_repo)
    assert push_res["status"] == "ok"
    assert push_res["backend"] == "local"
    assert push_res["mapped_drive_ids"] == 2
    assert (hdd_path / "index" / "vault.db").exists()

    # 2. Isolated client using ONLY local HDD archive (no Google Drive!)
    client_cfg = VaultConfig(
        data_dir=tmp_path / "client",
        storage_backend="local",
        local_storage_path=hdd_path,
        min_free_disk_bytes=1024,
    )
    client_cfg.ensure_dirs()
    LocalStorageClient(hdd_path).download_file("index/vault.db", client_cfg.db_path)
    client_repo = VaultRepository(client_cfg.db_path)
    cm = PackCacheManager(client_cfg, client_repo)

    r1 = import_asset_to_target(
        "local-chair-1",
        tmp_path / "game1",
        client_repo,
        client_cfg,
        engine_profile="bevy",
        allow_local_packed=False,
        cache_manager=cm,
    )
    assert r1.cache_hit is False
    assert Path(r1.exported_file).exists()

    r2 = import_asset_to_target(
        "local-chair-1",
        tmp_path / "game2",
        client_repo,
        client_cfg,
        engine_profile="bevy",
        allow_local_packed=False,
        cache_manager=cm,
    )
    assert r2.cache_hit is True
    assert r2.download_ms == 0


def test_settings_persistence_and_api(tmp_path: Path) -> None:
    hdd_path = tmp_path / "nas_share"
    cfg = VaultConfig(data_dir=tmp_path / "vault_cfg")
    app = create_app(cfg)
    client = TestClient(app)

    # Check 3-tab Web UI serves cleanly
    ui = client.get("/")
    assert ui.status_code == 200
    assert "tab-browse" in ui.text
    assert "tab-cache" in ui.text
    assert "tab-settings" in ui.text

    # Test local storage connectivity
    r_test = client.post(
        "/settings/test-storage",
        json={"storage_backend": "local", "local_storage_path": str(hdd_path)},
    )
    assert r_test.status_code == 200
    assert r_test.json()["ok"] is True

    # Save settings and verify persistence via load_with_settings()
    r_put = client.put(
        "/settings",
        json={
            "storage_backend": "local",
            "local_storage_path": str(hdd_path),
            "cache_max_packs": 20,
            "cache_min_packs": 15,
            "cache_policy": "lru",
        },
    )
    assert r_put.status_code == 200
    assert r_put.json()["settings"]["storage_backend"] == "local"
    assert r_put.json()["settings"]["cache_max_packs"] == 20
    assert r_put.json()["restart_required"] is False
    assert cfg.settings_path.exists()

    reloaded = VaultConfig.load_with_settings(data_dir=tmp_path / "vault_cfg")
    assert reloaded.effective_storage_backend == "local"
    assert reloaded.local_storage_path == hdd_path
    assert reloaded.cache_max_packs == 20
    assert reloaded.cache_policy == "lru"

    # Secrets / token values must never appear in GET /settings
    r_get = client.get("/settings")
    assert r_get.status_code == 200
    assert "token" not in r_get.json()["settings"]
    assert "system" in r_get.json()


def test_tray_icon_generation() -> None:
    img = create_tray_icon_image(64)
    assert img.size == (64, 64)
    assert img.mode == "RGBA"


def test_ingest_pipeline_endpoint_and_add_tab(tmp_path: Path) -> None:
    hdd_path = tmp_path / "pipeline_hdd"
    src_dir = tmp_path / "new_pack_src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "crate.glb").write_bytes(os.urandom(8 * 1024))

    cfg = VaultConfig(
        data_dir=tmp_path / "pipeline_vault",
        storage_backend="local",
        local_storage_path=hdd_path,
        pack_target_bytes=50 * 1024,
        pack_hard_max_bytes=60 * 1024,
    )
    app = create_app(cfg)
    client = TestClient(app)

    ui = client.get("/")
    assert ui.status_code == 200
    assert "tab-add" in ui.text
    assert "수동으로 추가하는 방법" in ui.text

    res = client.post(
        "/ingest/pipeline",
        json={
            "source_path": str(src_dir),
            "pack_name": "PipelinePack",
            "auto_pack": True,
            "auto_sync": True,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ingest"]["added_assets"] == 1
    assert body["pack_build"]["total_packs"] >= 1
    assert body["sync_push"]["status"] == "ok"
    assert (hdd_path / "index" / "vault.db").exists()


def test_ingest_folder_recursively_unpacks_nested_archives(tmp_path: Path) -> None:
    import io
    import tarfile
    import zipfile

    root_dir = tmp_path / "nested_warehouse"
    sub_dir = root_dir / "SubVendor"
    sub_dir.mkdir(parents=True, exist_ok=True)

    # Create a nested .zip
    with zipfile.ZipFile(sub_dir / "ZipPack.zip", "w") as zf:
        zf.writestr("Models/box.glb", os.urandom(4096))

    # Create a nested .unitypackage
    pkg_path = root_dir / "UnityPack.unitypackage"
    with tarfile.open(pkg_path, "w:gz") as tf:
        def _add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

        _add("g1/pathname", b"Assets/Models/sphere.glb\n00")
        _add("g1/asset", os.urandom(4096))

    cfg = VaultConfig(data_dir=tmp_path / "nested_vault")
    app = create_app(cfg)
    client = TestClient(app)

    res = client.post(
        "/ingest/pipeline",
        json={"source_path": str(root_dir), "auto_pack": False, "auto_sync": False},
    )
    assert res.status_code == 200
    ing = res.json()["ingest"]
    assert ing["added_assets"] == 2
    assert len(ing["pack_results"]) == 2
    pack_names = {p["pack_name"] for p in ing["pack_results"]}
    assert pack_names == {"UnityPack", "ZipPack"}
