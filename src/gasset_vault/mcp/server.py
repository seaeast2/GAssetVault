"""MCP server exposing GAssetVault search, import, and pack cache tools for AI agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from gasset_vault.cache.manager import PackCacheManager
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import SearchQuery
from gasset_vault.db.repository import VaultRepository
from gasset_vault.service import EngineProfile, import_asset_to_target


def create_mcp_server(config: VaultConfig | None = None, cache_manager: PackCacheManager | None = None) -> MCPServer:
    cfg = config or VaultConfig()
    cfg.ensure_dirs()
    repo = VaultRepository(cfg.db_path)
    cm = cache_manager or PackCacheManager(cfg, repo)

    mcp = MCPServer("GAssetVault")

    @mcp.tool()
    def search_assets(
        query: str = "",
        asset_type: str | None = None,
        pack_name: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Search indexed game assets locally (returns description, bounds_meters, thumbnail_url, is_cached)."""
        items = repo.search_assets(
            SearchQuery(
                query=query,
                asset_type=asset_type,
                pack_name=pack_name,
                limit=limit,
            )
        )
        repo.enrich_assets_with_cache_info(items)
        return [item.model_dump() for item in items]

    @mcp.tool()
    def get_asset_details(asset_id: str) -> dict[str, Any]:
        """Get full metadata, bounds_meters, pivot, cache state, and tags for a specific asset_id."""
        asset = repo.get_asset(asset_id)
        if asset is None:
            raise ValueError(f"Asset not found: {asset_id}")
        repo.enrich_assets_with_cache_info([asset])
        return asset.model_dump()

    @mcp.tool()
    def import_asset(
        asset_id: str,
        target_dir: str,
        engine_profile: EngineProfile = "bevy",
        filename: str | None = None,
        project_id: str | None = None,
        include_dependencies: bool = True,
    ) -> dict[str, Any]:
        """Import an asset into a target project folder (downloads ~100MB Storage Pack on cache miss)."""
        res = import_asset_to_target(
            asset_id=asset_id,
            target_dir=Path(target_dir),
            repo=repo,
            config=cfg,
            engine_profile=engine_profile,
            filename=filename,
            project_id=project_id,
            include_dependencies=include_dependencies,
            cache_manager=cm,
        )
        return res.model_dump()

    @mcp.tool()
    def list_packs() -> list[dict[str, Any]]:
        """List all ingested source asset packs in the vault."""
        return [p.model_dump() for p in repo.list_packs()]

    @mcp.tool()
    def get_cache_status() -> dict[str, Any]:
        """Return current local Storage Pack cache usage, hit rate, and cached pack scores."""
        return cm.get_status()

    @mcp.tool()
    def pin_pack(storage_pack_id: int, pinned: bool = True, reason: str | None = None) -> dict[str, Any]:
        """Pin or unpin a cached Storage Pack so frequently used assets are never evicted."""
        ok = cm.pin_pack(storage_pack_id, reason=reason) if pinned else cm.unpin_pack(storage_pack_id)
        if not ok:
            raise ValueError(f"StoragePack {storage_pack_id} is not currently cached locally.")
        return {"storage_pack_id": storage_pack_id, "is_pinned": pinned, "reason": reason if pinned else None}

    return mcp
