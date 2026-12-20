"""FastAPI application providing /search, /import, /ingest, /cache, /settings, /sync, and Web UI."""

from __future__ import annotations

import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from gasset_vault import __version__
from gasset_vault.cache.manager import InsufficientCacheSpaceError, PackCacheManager
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord, PackRecord, SearchQuery, StoragePackRecord
from gasset_vault.db.repository import VaultRepository
from gasset_vault.drive.rclone import find_rclone_executable
from gasset_vault.ingest.pipeline import _find_blender_executable, ingest_source, ingest_source_recursive
from gasset_vault.pack.migrator import build_unpacked_assets
from gasset_vault.resources import get_resource_path
from gasset_vault.service import (
    EngineProfile,
    ImportResult,
    import_asset_to_target,
    resolve_asset_for_serving,
)
from gasset_vault.sync_service import sync_push_vault, test_storage_connection


class SearchRequest(BaseModel):
    query: str = ""
    asset_type: str | None = None
    pack_name: str | None = None
    ext: str | None = None
    limit: int = Field(default=20, ge=1, le=200)
    offset: int = Field(default=0, ge=0)


class SearchResponse(BaseModel):
    total: int
    items: list[AssetRecord]


class ImportRequest(BaseModel):
    asset_id: str
    target_dir: str
    engine_profile: EngineProfile = "bevy"
    filename: str | None = None
    project_id: str | None = None
    include_dependencies: bool = True
    allow_download: bool = True


class IngestRequest(BaseModel):
    source_path: str
    pack_name: str | None = None


class IngestPipelineRequest(BaseModel):
    source_path: str
    pack_name: str | None = None
    auto_pack: bool = True
    auto_sync: bool = False


class BrowsePathRequest(BaseModel):
    kind: str = "file"  # "file" | "folder"


class PinRequest(BaseModel):
    reason: str | None = None


class PrewarmRequest(BaseModel):
    top_k: int = Field(default=5, ge=0, le=100)
    pack_ids: list[int] | None = None


class TestStorageRequest(BaseModel):
    storage_backend: str | None = None
    local_storage_path: str | None = None
    rclone_remote: str | None = None
    rclone_path: str | None = None


def _system_info(cfg: VaultConfig, repo: VaultRepository) -> dict[str, Any]:
    disk = shutil.disk_usage(cfg.data_dir)
    if getattr(sys, "frozen", False):
        command = Path(sys.executable).with_name("gasset-vault-cli.exe" if sys.platform == "win32" else "gasset-vault-cli")
        for link in (Path.home() / ".local/bin/gasset-vault", Path("/usr/bin/gasset-vault")):
            if link.is_symlink() and link.resolve() == command.resolve():
                command = link
                break
    else:
        command = Path(sys.executable).with_name("gasset-vault.exe" if sys.platform == "win32" else "gasset-vault")
    blender = _find_blender_executable(cfg.blender_path)
    try:
        rclone_exe = find_rclone_executable(cfg.rclone_path)
    except FileNotFoundError:
        rclone_exe = None
    db_bytes = cfg.db_path.stat().st_size if cfg.db_path.exists() else 0
    return {
        "version": __version__,
        "data_dir": str(cfg.data_dir),
        "cli_path": str(command),
        "db_bytes": db_bytes,
        "asset_count": repo.count_assets(),
        "source_pack_count": len(repo.list_packs()),
        "storage_pack_count": len(repo.list_storage_packs()),
        "disk_free_bytes": disk.free,
        "disk_total_bytes": disk.total,
        "blender_detected": blender or "",
        "rclone_detected": rclone_exe or "",
    }


