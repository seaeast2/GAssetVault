"""FastAPI application providing /search, /import, /ingest, /assets, and static Web UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from gasset_vault import __version__
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord, PackRecord, SearchQuery
from gasset_vault.db.repository import VaultRepository
from gasset_vault.drive.storage import resolve_asset_file
from gasset_vault.ingest.pipeline import ingest_source
from gasset_vault.service import EngineProfile, ImportResult, import_asset_to_target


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


class IngestRequest(BaseModel):
    source_path: str
    pack_name: str | None = None


def create_app(config: VaultConfig | None = None) -> FastAPI:
    cfg = config or VaultConfig()
    cfg.ensure_dirs()
    repo = VaultRepository(cfg.db_path)

    app = FastAPI(
        title="GAssetVault API",
        version=__version__,
        description="Game Asset Vault HTTP API for REngine, Unity, Unreal & Web UI",
    )
    app.state.config = cfg
    app.state.repo = repo

    web_index = Path(__file__).resolve().parents[1] / "web" / "index.html"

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
            "asset_count": repo.count_assets(),
            "db_path": str(cfg.db_path),
        }

    @app.get("/packs", response_model=list[PackRecord])
    def list_packs() -> list[PackRecord]:
        return repo.list_packs()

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
        return SearchResponse(total=len(items), items=items)

    @app.get("/assets/{asset_id}", response_model=AssetRecord)
    def get_asset(asset_id: str) -> AssetRecord:
        asset = repo.get_asset(asset_id)
        if asset is None:
            raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}")
        return asset

    @app.get("/assets/{asset_id}/thumbnail")
    def get_thumbnail(asset_id: str) -> FileResponse:
        asset = repo.get_asset(asset_id)
        if asset is None or not asset.thumbnail_path:
            raise HTTPException(status_code=404, detail="Thumbnail not found")
        thumb = Path(asset.thumbnail_path)
        if not thumb.exists():
            raise HTTPException(status_code=404, detail="Thumbnail file missing on disk")
        return FileResponse(thumb)

    @app.get("/assets/{asset_id}/file")
    def get_asset_file(asset_id: str, prefer_glb: bool = True) -> FileResponse:
        asset = repo.get_asset(asset_id)
        if asset is None:
            raise HTTPException(status_code=404, detail="Asset not found")
        try:
            path = resolve_asset_file(asset, cfg, prefer_glb=prefer_glb)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(path, filename=path.name)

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
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/ingest")
    def ingest_endpoint(req: IngestRequest) -> dict[str, Any]:
        src = Path(req.source_path)
        if not src.exists():
            raise HTTPException(status_code=404, detail=f"Source path not found: {src}")
        res = ingest_source(src, repo=repo, config=cfg, pack_name=req.pack_name)
        return {
            "pack_name": res.pack_name,
            "total_files": res.total_files,
            "added_assets": res.added_assets,
            "deduplicated_assets": res.deduplicated_assets,
            "texture_bundles_created": res.texture_bundles_created,
            "errors": res.errors,
        }

    return app
