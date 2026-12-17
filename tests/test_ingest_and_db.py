"""Tests for archive unpacking, metadata extraction, PBR bundling, and SQLite FTS5 search."""

from __future__ import annotations

import io
import tarfile
import wave
import zipfile
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image

from gasset_vault.config import VaultConfig
from gasset_vault.db.models import SearchQuery
from gasset_vault.db.repository import VaultRepository
from gasset_vault.ingest.pipeline import ingest_source


def _make_png_bytes(width: int = 64, height: int = 64) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (width, height), (120, 80, 40, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _make_wav_bytes(duration_sec: float = 0.5, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = int(duration_sec * sample_rate)
        wf.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def _make_glb_bytes(extents: tuple[float, float, float] = (2.0, 0.1, 2.0)) -> bytes:
    box = trimesh.creation.box(extents=extents)
    return box.export(file_type="glb")


def test_ingest_zip_with_pbr_audio_and_glb(tmp_path: Path) -> None:
    zip_path = tmp_path / "KitchenPack.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("Models/Stone_Floor_Tile.glb", _make_glb_bytes((2.0, 0.1, 2.0)))
        zf.writestr("Models/Huge_Fridge_CM.glb", _make_glb_bytes((80.0, 185.0, 75.0)))
        zf.writestr("Textures/Wood_Albedo.png", _make_png_bytes(128, 128))
        zf.writestr("Textures/Wood_Normal.png", _make_png_bytes(128, 128))
        zf.writestr("Audio/Footstep.wav", _make_wav_bytes(0.5, 16000))
        zf.writestr("Scripts/IgnoreMe.cs", b"// ignored non-standard file")

    cfg = VaultConfig(data_dir=tmp_path / "vault_data")
    repo = VaultRepository(cfg.db_path)

    res = ingest_source(zip_path, repo=repo, config=cfg)
    assert res.pack_name == "KitchenPack"
    assert res.total_files == 5
    assert res.added_assets == 5
    assert res.texture_bundles_created == 1
    assert res.errors == []

    # Check PBR bundle
    bundles = repo.list_texture_bundles()
    assert len(bundles) == 1
    assert bundles[0].material_name == "Wood"
    assert set(bundles[0].maps.keys()) == {"albedo", "normal"}

    # Check 3D floor tile inference & cm->m heuristic
    tiles = repo.search_assets(SearchQuery(query="Stone_Floor_Tile", asset_type="3d"))
    assert len(tiles) == 1
    assert tiles[0].placement_type == "floor_tile"
    assert tiles[0].bounds_meters == [2.0, 0.1, 2.0]

    fridges = repo.search_assets(SearchQuery(query="Huge_Fridge_CM", asset_type="3d"))
    assert len(fridges) == 1
    assert fridges[0].source_unit == "cm"
    assert fridges[0].bounds_meters == [0.8, 1.85, 0.75]

    # Check image thumbnail & audio metadata
    textures = repo.search_assets(SearchQuery(query="Wood_Albedo", asset_type="texture"))
    assert len(textures) == 1
    assert textures[0].metadata["width"] == 128
    assert textures[0].thumbnail_path is not None
    assert Path(textures[0].thumbnail_path).exists()

    audio = repo.search_assets(SearchQuery(query="Footstep", asset_type="audio"))
    assert len(audio) == 1
    assert audio[0].metadata["sample_rate"] == 16000
    assert audio[0].metadata["duration_sec"] == 0.5


def test_ingest_unitypackage_guid_restoration_and_dedup(tmp_path: Path) -> None:
    pkg_path = tmp_path / "Props.unitypackage"
    glb_bytes = _make_glb_bytes((1.0, 1.8, 0.9))

    with tarfile.open(pkg_path, "w:gz") as tf:
        def add_bytes(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

        add_bytes("guid001/pathname", b"Assets/Props/Fridge_01.glb\n00")
        add_bytes("guid001/asset", glb_bytes)
        add_bytes("guid002/pathname", b"Assets/Scripts/Controller.cs\n00")
        add_bytes("guid002/asset", b"class Controller {}")

    cfg = VaultConfig(data_dir=tmp_path / "vault_data")
    repo = VaultRepository(cfg.db_path)

    res1 = ingest_source(pkg_path, repo=repo, config=cfg)
    assert res1.total_files == 1
    assert res1.added_assets == 1

    # Re-ingest same package -> deduplicated
    res2 = ingest_source(pkg_path, repo=repo, config=cfg)
    assert res2.added_assets == 0
    assert res2.deduplicated_assets == 1

    packs = repo.list_packs()
    assert packs[0].source_engine == "unity"
