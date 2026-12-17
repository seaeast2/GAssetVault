"""SQLite + FTS5 repository for GAssetVault."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from gasset_vault.db.models import AssetRecord, PackRecord, SearchQuery, TextureBundleRecord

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
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class VaultRepository:
    """Thread-safe SQLite repository with FTS5 full-text search."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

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
