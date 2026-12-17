"""Command-line interface for GAssetVault."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from gasset_vault.api.app import create_app
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import SearchQuery
from gasset_vault.db.repository import VaultRepository
from gasset_vault.ingest.pipeline import ingest_source
from gasset_vault.mcp.server import create_mcp_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gasset-vault", description="GAssetVault CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Start FastAPI HTTP server and Web 3D Viewer")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)

    sub.add_parser("mcp", help="Start FastMCP server over stdio")

    p_ingest = sub.add_parser("ingest", help="Ingest a .zip, .unitypackage, directory, or asset file")
    p_ingest.add_argument("source", type=Path)
    p_ingest.add_argument("--pack-name", default=None)

    p_search = sub.add_parser("search", help="Search assets in the local SQLite index")
    p_search.add_argument("query", nargs="?", default="")
    p_search.add_argument("--type", dest="asset_type", default=None)
    p_search.add_argument("--limit", type=int, default=10)

    args = parser.parse_args(argv)
    config = VaultConfig()
    config.ensure_dirs()

    if args.command == "serve":
        app = create_app(config)
        uvicorn.run(
            app,
            host=args.host or config.host,
            port=args.port or config.port,
        )
        return 0

    if args.command == "mcp":
        mcp = create_mcp_server(config)
        mcp.run()
        return 0

    if args.command == "ingest":
        repo = VaultRepository(config.db_path)
        res = ingest_source(args.source, repo=repo, config=config, pack_name=args.pack_name)
        print(
            json.dumps(
                {
                    "pack_name": res.pack_name,
                    "total_files": res.total_files,
                    "added_assets": res.added_assets,
                    "deduplicated_assets": res.deduplicated_assets,
                    "texture_bundles_created": res.texture_bundles_created,
                    "errors": res.errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "search":
        repo = VaultRepository(config.db_path)
        items = repo.search_assets(
            SearchQuery(query=args.query, asset_type=args.asset_type, limit=args.limit)
        )
        print(json.dumps([i.model_dump() for i in items], ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
