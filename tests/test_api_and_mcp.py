"""Tests for FastAPI endpoints, FastMCP tools, engine profiles, and On-Demand Drive cache."""

from __future__ import annotations

from pathlib import Path

import trimesh
from fastapi.testclient import TestClient

from gasset_vault.api.app import create_app
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord
from gasset_vault.db.repository import VaultRepository
from gasset_vault.ingest.pipeline import ingest_source
from gasset_vault.mcp.server import create_mcp_server
from gasset_vault.service import import_asset_to_target


class FakeDriveClient:
    """In-memory mock for Google Drive On-Demand download."""

    def __init__(self, payloads: dict[str, bytes]) -> None:
        self.payloads = payloads
        self.downloaded_ids: list[str] = []

    def upload_file(self, local_path: Path, name: str, parent_id: str | None = None) -> str:
        return "fake-id"

    def download_file(self, file_id: str, dest_path: Path) -> Path:
        self.downloaded_ids.append(file_id)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.payloads[file_id])
        return dest_path


def _create_sample_glb(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.box(extents=(1.0, 2.0, 1.0))
    path.write_bytes(mesh.export(file_type="glb"))


def test_fastapi_search_import_and_web_ui(tmp_path: Path) -> None:
    src_dir = tmp_path / "src_assets"
    _create_sample_glb(src_dir / "Medieval_Table.glb")

    cfg = VaultConfig(data_dir=tmp_path / "vault_data")
    app = create_app(cfg)
    client = TestClient(app)

    # Health check
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    # Web UI
    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "GAssetVault" in r_ui.text

    # Ingest via API
    r_ingest = client.post("/ingest", json={"source_path": str(src_dir), "pack_name": "MedievalPack"})
    assert r_ingest.status_code == 200
    assert r_ingest.json()["added_assets"] == 1

    # Search via API
    r_search = client.post("/search", json={"query": "Medieval_Table", "asset_type": "3d"})
    assert r_search.status_code == 200
    items = r_search.json()["items"]
    assert len(items) == 1
    asset_id = items[0]["id"]

    # Import for Bevy (REngine)
    target_bevy = tmp_path / "REngine" / "assets" / "imported"
    r_imp = client.post(
        "/import",
        json={
            "asset_id": asset_id,
            "target_dir": str(target_bevy),
            "engine_profile": "bevy",
        },
    )
    assert r_imp.status_code == 200
    body = r_imp.json()
    assert body["engine_profile"] == "bevy"
    assert body["scale_hint"] == 1.0
    assert (target_bevy / "Medieval_Table.glb").exists()


def test_on_demand_drive_download_and_unreal_scale_hint(tmp_path: Path) -> None:
    cfg = VaultConfig(data_dir=tmp_path / "vault_data")
    cfg.ensure_dirs()
    repo = VaultRepository(cfg.db_path)
    pack = repo.get_or_create_pack("CloudPack", source_engine="unity")
    assert pack.id is not None

    glb_bytes = trimesh.creation.box(extents=(1.0, 1.0, 1.0)).export(file_type="glb")
    fake_drive = FakeDriveClient({"drive-glb-123": glb_bytes})

    asset = AssetRecord(
        id="cloud-asset-1",
        pack_id=pack.id,
        name="CloudCrate",
        relative_path="Props/CloudCrate.fbx",
        asset_type="3d",
        ext="fbx",
        sha256="abc123",
        file_size=len(glb_bytes),
        local_path=None,  # Not on local disk!
        glb_path=None,
        drive_glb_file_id="drive-glb-123",
        source_unit="m",
        bounds_meters=[1.0, 1.0, 1.0],
    )
    repo.upsert_asset(asset)

    # First import downloads from Drive into cache
    target_unreal = tmp_path / "UnrealProject" / "Imported"
    res = import_asset_to_target(
        asset_id="cloud-asset-1",
        target_dir=target_unreal,
        repo=repo,
        config=cfg,
        engine_profile="unreal",
        drive_client=fake_drive,
    )
    assert fake_drive.downloaded_ids == ["drive-glb-123"]
    assert res.scale_hint == 100.0
    assert Path(res.exported_file).exists()

    # Second import uses local cache without hitting Drive again
    target_bevy = tmp_path / "REngine" / "assets"
    res2 = import_asset_to_target(
        asset_id="cloud-asset-1",
        target_dir=target_bevy,
        repo=repo,
        config=cfg,
        engine_profile="bevy",
        drive_client=fake_drive,
    )
    assert fake_drive.downloaded_ids == ["drive-glb-123"]
    assert res2.scale_hint == 1.0


def test_mcp_server_registers_expected_tools(tmp_path: Path) -> None:
    src_dir = tmp_path / "mcp_src"
    _create_sample_glb(src_dir / "Dungeon_Torch.glb")

    cfg = VaultConfig(data_dir=tmp_path / "vault_data")
    repo = VaultRepository(cfg.db_path)
    ingest_source(src_dir, repo=repo, config=cfg, pack_name="DungeonPack")

    mcp = create_mcp_server(cfg)
    tool_names = {t.name for t in mcp._tool_manager.list_tools()}
    assert {"search_assets", "get_asset_details", "import_asset", "list_packs"} <= tool_names


def test_async_ingest_pipeline_progress(tmp_path: Path) -> None:
    import time

    src_dir = tmp_path / "bulk_src"
    _create_sample_glb(src_dir / "Prop_A.glb")
    _create_sample_glb(src_dir / "Prop_B.glb")

    cfg = VaultConfig(data_dir=tmp_path / "vault_data")
    app = create_app(cfg)
    client = TestClient(app)

    r_start = client.post(
        "/ingest/pipeline/start",
        json={"source_path": str(src_dir), "pack_name": "BulkPack", "auto_pack": False, "auto_sync": False},
    )
    assert r_start.status_code == 200
    started = r_start.json()
    job_id = started["job_id"]
    assert started["status"] in {"running", "completed"}

    r_latest = client.get("/ingest/jobs/latest")
    assert r_latest.status_code == 200
    assert r_latest.json()["job"]["job_id"] == job_id

    deadline = time.time() + 10.0
    job = started
    while time.time() < deadline:
        r_job = client.get(f"/ingest/jobs/{job_id}")
        assert r_job.status_code == 200
        job = r_job.json()
        if job["status"] != "running":
            break
        time.sleep(0.05)

    assert job["status"] == "completed"
    assert job["percent"] == 100
    assert job["added_assets"] == 2
    assert job["result"]["ingest"]["added_assets"] == 2
    assert job["result"]["ingest"]["total_files"] == 2
