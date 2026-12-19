"""Command-line interface for GAssetVault."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from gasset_vault.api.app import create_app
from gasset_vault.cache.manager import PackCacheManager
from gasset_vault.config import VaultConfig
from gasset_vault.db.models import SearchQuery
from gasset_vault.db.repository import VaultRepository
from gasset_vault.index_sync import pull_index, vault_session
from gasset_vault.drive.rclone import RcloneDriveClient
from gasset_vault.ingest.pipeline import ingest_source, ingest_source_recursive
from gasset_vault.mcp.server import create_mcp_server
from gasset_vault.pack.migrator import build_unpacked_assets, migrate_existing_vault
from gasset_vault.pack.packer import verify_storage_packs
from gasset_vault.sync_service import map_rclone_drive_ids, sync_push_vault
from gasset_vault.tray import run_desktop, run_tray


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gasset-vault", description="GAssetVault CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Start FastAPI HTTP server and Web UI")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)

    sub.add_parser("desktop", help="Open the Web UI and start a server if needed")
    p_tray = sub.add_parser("tray", help="Start background HTTP server with system tray icon")
    p_tray.add_argument("--open", dest="open_browser", action="store_true", help="Open Web UI on launch")

    sub.add_parser("mcp", help="Start MCP server over stdio")

    p_ingest = sub.add_parser("ingest", help="Ingest a .zip, .unitypackage, directory, or asset file")
    p_ingest.add_argument("source", type=Path)
    p_ingest.add_argument("--pack-name", default=None)

    p_search = sub.add_parser("search", help="Search assets in the local SQLite index")
    p_search.add_argument("query", nargs="?", default="")
    p_search.add_argument("--type", dest="asset_type", default=None)
    p_search.add_argument("--limit", type=int, default=10)

    # ---- pack commands ----
    p_pack = sub.add_parser("pack", help="Build, migrate, list, or verify ~100MB Storage Packs")
    pack_sub = p_pack.add_subparsers(dest="pack_cmd", required=True)

    p_pmig = pack_sub.add_parser("migrate", help="Pack existing vault/, cache/glb/, thumbnails/ into Storage Packs")
    p_pmig.add_argument("--target-mb", type=int, default=None)
    p_pmig.add_argument("--hard-max-mb", type=int, default=None)
    p_pmig.add_argument("--tier-mode", choices=["split", "mixed"], default=None)
    p_pmig.add_argument("--no-thumbnails", action="store_true")
    p_pmig.add_argument("--rebuild", action="store_true")
    p_pmig.add_argument("--dry-run", action="store_true")

    p_pbld = pack_sub.add_parser("build", help="Pack newly ingested unpacked assets into Storage Packs")
    p_pbld.add_argument("--target-mb", type=int, default=None)
    p_pbld.add_argument("--no-thumbnails", action="store_true")

    p_pver = pack_sub.add_parser("verify", help="Verify SHA-256 of Storage Packs and sample entries")
    p_pver.add_argument("--sample", type=int, default=100)

    p_pls = pack_sub.add_parser("list", help="List Storage Packs")
    p_pls.add_argument("--tier", default=None)

    # ---- cache commands ----
    p_cache = sub.add_parser("cache", help="Inspect and manage local Storage Pack cache")
    cache_sub = p_cache.add_subparsers(dest="cache_cmd", required=True)

    cache_sub.add_parser("status", help="Show cache status and hit rate")

    p_cpin = cache_sub.add_parser("pin", help="Pin a cached Storage Pack")
    p_cpin.add_argument("storage_pack_id", type=int)
    p_cpin.add_argument("--reason", default=None)

    p_cunpin = cache_sub.add_parser("unpin", help="Unpin a cached Storage Pack")
    p_cunpin.add_argument("storage_pack_id", type=int)

    cache_sub.add_parser("evict", help="Evict low-priority packs if above limits")

    p_cwarm = cache_sub.add_parser("prewarm", help="Download top-K popular packs into cache")
    p_cwarm.add_argument("--top", type=int, default=5)

    # ---- sync commands ----
    p_sync = sub.add_parser("sync", help="Sync packed Storage Packs and vault.db with configured backend")
    sync_sub = p_sync.add_subparsers(dest="sync_cmd", required=True)

    p_spush = sync_sub.add_parser("push", help="Upload packed/ and index/vault.db to storage backend")
    p_spush.add_argument("--remote", default=None)
    p_spush.add_argument("--transfers", type=int, default=4)

    p_smap = sync_sub.add_parser("map-ids", help="Map Google Drive file_ids into storage_packs via rclone lsjson")
    p_smap.add_argument("--remote", default=None)

    p_spull = sync_sub.add_parser("pull-index", help="Download index/vault.db from storage backend")
    p_spull.add_argument("--remote", default=None)

    args = parser.parse_args(argv)
    config = VaultConfig.load_with_settings()
    config.ensure_dirs()

    try:
        if args.command == "sync" and args.sync_cmd == "pull-index":
            if args.remote:
                config.rclone_remote = args.remote
            backup = pull_index(config)
            _print_json({"status": "ok", "db_path": str(config.db_path), "backup": str(backup) if backup else None})
            return 0
        with vault_session(config):
            return _run(args, config)
    except (RuntimeError, ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


def _run(args: argparse.Namespace, config: VaultConfig) -> int:
    if args.command == "serve":
        app = create_app(config)
        uvicorn.run(app, host=args.host or config.host, port=args.port or config.port)
        return 0

    if args.command == "desktop":
        return run_desktop(config)

    if args.command == "tray":
        return run_tray(config, open_browser=args.open_browser)

    if args.command == "mcp":
        mcp = create_mcp_server(config)
        mcp.run()
        return 0

    if args.command == "ingest":
        repo = VaultRepository(config.db_path)
        res = ingest_source_recursive(args.source, repo=repo, config=config, pack_name=args.pack_name)
        _print_json(
            {
                "pack_name": res.pack_name,
                "total_files": res.total_files,
                "added_assets": res.added_assets,
                "deduplicated_assets": res.deduplicated_assets,
                "texture_bundles_created": res.texture_bundles_created,
                "errors": res.errors,
                "pack_results": res.pack_results,
            }
        )
        return 0

    if args.command == "search":
        repo = VaultRepository(config.db_path)
        items = repo.search_assets(
            SearchQuery(query=args.query, asset_type=args.asset_type, limit=args.limit)
        )
        repo.enrich_assets_with_cache_info(items)
        _print_json([i.model_dump() for i in items])
        return 0

    if args.command == "pack":
        repo = VaultRepository(config.db_path)
        if args.pack_cmd == "migrate":
            if args.target_mb:
                config.pack_target_bytes = args.target_mb * 1024 * 1024
                if not args.hard_max_mb:
                    config.pack_hard_max_bytes = int(config.pack_target_bytes * 1.2)
            if args.hard_max_mb:
                config.pack_hard_max_bytes = args.hard_max_mb * 1024 * 1024
            if args.tier_mode:
                config.pack_tier_mode = args.tier_mode
            summary = migrate_existing_vault(
                repo,
                config,
                dry_run=args.dry_run,
                include_thumbnails=not args.no_thumbnails,
                rebuild=args.rebuild,
            )
            _print_json(
                {
                    "tier_mode": summary.tier_mode,
                    "dry_run": summary.dry_run,
                    "total_packs": summary.total_packs,
                    "total_files_packed": summary.total_files_packed,
                    "total_deduplicated": summary.total_deduplicated,
                    "total_bytes": summary.total_bytes,
                    "by_tier": {
                        t: {
                            "packs_created": r.packs_created,
                            "files_packed": r.total_files_packed,
                            "deduplicated_entries": r.deduplicated_entries,
                            "oversized_packs": r.oversized_packs,
                            "total_bytes": r.total_bytes,
                        }
                        for t, r in summary.results.items()
                    },
                }
            )
            return 0

        if args.pack_cmd == "build":
            if args.target_mb:
                config.pack_target_bytes = args.target_mb * 1024 * 1024
                config.pack_hard_max_bytes = int(config.pack_target_bytes * 1.2)
            summary = build_unpacked_assets(repo, config, include_thumbnails=not args.no_thumbnails)
            _print_json(
                {
                    "total_packs": summary.total_packs,
                    "total_files_packed": summary.total_files_packed,
                    "total_deduplicated": summary.total_deduplicated,
                    "total_bytes": summary.total_bytes,
                }
            )
            return 0

        if args.pack_cmd == "verify":
            res = verify_storage_packs(repo, config, sample_size=args.sample)
            _print_json(
                {
                    "packs_checked": res.packs_checked,
                    "packs_ok": res.packs_ok,
                    "entries_sampled": res.entries_sampled,
                    "entries_ok": res.entries_ok,
                    "errors": res.errors,
                }
            )
            return 0 if not res.errors else 1

        if args.pack_cmd == "list":
            _print_json([p.model_dump() for p in repo.list_storage_packs(tier=args.tier)])
            return 0

    if args.command == "cache":
        repo = VaultRepository(config.db_path)
        cm = PackCacheManager(config, repo)
        if args.cache_cmd == "status":
            _print_json(cm.get_status())
            return 0
        if args.cache_cmd == "pin":
            ok = cm.pin_pack(args.storage_pack_id, reason=args.reason)
            _print_json({"storage_pack_id": args.storage_pack_id, "pinned": ok})
            return 0 if ok else 1
        if args.cache_cmd == "unpin":
            ok = cm.unpin_pack(args.storage_pack_id)
            _print_json({"storage_pack_id": args.storage_pack_id, "unpinned": ok})
            return 0 if ok else 1
        if args.cache_cmd == "evict":
            _print_json(cm.evict_if_needed())
            return 0
        if args.cache_cmd == "prewarm":
            _print_json({"results": cm.prewarm(top_k=args.top)})
            return 0

    if args.command == "sync":
        if args.remote:
            config.rclone_remote = args.remote

        repo = VaultRepository(config.db_path)

        if args.sync_cmd == "push":
            _print_json(sync_push_vault(config, repo, transfers=args.transfers))
            return 0

        if args.sync_cmd == "map-ids":
            client = RcloneDriveClient(config)
            mapped = map_rclone_drive_ids(repo, client)
            _print_json({"status": "ok", "mapped_drive_ids": mapped})
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