def create_app(config: VaultConfig | None = None, cache_manager: PackCacheManager | None = None) -> FastAPI:
    cfg = config or VaultConfig.load_with_settings()
    cfg.ensure_dirs()
    repo = VaultRepository(cfg.db_path)
    cm = cache_manager or PackCacheManager(cfg, repo)

    app = FastAPI(
        title="GAssetVault API",
        version=__version__,
        description="Game Asset Vault HTTP API for REngine, Unity, Unreal & Web UI",
    )
    app.state.config = cfg
    app.state.repo = repo
    app.state.cache_manager = cm

    jobs_lock = threading.Lock()
    ingest_jobs: dict[str, dict[str, Any]] = {}
    latest_job_id: list[str | None] = [None]

    def _compute_percent(
        phase: str,
        pack_index: int,
        pack_total: int,
        file_index: int,
        file_total: int,
        auto_pack: bool,
        auto_sync: bool,
    ) -> int:
        ingest_max = 100 - (10 if auto_pack else 0) - (5 if auto_sync else 0)
        if phase == "done":
            return 100
        if phase == "sync":
            return 97
        if phase == "pack":
            return min(99, ingest_max + 2)
        if phase == "scan":
            return 1
        pt = max(1, pack_total)
        pi = max(1, min(pack_index or 1, pt))
        frac = (file_index / file_total) if file_total > 0 else 0.0
        frac = max(0.0, min(1.0, frac))
        if phase == "unpack":
            sub = 0.05
        elif phase == "blender":
            sub = 0.10 + 0.55 * frac
        elif phase == "index":
            sub = 0.65 + 0.34 * frac
        elif phase == "pack_done":
            sub = 1.0
        else:
            sub = 0.0
        overall = ((pi - 1) + sub) / pt
        return max(1, min(ingest_max, int(round(overall * ingest_max))))

    def _serialize_ingest_result(ing: Any) -> dict[str, Any]:
        return {
            "pack_name": ing.pack_name,
            "total_files": ing.total_files,
            "added_assets": ing.added_assets,
            "deduplicated_assets": ing.deduplicated_assets,
            "texture_bundles_created": ing.texture_bundles_created,
            "errors": ing.errors,
            "pack_results": ing.pack_results,
        }

    def _run_pipeline_job(job_id: str, req: IngestPipelineRequest) -> None:
        src = Path(req.source_path)
        prev_added_base = 0
        prev_dedup_base = 0
        last_pack_idx = 0

        def _on_progress(ev: dict[str, Any]) -> None:
            nonlocal prev_added_base, prev_dedup_base, last_pack_idx
            with jobs_lock:
                job = ingest_jobs.get(job_id)
                if job is None:
                    return
                phase = str(ev.get("phase") or job["phase"])
                pack_index = int(ev.get("pack_index", job["pack_index"]))
                pack_total = int(ev.get("pack_total", job["pack_total"]))
                file_index = int(ev.get("file_index", job["file_index"]))
                file_total = int(ev.get("file_total", job["file_total"]))
                if phase == "pack_done":
                    if "added_assets" in ev:
                        prev_added_base = int(ev["added_assets"])
                        job["added_assets"] = prev_added_base
                    if "deduplicated_assets" in ev:
                        prev_dedup_base = int(ev["deduplicated_assets"])
                        job["deduplicated_assets"] = prev_dedup_base
                    if "errors_count" in ev:
                        job["errors_count"] = int(ev["errors_count"])
                    last_pack_idx = pack_index
                elif phase == "index":
                    if "pack_added" in ev:
                        job["added_assets"] = prev_added_base + int(ev["pack_added"])
                    if "pack_dedup" in ev:
                        job["deduplicated_assets"] = prev_dedup_base + int(ev["pack_dedup"])
                job["phase"] = phase
                job["pack_index"] = pack_index
                job["pack_total"] = pack_total
                job["file_index"] = file_index
                job["file_total"] = file_total
                if "current_pack" in ev:
                    job["current_pack"] = str(ev["current_pack"])
                if "current_item" in ev:
                    job["current_item"] = str(ev["current_item"])
                if "message" in ev:
                    job["message"] = str(ev["message"])
                pct = _compute_percent(
                    phase,
                    pack_index,
                    pack_total,
                    file_index,
                    file_total,
                    req.auto_pack,
                    req.auto_sync,
                )
                job["percent"] = max(int(job["percent"]), pct)
                job["updated_at"] = time.time()

        try:
            ing = ingest_source_recursive(
                src,
                repo=repo,
                config=cfg,
                pack_name=req.pack_name,
                progress_callback=_on_progress,
            )
            result: dict[str, Any] = {
                "ingest": _serialize_ingest_result(ing),
                "pack_build": None,
                "sync_push": None,
            }
            with jobs_lock:
                job = ingest_jobs[job_id]
                job["added_assets"] = ing.added_assets
                job["deduplicated_assets"] = ing.deduplicated_assets
                job["errors_count"] = len(ing.errors)

            if req.auto_pack:
                _on_progress(
                    {
                        "phase": "pack",
                        "current_item": "",
                        "message": "Storage Pack 생성 중 (~100 MiB)...",
                    }
                )
                summary = build_unpacked_assets(repo, cfg)
                result["pack_build"] = {
                    "total_packs": summary.total_packs,
                    "total_files_packed": summary.total_files_packed,
                    "total_deduplicated": summary.total_deduplicated,
                    "total_bytes": summary.total_bytes,
                }

            if req.auto_sync:
                _on_progress(
                    {
                        "phase": "sync",
                        "current_item": "",
                        "message": "원격/로컬 저장소로 동기화 중...",
                    }
                )
                try:
                    result["sync_push"] = sync_push_vault(cfg, repo)
                except Exception as exc:
                    result["sync_push"] = {"status": "error", "error": str(exc)}

            with jobs_lock:
                job = ingest_jobs[job_id]
                job["status"] = "completed"
                job["phase"] = "done"
                job["percent"] = 100
                job["message"] = "에셋 추가 완료"
                job["result"] = result
                job["finished_at"] = time.time()
                job["updated_at"] = time.time()
        except Exception as exc:
            with jobs_lock:
                job = ingest_jobs[job_id]
                job["status"] = "error"
                job["phase"] = "error"
                job["error"] = str(exc)
                job["message"] = f"오류: {exc}"
                job["finished_at"] = time.time()
                job["updated_at"] = time.time()

    if cfg.prefetch_top_k > 0:
        threading.Thread(
            target=cm.prewarm,
            kwargs={"top_k": cfg.prefetch_top_k},
            daemon=True,
        ).start()

    web_index = get_resource_path("gasset_vault/web/index.html")

    @app.get("/", response_class=HTMLResponse)
    def web_ui() -> HTMLResponse:
        if web_index.exists():
            return HTMLResponse(web_index.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>GAssetVault API</h1>")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "storage_backend": cfg.effective_storage_backend,
            "asset_count": repo.count_assets(),
            "storage_pack_count": len(repo.list_storage_packs()),
            "db_path": str(cfg.db_path),
        }

    @app.get("/settings")
    def get_settings() -> dict[str, Any]:
        return {
            "settings": cfg.public_dict(),
            "system": _system_info(cfg, repo),
        }

    @app.put("/settings")
    def update_settings(payload: dict[str, Any]) -> dict[str, Any]:
        old_host, old_port = cfg.host, cfg.port
        try:
            cfg.save_settings(payload)
            cm.update_config(cfg)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        restart_required = (cfg.host != old_host) or (cfg.port != old_port)
        return {
            "settings": cfg.public_dict(),
            "system": _system_info(cfg, repo),
            "restart_required": restart_required,
        }

    @app.post("/settings/test-storage")
    def test_storage(req: TestStorageRequest) -> dict[str, Any]:
        return test_storage_connection(
            cfg,
            backend=req.storage_backend,
            local_storage_path=req.local_storage_path,
            rclone_remote=req.rclone_remote,
            rclone_path=req.rclone_path,
        )

    @app.post("/sync/push")
    def sync_push() -> dict[str, Any]:
        try:
            return sync_push_vault(cfg, repo)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/packs", response_model=list[PackRecord])
    def list_packs() -> list[PackRecord]:
        return repo.list_packs()

    @app.get("/storage-packs", response_model=list[StoragePackRecord])
    def list_storage_packs(tier: str | None = None, status: str | None = None) -> list[StoragePackRecord]:
        return repo.list_storage_packs(tier=tier, status=status)

    @app.post("/packs/build")
    def build_packs() -> dict[str, Any]:
        summary = build_unpacked_assets(repo, cfg)
        return {
            "tier_mode": summary.tier_mode,
            "total_packs": summary.total_packs,
            "total_files_packed": summary.total_files_packed,
            "total_deduplicated": summary.total_deduplicated,
            "total_bytes": summary.total_bytes,
            "by_tier": {
                tier: {
                    "packs_created": r.packs_created,
                    "files_packed": r.total_files_packed,
                    "deduplicated_entries": r.deduplicated_entries,
                    "total_bytes": r.total_bytes,
                }
                for tier, r in summary.results.items()
            },
        }

    @app.post("/search", response_model=SearchResponse)
    def search_assets(req: SearchRequest) -> SearchResponse:
        items = repo.search_assets(
            SearchQuery(
                query=req.query,
                asset_type=req.asset_type,
                pack_name=req.pack_name,
                ext=req.ext,
                limit=req.limit,
                offset=req.offset,
            )
        )
        repo.enrich_assets_with_cache_info(items)
        return SearchResponse(total=len(items), items=items)

    @app.get("/assets/{asset_id}", response_model=AssetRecord)
    def get_asset(asset_id: str) -> AssetRecord:
        asset = repo.get_asset(asset_id)
        if asset is None:
            raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}")
        repo.enrich_assets_with_cache_info([asset])
        return asset

    @app.get("/assets/{asset_id}/thumbnail")
    def get_thumbnail(asset_id: str) -> FileResponse:
        asset = repo.get_asset(asset_id)
        if asset is None or not asset.thumbnail_path:
            raise HTTPException(status_code=404, detail="Thumbnail not found")
        thumb = Path(asset.thumbnail_path)
        if not thumb.exists():
            raise HTTPException(status_code=404, detail="Thumbnail file missing on disk")
        return FileResponse(thumb, headers={"Cache-Control": "no-cache"})

    @app.get("/assets/{asset_id}/file")
    def get_asset_file(asset_id: str, prefer_glb: bool = True, allow_download: bool = True) -> FileResponse:
        asset = repo.get_asset(asset_id)
        if asset is None:
            raise HTTPException(status_code=404, detail="Asset not found")
        try:
            path = resolve_asset_for_serving(
                asset,
                repo,
                cfg,
                prefer_glb=prefer_glb,
                allow_download=allow_download,
                cache_manager=cm,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InsufficientCacheSpaceError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        return FileResponse(path, filename=path.name, headers={"Cache-Control": "no-cache"})

    @app.post("/import", response_model=ImportResult)
    def import_asset(req: ImportRequest) -> ImportResult:
        try:
            return import_asset_to_target(
                asset_id=req.asset_id,
                target_dir=Path(req.target_dir),
                repo=repo,
                config=cfg,
                engine_profile=req.engine_profile,
                filename=req.filename,
                project_id=req.project_id,
                include_dependencies=req.include_dependencies,
                allow_download=req.allow_download,
                cache_manager=cm,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InsufficientCacheSpaceError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/ingest")
    def ingest_endpoint(req: IngestRequest) -> dict[str, Any]:
        src = Path(req.source_path)
        if not src.exists():
            raise HTTPException(status_code=404, detail=f"Source path not found: {src}")
        res = ingest_source_recursive(src, repo=repo, config=cfg, pack_name=req.pack_name)
        return {
            "pack_name": res.pack_name,
            "total_files": res.total_files,
            "added_assets": res.added_assets,
            "deduplicated_assets": res.deduplicated_assets,
            "texture_bundles_created": res.texture_bundles_created,
            "errors": res.errors,
            "pack_results": res.pack_results,
        }

    @app.post("/ingest/browse")
    def browse_path(req: BrowsePathRequest) -> dict[str, Any]:
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            try:
                if req.kind == "folder":
                    selected = filedialog.askdirectory(title="추가할 에셋 폴더 선택")
                else:
                    selected = filedialog.askopenfilename(
                        title="추가할 에셋 파일 선택",
                        filetypes=[
                            (
                                "Game Assets",
                                "*.unitypackage *.zip *.fbx *.glb *.gltf *.obj *.png *.jpg *.jpeg *.tga *.wav *.ogg *.mp3",
                            ),
                            ("All Files", "*.*"),
                        ],
                    )
            finally:
                root.destroy()
            if not selected:
                return {"ok": True, "cancelled": True, "path": ""}
            return {"ok": True, "cancelled": False, "path": selected}
        except Exception as exc:
            return {
                "ok": False,
                "cancelled": False,
                "path": "",
                "message": f"파일 선택 창을 열 수 없습니다. 경로를 직접 입력해 주세요. ({exc})",
            }

    @app.post("/ingest/pipeline/start")
    def start_ingest_pipeline(req: IngestPipelineRequest) -> dict[str, Any]:
        src = Path(req.source_path)
        if not src.exists():
            raise HTTPException(status_code=404, detail=f"경로를 찾을 수 없습니다: {src}")

        job_id = str(uuid.uuid4())
        now = time.time()
        job_state: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "phase": "scan",
            "percent": 1,
            "message": "에셋 스캔 준비 중...",
            "source_path": str(src),
            "pack_index": 0,
            "pack_total": 0,
            "file_index": 0,
            "file_total": 0,
            "current_pack": "",
            "current_item": "",
            "added_assets": 0,
            "deduplicated_assets": 0,
            "errors_count": 0,
            "result": None,
            "error": None,
            "started_at": now,
            "updated_at": now,
            "finished_at": None,
        }
        with jobs_lock:
            ingest_jobs[job_id] = job_state
            latest_job_id[0] = job_id

        threading.Thread(target=_run_pipeline_job, args=(job_id, req), daemon=True).start()
        return dict(job_state)

    @app.get("/ingest/jobs/latest")
    def get_latest_ingest_job() -> dict[str, Any]:
        with jobs_lock:
            jid = latest_job_id[0]
            if not jid or jid not in ingest_jobs:
                return {"job": None}
            return {"job": dict(ingest_jobs[jid])}

    @app.get("/ingest/jobs/{job_id}")
    def get_ingest_job(job_id: str) -> dict[str, Any]:
        with jobs_lock:
            job = ingest_jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail=f"작업을 찾을 수 없습니다: {job_id}")
            return dict(job)

    @app.post("/ingest/pipeline")
    def ingest_pipeline(req: IngestPipelineRequest) -> dict[str, Any]:
        src = Path(req.source_path)
        if not src.exists():
            raise HTTPException(status_code=404, detail=f"경로를 찾을 수 없습니다: {src}")

        ing = ingest_source_recursive(src, repo=repo, config=cfg, pack_name=req.pack_name)
        result: dict[str, Any] = {
            "ingest": _serialize_ingest_result(ing),
            "pack_build": None,
            "sync_push": None,
        }

        if req.auto_pack:
            summary = build_unpacked_assets(repo, cfg)
            result["pack_build"] = {
                "total_packs": summary.total_packs,
                "total_files_packed": summary.total_files_packed,
                "total_deduplicated": summary.total_deduplicated,
                "total_bytes": summary.total_bytes,
            }

        if req.auto_sync:
            try:
                result["sync_push"] = sync_push_vault(cfg, repo)
            except Exception as exc:
                result["sync_push"] = {"status": "error", "error": str(exc)}

        return result

    # ---- Cache management endpoints ----

    @app.get("/cache/status")
    def cache_status() -> dict[str, Any]:
        return cm.get_status()

    @app.post("/cache/packs/{storage_pack_id}/pin")
    def pin_pack(storage_pack_id: int, req: PinRequest | None = None) -> dict[str, Any]:
        reason = req.reason if req else None
        ok = cm.pin_pack(storage_pack_id, reason=reason)
        if not ok:
            raise HTTPException(
                status_code=404,
                detail=f"StoragePack {storage_pack_id} is not currently cached locally.",
            )
        return {"storage_pack_id": storage_pack_id, "is_pinned": True, "reason": reason}

    @app.delete("/cache/packs/{storage_pack_id}/pin")
    def unpin_pack(storage_pack_id: int) -> dict[str, Any]:
        ok = cm.unpin_pack(storage_pack_id)
        if not ok:
            raise HTTPException(
                status_code=404,
                detail=f"StoragePack {storage_pack_id} is not currently cached locally.",
            )
        return {"storage_pack_id": storage_pack_id, "is_pinned": False}

    @app.post("/cache/evict")
    def evict_cache() -> dict[str, Any]:
        return cm.evict_if_needed()

    @app.post("/cache/prewarm")
    def prewarm_cache(req: PrewarmRequest) -> dict[str, Any]:
        results = cm.prewarm(top_k=req.top_k, pack_ids=req.pack_ids)
        return {"results": results}

    return app
