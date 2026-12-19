"""Exchange a real GLB pack between independent Windows and Linux CI jobs."""
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import trimesh
from PIL import Image
from fastapi.testclient import TestClient

from gasset_vault.api.app import create_app
from gasset_vault.config import VaultConfig
from gasset_vault.index_sync import pull_index
from gasset_vault.pack.extractor import compute_sha256


def check(mode, share, root):
    cfg = VaultConfig(data_dir=root / "vault", storage_backend="local",
                      local_storage_path=share, min_free_disk_bytes=1024)
    if mode == "publish":
        sample = root / "테스트 프로젝트" / "Props" / "Oak Chair.glb"
        sample.parent.mkdir(parents=True)
        sample.write_bytes(trimesh.creation.box().export(file_type="glb"))
        for name, color in [("Wood_Albedo", "brown"), ("Wood_Normal", "blue")]:
            Image.new("RGB", (16, 16), color).save(sample.with_name(name + ".png"))
        with TestClient(create_app(cfg)) as client:
            result = client.post("/ingest/pipeline", json={
                "source_path": str(sample.parents[1]), "auto_pack": True, "auto_sync": True,
            }).raise_for_status().json()
            assert result["sync_push"]["status"] == "ok", result
        (share / "expected.txt").write_text(compute_sha256(sample))
        return
    assert mode == "consume"
    cfg.ensure_dirs()
    pull_index(cfg)
    with TestClient(create_app(cfg)) as client:
        items = client.post("/search", json={"query": "Oak"}).raise_for_status().json()["items"]
        assert len(items) == 1
        for i, profile in enumerate(["generic", "generic", "bevy", "unity", "unreal"]):
            result = client.post("/import", json={
                "asset_id": items[0]["id"], "target_dir": str(root / f"게임 {i}"),
                "engine_profile": profile,
            }).raise_for_status().json()
            if i < 2:
                assert result["cache_hit"] == bool(i)
            assert result["scale_hint"] == (100 if profile == "unreal" else 1)
            assert compute_sha256(Path(result["exported_file"])) == (share / "expected.txt").read_text()

            if i == 0 and os.environ.get("GODOT"):
                script = Path(__file__).with_name("check_glb.gd").resolve()
                (root / "project.godot").write_text("config_version=5\n")
                subprocess.run([os.environ["GODOT"], "--headless", "--path", str(root),
                                "--script", str(script), "--", result["exported_file"]],
                               check=True, timeout=30)

        textures = client.post("/search", json={"query": "Wood_Albedo"}).raise_for_status().json()
        result = client.post("/import", json={
            "asset_id": textures["items"][0]["id"], "target_dir": str(root / "textures"),
            "include_dependencies": True,
        }).raise_for_status().json()
        assert "Wood_Normal.png" in result["dependencies"], result
        assert (root / "textures/Wood_Normal.png").is_file()


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        check(sys.argv[1], Path(sys.argv[2]).resolve(), Path(work))
