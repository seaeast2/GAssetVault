"""FastMCP server exposing GAssetVault search and import tools for AI agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from gasset_vault.config import VaultConfig
from gasset_vault.db.models import SearchQuery
from gasset_vault.db.repository import VaultRepository
from gasset_vault.service import EngineProfile, import_asset_to_target


def create_mcp_server(config: VaultConfig | None = None) -> MCPServer:
    cfg = config or VaultConfig()
    cfg.ensure_dirs()
    repo = VaultRepository(cfg.db_path)

    mcp = MCPServer("GAssetVault")

    @mcp.tool()
    def search_assets(
        query: str = "",
        asset_type: str | None = None,
        pack_name: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Search indexed game assets by keyword, type ('3d', 'texture', 'audio'), or pack name."""
        items = repo.search_assets(
            SearchQuery(
                query=query,
                asset_type=asset_type,
                pack_name=pack_name,
                limit=limit,
            )
        )
        return [item.model_dump() for item in items]

    @mcp.tool()
    def get_asset_details(asset_id: str) -> dict[str, Any]:
        """Get full metadata, bounds_meters, pivot, and tags for a specific asset_id."""
        asset = repo.get_asset(asset_id)
        if asset is None:
            raise ValueError(f"Asset not found: {asset_id}")
        return asset.model_dump()

    @mcp.tool()
    def import_asset(
        asset_id: str,
        target_dir: str,
        engine_profile: EngineProfile = "bevy",
        filename: str | None = None,
    ) -> dict[str, Any]:
        """Import an asset into a target project folder (e.g. REngine/assets/imported or Unity/Assets)."""
        res = import_asset_to_target(
            asset_id=asset_id,
            target_dir=Path(target_dir),
            repo=repo,
            config=cfg,
            engine_profile=engine_profile,
            filename=filename,
        )
        return res.model_dump()

    @mcp.tool()
    def list_packs() -> list[dict[str, Any]]:
        """List all ingested asset packs in the vault."""
        return [p.model_dump() for p in repo.list_packs()]

    return mcp
