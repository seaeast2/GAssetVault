"""SQLite + FTS5 repository for GAssetVault."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from gasset_vault.db.models import (
    AssetAccessLog,
    AssetPackEntry,
    AssetRecord,
    PackCacheState,
    PackRecord,
    SearchQuery,
    StoragePackRecord,
    TextureBundleRecord,
)

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS packs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    source_path TEXT,
    source_engine TEXT NOT NULL DEFAULT 'generic',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    pack_id INTEGER NOT NULL REFERENCES packs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    ext TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    local_path TEXT,
    glb_path TEXT,
    drive_file_id TEXT,
    drive_glb_file_id TEXT,
    thumbnail_path TEXT,
    source_unit TEXT NOT NULL DEFAULT 'm',
    bounds_x REAL,
    bounds_y REAL,
    bounds_z REAL,
    pivot TEXT NOT NULL DEFAULT 'bottom_center',
    placement_type TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    description TEXT NOT NULL DEFAULT '',
    tags_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_assets_sha256 ON assets(sha256);
CREATE INDEX IF NOT EXISTS idx_assets_type ON assets(asset_type);
CREATE INDEX IF NOT EXISTS idx_assets_pack ON assets(pack_id);

CREATE TABLE IF NOT EXISTS texture_bundles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pack_id INTEGER NOT NULL REFERENCES packs(id) ON DELETE CASCADE,
    material_name TEXT NOT NULL,
    base_dir TEXT NOT NULL,
    maps_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(pack_id, material_name, base_dir)
);

CREATE VIRTUAL TABLE IF NOT EXISTS assets_fts USING fts5(
    asset_id UNINDEXED,
    name,
    relative_path,
    description,
    tags_text,
    pack_name
);

CREATE TABLE IF NOT EXISTS storage_packs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pack_key TEXT UNIQUE NOT NULL,
    tier TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'zip',
    target_bytes INTEGER NOT NULL,
    actual_bytes INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    is_oversized INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    drive_file_id TEXT,
    drive_path TEXT,
    source_pack_hint TEXT,
    status TEXT NOT NULL DEFAULT 'building',
    created_at TEXT NOT NULL,
    uploaded_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_storage_packs_tier_status ON storage_packs(tier, status);
CREATE INDEX IF NOT EXISTS idx_storage_packs_drive_id ON storage_packs(drive_file_id);

CREATE TABLE IF NOT EXISTS asset_pack_entries (
    asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    variant TEXT NOT NULL,
    storage_pack_id INTEGER NOT NULL REFERENCES storage_packs(id) ON DELETE CASCADE,
    entry_path TEXT NOT NULL,
    uncompressed_size INTEGER NOT NULL,
    compressed_size INTEGER NOT NULL DEFAULT 0,
    entry_crc32 INTEGER,
    byte_offset INTEGER,
    sha256 TEXT NOT NULL,
    PRIMARY KEY (asset_id, variant)
);

CREATE INDEX IF NOT EXISTS idx_ape_storage_pack ON asset_pack_entries(storage_pack_id);
CREATE INDEX IF NOT EXISTS idx_ape_sha256 ON asset_pack_entries(sha256);

CREATE TABLE IF NOT EXISTS pack_cache_state (
    storage_pack_id INTEGER PRIMARY KEY REFERENCES storage_packs(id) ON DELETE CASCADE,
    local_path TEXT NOT NULL,
    cached_bytes INTEGER NOT NULL,
    segment TEXT NOT NULL DEFAULT 'probation',
    state TEXT NOT NULL DEFAULT 'cached',
    access_count INTEGER NOT NULL DEFAULT 0,
    decayed_score REAL NOT NULL DEFAULT 0.0,
    distinct_assets_hit INTEGER NOT NULL DEFAULT 0,
    first_cached_at TEXT NOT NULL,
    last_accessed_at TEXT NOT NULL,
    last_verified_at TEXT,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    pin_reason TEXT
);

CREATE TABLE IF NOT EXISTS asset_access_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id TEXT NOT NULL,
    storage_pack_id INTEGER,
    project_id TEXT,
    engine_profile TEXT,
    cache_hit INTEGER NOT NULL,
    download_ms INTEGER NOT NULL DEFAULT 0,
    extract_ms INTEGER NOT NULL DEFAULT 0,
    accessed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_access_log_pack ON asset_access_log(storage_pack_id, accessed_at);
CREATE INDEX IF NOT EXISTS idx_access_log_asset ON asset_access_log(asset_id, accessed_at);
CREATE INDEX IF NOT EXISTS idx_access_log_project ON asset_access_log(project_id, accessed_at);

CREATE TABLE IF NOT EXISTS vault_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class VaultRepository:
    """Thread-safe SQLite repository with FTS5 full-text search."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def get_or_create_pack(
        self, name: str, source_path: str | None = None, source_engine: str = "generic"
    ) -> PackRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM packs WHERE name = ?", (name,)).fetchone()
            if row:
                return PackRecord(**dict(row))
            now = _now_iso()
            cur = conn.execute(
                "INSERT INTO packs (name, source_path, source_engine, created_at) VALUES (?, ?, ?, ?)",
                (name, source_path, source_engine, now),
            )
            return PackRecord(
                id=cur.lastrowid,
                name=name,
                source_path=source_path,
                source_engine=source_engine,
                created_at=now,
            )

    def list_packs(self) -> list[PackRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM packs ORDER BY name").fetchall()
            return [PackRecord(**dict(r)) for r in rows]

    def find_by_sha256(self, sha256: str) -> AssetRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT a.*, p.name AS pack_name
                FROM assets a
                JOIN packs p ON p.id = a.pack_id
                WHERE a.sha256 = ?
                LIMIT 1
                """,
                (sha256,),
            ).fetchone()
            return self._row_to_asset(row) if row else None

    def upsert_asset(self, asset: AssetRecord) -> AssetRecord:
        now = asset.created_at or _now_iso()
        bounds = asset.bounds_meters or [None, None, None]
        bx, by, bz = (bounds[0], bounds[1], bounds[2]) if len(bounds) == 3 else (None, None, None)
        tags_text = " ".join(asset.tags)
        meta_json = json.dumps(asset.metadata, ensure_ascii=False)

        with self._connect() as conn:
            pack_row = conn.execute("SELECT name FROM packs WHERE id = ?", (asset.pack_id,)).fetchone()
            pack_name = pack_row["name"] if pack_row else asset.pack_name

            conn.execute(
                """
                INSERT INTO assets (
                    id, pack_id, name, relative_path, asset_type, ext, sha256, file_size,
                    local_path, glb_path, drive_file_id, drive_glb_file_id, thumbnail_path,
                    source_unit, bounds_x, bounds_y, bounds_z, pivot, placement_type,
                    metadata_json, description, tags_text, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    relative_path = excluded.relative_path,
                    asset_type = excluded.asset_type,
                    ext = excluded.ext,
                    sha256 = excluded.sha256,
                    file_size = excluded.file_size,
                    local_path = COALESCE(excluded.local_path, assets.local_path),
                    glb_path = COALESCE(excluded.glb_path, assets.glb_path),
                    drive_file_id = COALESCE(excluded.drive_file_id, assets.drive_file_id),
                    drive_glb_file_id = COALESCE(excluded.drive_glb_file_id, assets.drive_glb_file_id),
                    thumbnail_path = COALESCE(excluded.thumbnail_path, assets.thumbnail_path),
                    source_unit = excluded.source_unit,
                    bounds_x = excluded.bounds_x,
                    bounds_y = excluded.bounds_y,
                    bounds_z = excluded.bounds_z,
                    pivot = excluded.pivot,
                    placement_type = excluded.placement_type,
                    metadata_json = excluded.metadata_json,
                    description = excluded.description,
                    tags_text = excluded.tags_text
                """,
                (
                    asset.id,
                    asset.pack_id,
                    asset.name,
                    asset.relative_path,
                    asset.asset_type,
                    asset.ext,
                    asset.sha256,
                    asset.file_size,
                    asset.local_path,
                    asset.glb_path,
                    asset.drive_file_id,
                    asset.drive_glb_file_id,
                    asset.thumbnail_path,
                    asset.source_unit,
                    bx,
                    by,
                    bz,
                    asset.pivot,
                    asset.placement_type,
                    meta_json,
                    asset.description,
                    tags_text,
                    now,
                ),
            )

            conn.execute("DELETE FROM assets_fts WHERE asset_id = ?", (asset.id,))
            conn.execute(
                """
                INSERT INTO assets_fts (asset_id, name, relative_path, description, tags_text, pack_name)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (asset.id, asset.name, asset.relative_path, asset.description, tags_text, pack_name),
            )

        asset.pack_name = pack_name
        asset.created_at = now
        return asset

    def get_asset(self, asset_id: str) -> AssetRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT a.*, p.name AS pack_name
                FROM assets a
                JOIN packs p ON p.id = a.pack_id
                WHERE a.id = ?
                """,
                (asset_id,),
            ).fetchone()
            return self._row_to_asset(row) if row else None

    def search_assets(self, query: SearchQuery) -> list[AssetRecord]:
        clauses: list[str] = []
        params: list[object] = []

        cleaned = query.query.strip()
        if cleaned:
            tokens = [t.replace('"', "") for t in cleaned.split() if t.strip()]
            fts_expr = " AND ".join(f'"{t}"*' for t in tokens)
            join_fts = "JOIN assets_fts fts ON fts.asset_id = a.id"
            clauses.append("assets_fts MATCH ?")
            params.append(fts_expr)
            order_by = "ORDER BY bm25(assets_fts), a.name"
        else:
            join_fts = ""
            order_by = "ORDER BY a.created_at DESC, a.name"

        if query.asset_type:
            clauses.append("a.asset_type = ?")
            params.append(query.asset_type)
        if query.pack_name:
            clauses.append("p.name = ?")
            params.append(query.pack_name)
        if query.ext:
            clauses.append("a.ext = ?")
            params.append(query.ext.lower().lstrip("."))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT a.*, p.name AS pack_name
            FROM assets a
            JOIN packs p ON p.id = a.pack_id
            {join_fts}
            {where_sql}
            {order_by}
            LIMIT ? OFFSET ?
        """
        params.extend([query.limit, query.offset])

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_asset(r) for r in rows]

    def upsert_texture_bundle(self, bundle: TextureBundleRecord) -> TextureBundleRecord:
        maps_json = json.dumps(bundle.maps, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO texture_bundles (pack_id, material_name, base_dir, maps_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(pack_id, material_name, base_dir) DO UPDATE SET
                    maps_json = excluded.maps_json
                """,
                (bundle.pack_id, bundle.material_name, bundle.base_dir, maps_json),
            )
            row = conn.execute(
                """
                SELECT * FROM texture_bundles
                WHERE pack_id = ? AND material_name = ? AND base_dir = ?
                """,
                (bundle.pack_id, bundle.material_name, bundle.base_dir),
            ).fetchone()
            return TextureBundleRecord(
                id=row["id"],
                pack_id=row["pack_id"],
                material_name=row["material_name"],
                base_dir=row["base_dir"],
                maps=json.loads(row["maps_json"]),
            )

    def list_texture_bundles(self, pack_id: int | None = None) -> list[TextureBundleRecord]:
        with self._connect() as conn:
            if pack_id is not None:
                rows = conn.execute(
                    "SELECT * FROM texture_bundles WHERE pack_id = ? ORDER BY material_name",
                    (pack_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM texture_bundles ORDER BY material_name").fetchall()
            return [
                TextureBundleRecord(
                    id=r["id"],
                    pack_id=r["pack_id"],
                    material_name=r["material_name"],
                    base_dir=r["base_dir"],
                    maps=json.loads(r["maps_json"]),
                )
                for r in rows
            ]

    def count_assets(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM assets").fetchone()
            return int(row["cnt"])

    def list_all_assets(self) -> list[AssetRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT a.*, p.name AS pack_name
                FROM assets a
                JOIN packs p ON p.id = a.pack_id
                ORDER BY p.name, a.relative_path, a.name
                """
            ).fetchall()
            return [self._row_to_asset(r) for r in rows]

    def find_asset_by_relative_path(self, pack_id: int, relative_path: str) -> AssetRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT a.*, p.name AS pack_name
                FROM assets a
                JOIN packs p ON p.id = a.pack_id
                WHERE a.pack_id = ? AND a.relative_path = ?
                LIMIT 1
                """,
                (pack_id, relative_path),
            ).fetchone()
            return self._row_to_asset(row) if row else None

    # ---- Storage Packs ----

    def upsert_storage_pack(self, pack: StoragePackRecord) -> StoragePackRecord:
        now = pack.created_at or _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO storage_packs (
                    pack_key, tier, format, target_bytes, actual_bytes, file_count,
                    is_oversized, sha256, drive_file_id, drive_path, source_pack_hint,
                    status, created_at, uploaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(pack_key) DO UPDATE SET
                    tier = excluded.tier,
                    format = excluded.format,
                    target_bytes = excluded.target_bytes,
                    actual_bytes = excluded.actual_bytes,
                    file_count = excluded.file_count,
                    is_oversized = excluded.is_oversized,
                    sha256 = COALESCE(excluded.sha256, storage_packs.sha256),
                    drive_file_id = COALESCE(excluded.drive_file_id, storage_packs.drive_file_id),
                    drive_path = COALESCE(excluded.drive_path, storage_packs.drive_path),
                    source_pack_hint = COALESCE(excluded.source_pack_hint, storage_packs.source_pack_hint),
                    status = excluded.status,
                    uploaded_at = COALESCE(excluded.uploaded_at, storage_packs.uploaded_at)
                """,
                (
                    pack.pack_key,
                    pack.tier,
                    pack.format,
                    pack.target_bytes,
                    pack.actual_bytes,
                    pack.file_count,
                    1 if pack.is_oversized else 0,
                    pack.sha256,
                    pack.drive_file_id,
                    pack.drive_path,
                    pack.source_pack_hint,
                    pack.status,
                    now,
                    pack.uploaded_at,
                ),
            )
            row = conn.execute(
                "SELECT * FROM storage_packs WHERE pack_key = ?", (pack.pack_key,)
            ).fetchone()
            return self._row_to_storage_pack(row)

    def get_storage_pack(self, storage_pack_id: int) -> StoragePackRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM storage_packs WHERE id = ?", (storage_pack_id,)
            ).fetchone()
            return self._row_to_storage_pack(row) if row else None

    def get_storage_pack_by_key(self, pack_key: str) -> StoragePackRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM storage_packs WHERE pack_key = ?", (pack_key,)
            ).fetchone()
            return self._row_to_storage_pack(row) if row else None

    def list_storage_packs(self, tier: str | None = None, status: str | None = None) -> list[StoragePackRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if tier:
            clauses.append("tier = ?")
            params.append(tier)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM storage_packs {where_sql} ORDER BY tier, id", params
            ).fetchall()
            return [self._row_to_storage_pack(r) for r in rows]

    def update_storage_pack_drive_info(
        self, storage_pack_id: int, drive_file_id: str, drive_path: str | None = None
    ) -> None:
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE storage_packs
                SET drive_file_id = ?, drive_path = COALESCE(?, drive_path),
                    status = 'uploaded', uploaded_at = ?
                WHERE id = ?
                """,
                (drive_file_id, drive_path, now, storage_pack_id),
            )

    def next_storage_pack_seq(self, tier: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM storage_packs WHERE tier = ?", (tier,)
            ).fetchone()
            return int(row["cnt"]) + 1

    # ---- Asset Pack Entries ----

    def upsert_asset_pack_entry(self, entry: AssetPackEntry) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO asset_pack_entries (
                    asset_id, variant, storage_pack_id, entry_path,
                    uncompressed_size, compressed_size, entry_crc32, byte_offset, sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(asset_id, variant) DO UPDATE SET
                    storage_pack_id = excluded.storage_pack_id,
                    entry_path = excluded.entry_path,
                    uncompressed_size = excluded.uncompressed_size,
                    compressed_size = excluded.compressed_size,
                    entry_crc32 = excluded.entry_crc32,
                    byte_offset = excluded.byte_offset,
                    sha256 = excluded.sha256
                """,
                (
                    entry.asset_id,
                    entry.variant,
                    entry.storage_pack_id,
                    entry.entry_path,
                    entry.uncompressed_size,
                    entry.compressed_size,
                    entry.entry_crc32,
                    entry.byte_offset,
                    entry.sha256,
                ),
            )

    def upsert_asset_pack_entries_bulk(self, entries: list[AssetPackEntry]) -> None:
        if not entries:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO asset_pack_entries (
                    asset_id, variant, storage_pack_id, entry_path,
                    uncompressed_size, compressed_size, entry_crc32, byte_offset, sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(asset_id, variant) DO UPDATE SET
                    storage_pack_id = excluded.storage_pack_id,
                    entry_path = excluded.entry_path,
                    uncompressed_size = excluded.uncompressed_size,
                    compressed_size = excluded.compressed_size,
                    entry_crc32 = excluded.entry_crc32,
                    byte_offset = excluded.byte_offset,
                    sha256 = excluded.sha256
                """,
                [
                    (
                        e.asset_id,
                        e.variant,
                        e.storage_pack_id,
                        e.entry_path,
                        e.uncompressed_size,
                        e.compressed_size,
                        e.entry_crc32,
                        e.byte_offset,
                        e.sha256,
                    )
                    for e in entries
                ],
            )

    def get_asset_pack_entry(self, asset_id: str, variant: str) -> AssetPackEntry | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM asset_pack_entries WHERE asset_id = ? AND variant = ?",
                (asset_id, variant),
            ).fetchone()
            return self._row_to_asset_pack_entry(row) if row else None

    def list_asset_pack_entries_for_pack(self, storage_pack_id: int) -> list[AssetPackEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM asset_pack_entries WHERE storage_pack_id = ? ORDER BY asset_id, variant",
                (storage_pack_id,),
            ).fetchall()
            return [self._row_to_asset_pack_entry(r) for r in rows]

    def list_packed_entry_keys(self) -> set[tuple[str, str]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT asset_id, variant FROM asset_pack_entries").fetchall()
            return {(str(r["asset_id"]), str(r["variant"])) for r in rows}

    def list_packed_entries_by_sha256(self, tier: str) -> dict[str, AssetPackEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*
                FROM asset_pack_entries e
                JOIN storage_packs sp ON sp.id = e.storage_pack_id
                WHERE sp.tier = ? AND sp.status IN ('sealed', 'uploaded')
                """,
                (tier,),
            ).fetchall()
            result: dict[str, AssetPackEntry] = {}
            for r in rows:
                entry = self._row_to_asset_pack_entry(r)
                result.setdefault(entry.sha256, entry)
            return result

    def find_packed_entry_by_sha256(self, sha256: str, tier: str) -> tuple[AssetPackEntry, StoragePackRecord] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT e.*, sp.pack_key, sp.tier, sp.format, sp.target_bytes, sp.actual_bytes,
                       sp.file_count, sp.is_oversized, sp.sha256 AS sp_sha256,
                       sp.drive_file_id, sp.drive_path, sp.source_pack_hint,
                       sp.status, sp.created_at AS sp_created_at, sp.uploaded_at
                FROM asset_pack_entries e
                JOIN storage_packs sp ON sp.id = e.storage_pack_id
                WHERE e.sha256 = ? AND sp.tier = ? AND sp.status IN ('sealed', 'uploaded')
                LIMIT 1
                """,
                (sha256, tier),
            ).fetchone()
            if not row:
                return None
            entry = self._row_to_asset_pack_entry(row)
            pack = StoragePackRecord(
                id=row["storage_pack_id"],
                pack_key=row["pack_key"],
                tier=row["tier"],
                format=row["format"],
                target_bytes=row["target_bytes"],
                actual_bytes=row["actual_bytes"],
                file_count=row["file_count"],
                is_oversized=bool(row["is_oversized"]),
                sha256=row["sp_sha256"],
                drive_file_id=row["drive_file_id"],
                drive_path=row["drive_path"],
                source_pack_hint=row["source_pack_hint"],
                status=row["status"],
                created_at=row["sp_created_at"],
                uploaded_at=row["uploaded_at"],
            )
            return entry, pack

    def count_asset_pack_entries(self, variant: str | None = None) -> int:
        with self._connect() as conn:
            if variant:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM asset_pack_entries WHERE variant = ?", (variant,)
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM asset_pack_entries").fetchone()
            return int(row["cnt"])

    def clear_storage_packs(self, tier: str | None = None) -> None:
        with self._connect() as conn:
            if tier:
                conn.execute("DELETE FROM storage_packs WHERE tier = ?", (tier,))
            else:
                conn.execute("DELETE FROM storage_packs")

    # ---- Pack Cache State ----

    def upsert_pack_cache_state(self, state: PackCacheState) -> PackCacheState:
        now = _now_iso()
        first = state.first_cached_at or now
        last = state.last_accessed_at or now
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pack_cache_state (
                    storage_pack_id, local_path, cached_bytes, segment, state,
                    access_count, decayed_score, distinct_assets_hit,
                    first_cached_at, last_accessed_at, last_verified_at,
                    is_pinned, pin_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(storage_pack_id) DO UPDATE SET
                    local_path = excluded.local_path,
                    cached_bytes = excluded.cached_bytes,
                    segment = excluded.segment,
                    state = excluded.state,
                    access_count = excluded.access_count,
                    decayed_score = excluded.decayed_score,
                    distinct_assets_hit = excluded.distinct_assets_hit,
                    last_accessed_at = excluded.last_accessed_at,
                    last_verified_at = COALESCE(excluded.last_verified_at, pack_cache_state.last_verified_at),
                    is_pinned = excluded.is_pinned,
                    pin_reason = excluded.pin_reason
                """,
                (
                    state.storage_pack_id,
                    state.local_path,
                    state.cached_bytes,
                    state.segment,
                    state.state,
                    state.access_count,
                    state.decayed_score,
                    state.distinct_assets_hit,
                    first,
                    last,
                    state.last_verified_at,
                    1 if state.is_pinned else 0,
                    state.pin_reason,
                ),
            )
            row = conn.execute(
                "SELECT * FROM pack_cache_state WHERE storage_pack_id = ?",
                (state.storage_pack_id,),
            ).fetchone()
            return self._row_to_cache_state(row)

    def get_pack_cache_state(self, storage_pack_id: int) -> PackCacheState | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pack_cache_state WHERE storage_pack_id = ?",
                (storage_pack_id,),
            ).fetchone()
            return self._row_to_cache_state(row) if row else None

    def list_pack_cache_states(self, state: str | None = None) -> list[PackCacheState]:
        with self._connect() as conn:
            if state:
                rows = conn.execute(
                    "SELECT * FROM pack_cache_state WHERE state = ? ORDER BY decayed_score DESC, last_accessed_at DESC",
                    (state,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM pack_cache_state ORDER BY decayed_score DESC, last_accessed_at DESC"
                ).fetchall()
            return [self._row_to_cache_state(r) for r in rows]

    def delete_pack_cache_state(self, storage_pack_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM pack_cache_state WHERE storage_pack_id = ?",
                (storage_pack_id,),
            )

    def set_pack_pin(self, storage_pack_id: int, pinned: bool, reason: str | None = None) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE pack_cache_state
                SET is_pinned = ?, pin_reason = ?
                WHERE storage_pack_id = ?
                """,
                (1 if pinned else 0, reason if pinned else None, storage_pack_id),
            )
            return cur.rowcount > 0

    def count_distinct_assets_hit_for_pack(self, storage_pack_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(DISTINCT asset_id) AS cnt FROM asset_access_log WHERE storage_pack_id = ?",
                (storage_pack_id,),
            ).fetchone()
            return int(row["cnt"])

    # ---- Access Logs & Metrics ----

    def record_access_log(self, log: AssetAccessLog) -> None:
        now = log.accessed_at or _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO asset_access_log (
                    asset_id, storage_pack_id, project_id, engine_profile,
                    cache_hit, download_ms, extract_ms, accessed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log.asset_id,
                    log.storage_pack_id,
                    log.project_id,
                    log.engine_profile,
                    1 if log.cache_hit else 0,
                    log.download_ms,
                    log.extract_ms,
                    now,
                ),
            )

    def get_cache_hit_stats(self) -> tuple[int, int]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN cache_hit = 1 THEN 1 ELSE 0 END), 0) AS hits,
                    COALESCE(SUM(CASE WHEN cache_hit = 0 THEN 1 ELSE 0 END), 0) AS misses
                FROM asset_access_log
                """
            ).fetchone()
            return int(row["hits"]), int(row["misses"])

    def get_asset_access_count(self, asset_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM asset_access_log WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()
            return int(row["cnt"])

    def get_top_pack_ids_by_score(self, limit: int) -> list[int]:
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT storage_pack_id, COUNT(*) AS cnt
                FROM asset_access_log
                WHERE storage_pack_id IS NOT NULL
                GROUP BY storage_pack_id
                ORDER BY cnt DESC, MAX(accessed_at) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [int(r["storage_pack_id"]) for r in rows]

    def enrich_assets_with_cache_info(self, assets: list[AssetRecord]) -> list[AssetRecord]:
        if not assets:
            return assets
        asset_ids = [a.id for a in assets]
        placeholders = ",".join("?" for _ in asset_ids)
        with self._connect() as conn:
            # Prefer glb entry for 3d assets, else orig
            rows = conn.execute(
                f"""
                SELECT e.asset_id, e.variant, e.storage_pack_id, sp.actual_bytes,
                       c.state AS cache_state, c.local_path AS cache_local_path
                FROM asset_pack_entries e
                JOIN storage_packs sp ON sp.id = e.storage_pack_id
                LEFT JOIN pack_cache_state c ON c.storage_pack_id = e.storage_pack_id
                WHERE e.asset_id IN ({placeholders})
                  AND e.variant IN ('glb', 'orig')
                """,
                asset_ids,
            ).fetchall()
            access_rows = conn.execute(
                f"""
                SELECT asset_id, COUNT(*) AS cnt
                FROM asset_access_log
                WHERE asset_id IN ({placeholders})
                GROUP BY asset_id
                """,
                asset_ids,
            ).fetchall()

        by_asset: dict[str, dict[str, sqlite3.Row]] = {}
        for r in rows:
            by_asset.setdefault(r["asset_id"], {})[r["variant"]] = r
        access_map = {r["asset_id"]: int(r["cnt"]) for r in access_rows}

        for asset in assets:
            if asset.thumbnail_path:
                asset.thumbnail_url = f"/assets/{asset.id}/thumbnail"
            asset.access_count = access_map.get(asset.id, 0)
            variants = by_asset.get(asset.id)
            if not variants:
                # Local loose file fallback
                has_local = bool(
                    (asset.glb_path and Path(asset.glb_path).exists())
                    or (asset.local_path and Path(asset.local_path).exists())
                )
                asset.is_cached = has_local
                asset.estimated_download_bytes = 0 if has_local else asset.file_size
                continue
            chosen = variants.get("glb") or variants.get("orig")
            if chosen is not None:
                asset.storage_pack_id = int(chosen["storage_pack_id"])
                asset.pack_size_bytes = int(chosen["actual_bytes"])
                is_cached = (
                    chosen["cache_state"] == "cached"
                    and bool(chosen["cache_local_path"])
                    and Path(chosen["cache_local_path"]).exists()
                )
                asset.is_cached = is_cached
                asset.estimated_download_bytes = 0 if is_cached else int(chosen["actual_bytes"])
        return assets

    # ---- Key/Value Metadata ----

    def set_kv(self, key: str, value: str) -> None:
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vault_kv (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    def get_kv(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM vault_kv WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    @staticmethod
    def _row_to_storage_pack(row: sqlite3.Row) -> StoragePackRecord:
        return StoragePackRecord(
            id=row["id"],
            pack_key=row["pack_key"],
            tier=row["tier"],
            format=row["format"],
            target_bytes=int(row["target_bytes"]),
            actual_bytes=int(row["actual_bytes"]),
            file_count=int(row["file_count"]),
            is_oversized=bool(row["is_oversized"]),
            sha256=row["sha256"],
            drive_file_id=row["drive_file_id"],
            drive_path=row["drive_path"],
            source_pack_hint=row["source_pack_hint"],
            status=row["status"],
            created_at=row["created_at"],
            uploaded_at=row["uploaded_at"],
        )

    @staticmethod
    def _row_to_asset_pack_entry(row: sqlite3.Row) -> AssetPackEntry:
        return AssetPackEntry(
            asset_id=row["asset_id"],
            variant=row["variant"],
            storage_pack_id=int(row["storage_pack_id"]),
            entry_path=row["entry_path"],
            uncompressed_size=int(row["uncompressed_size"]),
            compressed_size=int(row["compressed_size"]),
            entry_crc32=row["entry_crc32"],
            byte_offset=row["byte_offset"],
            sha256=row["sha256"],
        )

    @staticmethod
    def _row_to_cache_state(row: sqlite3.Row) -> PackCacheState:
        return PackCacheState(
            storage_pack_id=int(row["storage_pack_id"]),
            local_path=row["local_path"],
            cached_bytes=int(row["cached_bytes"]),
            segment=row["segment"],
            state=row["state"],
            access_count=int(row["access_count"]),
            decayed_score=float(row["decayed_score"]),
            distinct_assets_hit=int(row["distinct_assets_hit"]),
            first_cached_at=row["first_cached_at"],
            last_accessed_at=row["last_accessed_at"],
            last_verified_at=row["last_verified_at"],
            is_pinned=bool(row["is_pinned"]),
            pin_reason=row["pin_reason"],
        )

    @staticmethod
    def _row_to_asset(row: sqlite3.Row) -> AssetRecord:
        bounds = None
        if row["bounds_x"] is not None and row["bounds_y"] is not None and row["bounds_z"] is not None:
            bounds = [float(row["bounds_x"]), float(row["bounds_y"]), float(row["bounds_z"])]
        tags = [t for t in (row["tags_text"] or "").split() if t]
        return AssetRecord(
            id=row["id"],
            pack_id=row["pack_id"],
            pack_name=row["pack_name"],
            name=row["name"],
            relative_path=row["relative_path"],
            asset_type=row["asset_type"],
            ext=row["ext"],
            sha256=row["sha256"],
            file_size=row["file_size"],
            local_path=row["local_path"],
            glb_path=row["glb_path"],
            drive_file_id=row["drive_file_id"],
            drive_glb_file_id=row["drive_glb_file_id"],
            thumbnail_path=row["thumbnail_path"],
            source_unit=row["source_unit"],
            bounds_meters=bounds,
            pivot=row["pivot"],
            placement_type=row["placement_type"],
            metadata=json.loads(row["metadata_json"] or "{}"),
            description=row["description"] or "",
            tags=tags,
            created_at=row["created_at"],
        )
