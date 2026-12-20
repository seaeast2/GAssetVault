"""Tests for animation asset classification and GLB animation metadata extraction."""

from __future__ import annotations

from pathlib import Path

from pygltflib import (
    Accessor,
    Animation,
    AnimationChannel,
    AnimationChannelTarget,
    AnimationSampler,
    Buffer,
    BufferView,
    GLTF2,
    Node,
    Scene,
)

from gasset_vault.config import VaultConfig
from gasset_vault.db.models import SearchQuery
from gasset_vault.db.repository import VaultRepository
from gasset_vault.ingest.metadata import extract_glb_animation_metadata, is_animation_asset
from gasset_vault.ingest.pipeline import ingest_source


def _make_minimal_anim_glb(path: Path, clip_name: str = "Walk", duration: float = 1.25) -> None:
    import struct

    # 2 keyframes: t=[0.0, duration], translation=[(0,0,0), (1,0,0)]
    t_bytes = struct.pack("<2f", 0.0, duration)
    v_bytes = struct.pack("<6f", 0.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    blob = t_bytes + v_bytes

    gltf = GLTF2(
        scene=0,
        scenes=[Scene(nodes=[0])],
        nodes=[Node(name="Root", translation=[0.0, 0.0, 0.0])],
        buffers=[Buffer(byteLength=len(blob))],
        bufferViews=[
            BufferView(buffer=0, byteOffset=0, byteLength=len(t_bytes)),
            BufferView(buffer=0, byteOffset=len(t_bytes), byteLength=len(v_bytes)),
        ],
        accessors=[
            Accessor(
                bufferView=0,
                componentType=5126,
                count=2,
                type="SCALAR",
                min=[0.0],
                max=[duration],
            ),
            Accessor(
                bufferView=1,
                componentType=5126,
                count=2,
                type="VEC3",
            ),
        ],
        animations=[
            Animation(
                name=clip_name,
                samplers=[AnimationSampler(input=0, output=1, interpolation="LINEAR")],
                channels=[
                    AnimationChannel(
                        sampler=0,
                        target=AnimationChannelTarget(node=0, path="translation"),
                    )
                ],
            )
        ],
    )
    gltf.set_binary_blob(blob)
    path.parent.mkdir(parents=True, exist_ok=True)
    gltf.save_binary(str(path))


def test_animation_glb_metadata_and_classification(tmp_path: Path) -> None:
    src_dir = tmp_path / "AnimPack"
    anim_file = src_dir / "Animations" / "Hero@Walk.glb"
    _make_minimal_anim_glb(anim_file, clip_name="Walk", duration=1.25)

    meta = extract_glb_animation_metadata(anim_file)
    assert meta["has_mesh"] is False
    assert meta["animation_count"] == 1
    assert meta["animation_names"] == ["Walk"]
    assert meta["duration_sec"] == 1.25
    assert is_animation_asset("Hero@Walk", "Animations/Hero@Walk.glb", meta) is True

    cfg = VaultConfig(data_dir=tmp_path / "vault_data")
    repo = VaultRepository(cfg.db_path)
    res = ingest_source(src_dir, repo=repo, config=cfg, pack_name="AnimPack")
    assert res.added_assets == 1

    anims = repo.search_assets(SearchQuery(query="Walk", asset_type="animation"))
    assert len(anims) == 1
    assert anims[0].metadata["animation_count"] == 1
    assert anims[0].metadata["duration_sec"] == 1.25

    models = repo.search_assets(SearchQuery(query="Walk", asset_type="3d"))
    assert len(models) == 0
