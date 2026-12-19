"""Shared sync helper supporting local HDD/NAS, rclone, and Google Drive API backends."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from gasset_vault.config import VaultConfig
from gasset_vault.db.repository import VaultRepository
from gasset_vault.drive.local import LocalStorageClient
from gasset_vault.drive.rclone import RcloneDriveClient, find_rclone_executable
from gasset_vault.drive.storage import DriveStorage
from gasset_vault.pack.extractor import compute_sha256


def test_storage_connection(
    config: VaultConfig,
    *,
    backend: str | None = None,
    local_storage_path: str | None = None,
    rclone_remote: str | None = None,
    rclone_path: str | None = None,
) -> dict[str, Any]:
    """Test connectivity/writability of the requested storage backend."""
    target = backend or config.effective_storage_backend
    if target == "local":
        raw_path = local_storage_path if local_storage_path is not None else (
            str(config.local_storage_path) if config.local_storage_path else ""
        )
        if not raw_path.strip():
            return {"ok": False, "backend": "local", "message": "로컬 저장소 경로를 입력해 주세요."}
        return LocalStorageClient(raw_path).health_check()

    if target == "rclone":
        remote = (rclone_remote if rclone_remote is not None else config.rclone_remote).strip()
        if not remote:
            return {"ok": False, "backend": "rclone", "message": "rclone 리모트 경로를 입력해 주세요."}
        try:
            exe = find_rclone_executable(rclone_path or config.rclone_path)
            tmp_cfg = config.model_copy(update={"rclone_remote": remote, "rclone_path": exe})
            client = RcloneDriveClient(tmp_cfg)
            items = client.lsjson("", recursive=False)
            return {
                "ok": True,
                "backend": "rclone",
                "remote": remote,
                "rclone_path": exe,
                "item_count": len(items),
                "message": f"rclone 연결 성공 ({len(items)}개 항목 확인)",
            }
        except Exception as exc:
            return {"ok": False, "backend": "rclone", "remote": remote, "message": str(exc)}

    if target == "api":
        ds = DriveStorage(config)
        if not ds.is_configured:
            return {
                "ok": False,
                "backend": "api",
                "message": "Google OAuth credentials.json 경로가 설정되지 않았거나 파일이 없습니다.",
            }
        return {
            "ok": True,
            "backend": "api",
            "credentials_path": str(config.google_credentials_path),
            "message": "credentials.json 파일 확인 완료 (실제 업로드/다운로드 시 OAuth 토큰 사용)",
        }

    return {"ok": False, "backend": target, "message": f"지원하지 않는 저장소 백엔드: {target}"}


def map_rclone_drive_ids(repo: VaultRepository, client: RcloneDriveClient) -> int:
    mapped = 0
    remote_files: dict[str, str] = {}
    for sub in ("packs", "thumbnails"):
        try:
            for item in client.lsjson(sub, recursive=True):
                fid = item.get("ID")
                rel = f"{sub}/{item.get('Path', '')}".replace("\\", "/")
                if fid:
                    remote_files[rel] = str(fid)
                    remote_files[Path(rel).name] = str(fid)
        except Exception:
            continue

    for sp in repo.list_storage_packs():
        assert sp.id is not None
        fid = (sp.drive_path and remote_files.get(sp.drive_path)) or remote_files.get(f"{sp.pack_key}.zip")
        if fid:
            repo.update_storage_pack_drive_info(sp.id, fid, sp.drive_path)
            mapped += 1
    return mapped


def sync_push_vault(
    config: VaultConfig,
    repo: VaultRepository,
    *,
    transfers: int = 4,
) -> dict[str, Any]:
    """Push packed Storage Packs and index/vault.db to the configured backend."""
    backend = config.effective_storage_backend
    sha_path = config.data_dir / "vault.db.sha256"

    if backend == "local":
        if not config.local_storage_path:
            raise ValueError("로컬 저장소 경로(local_storage_path)가 설정되지 않았습니다.")
        client = LocalStorageClient(config.local_storage_path)
        uploaded_packs = 0
        for tier in ("runtime", "source", "mixed"):
            local_tier = config.packed_dir / tier
            if local_tier.exists():
                for zp in sorted(local_tier.glob("*.zip")):
                    rel = f"packs/{tier}/{zp.name}"
                    fid = client.upload_file(zp, name=rel)
                    sp = repo.get_storage_pack_by_key(zp.stem)
                    if sp is not None and sp.id is not None:
                        repo.update_storage_pack_drive_info(sp.id, fid, rel)
                    uploaded_packs += 1
        thumb_dir = config.packed_dir / "thumbnails"
        if thumb_dir.exists():
            for zp in sorted(thumb_dir.glob("*.zip")):
                rel = f"thumbnails/{zp.name}"
                fid = client.upload_file(zp, name=rel)
                sp = repo.get_storage_pack_by_key(zp.stem)
                if sp is not None and sp.id is not None:
                    repo.update_storage_pack_drive_info(sp.id, fid, rel)
                uploaded_packs += 1

        sha_path.write_text(compute_sha256(config.db_path), encoding="utf-8")
        client.upload_file(config.db_path, name="index/vault.db")
        client.upload_file(sha_path, name="index/vault.db.sha256")
        return {
            "status": "ok",
            "backend": "local",
            "path": str(config.local_storage_path),
            "mapped_drive_ids": uploaded_packs,
        }

    if backend == "rclone":
        rclient = RcloneDriveClient(config)
        for tier in ("runtime", "source", "mixed"):
            local_tier = config.packed_dir / tier
            if local_tier.exists() and any(local_tier.glob("*.zip")):
                rclient.copy_directory(local_tier, f"packs/{tier}", transfers=transfers)
        thumb_dir = config.packed_dir / "thumbnails"
        if thumb_dir.exists() and any(thumb_dir.glob("*.zip")):
            rclient.copy_directory(thumb_dir, "thumbnails", transfers=transfers)

        mapped = map_rclone_drive_ids(repo, rclient)
        sha_path.write_text(compute_sha256(config.db_path), encoding="utf-8")
        rclient.upload_file(config.db_path, "index/vault.db")
        rclient.upload_file(sha_path, "index/vault.db.sha256")
        return {
            "status": "ok",
            "backend": "rclone",
            "remote": config.rclone_remote,
            "mapped_drive_ids": mapped,
        }

    # Google Drive OAuth API backend
    dclient = DriveStorage(config)
    packs_root = dclient.ensure_folder("packs")
    index_folder = dclient.ensure_folder("index")
    thumbs_folder = dclient.ensure_folder("thumbnails")
    mapped = 0
    for tier in ("runtime", "source", "mixed"):
        local_tier = config.packed_dir / tier
        if local_tier.exists() and any(local_tier.glob("*.zip")):
            tier_folder = dclient.ensure_folder(tier, parent_id=packs_root)
            for zp in sorted(local_tier.glob("*.zip")):
                fid = dclient.upload_file(zp, name=zp.name, parent_id=tier_folder)
                sp = repo.get_storage_pack_by_key(zp.stem)
                if sp is not None and sp.id is not None:
                    repo.update_storage_pack_drive_info(sp.id, fid, f"packs/{tier}/{zp.name}")
                mapped += 1
    thumb_dir = config.packed_dir / "thumbnails"
    if thumb_dir.exists():
        for zp in sorted(thumb_dir.glob("*.zip")):
            fid = dclient.upload_file(zp, name=zp.name, parent_id=thumbs_folder)
            sp = repo.get_storage_pack_by_key(zp.stem)
            if sp is not None and sp.id is not None:
                repo.update_storage_pack_drive_info(sp.id, fid, f"thumbnails/{zp.name}")
            mapped += 1

    sha_path.write_text(compute_sha256(config.db_path), encoding="utf-8")
    dclient.upload_file(config.db_path, name="vault.db", parent_id=index_folder)
    dclient.upload_file(sha_path, name="vault.db.sha256", parent_id=index_folder)
    return {"status": "ok", "backend": "api", "mapped_drive_ids": mapped}
