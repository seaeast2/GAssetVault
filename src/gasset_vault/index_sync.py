"""Publish consistent SQLite snapshots and restore verified indexes offline."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from gasset_vault.config import VaultConfig
from gasset_vault.drive.local import LocalStorageClient
from gasset_vault.drive.rclone import RcloneDriveClient
from gasset_vault.pack.extractor import compute_sha256


@contextmanager
def vault_session(cfg: VaultConfig, *, exclusive: bool = False):
    # Keep a shared lock across short-lived repository connections. SQLite
    # provides shared/exclusive file locking on both Windows and POSIX.
    with closing(sqlite3.connect(cfg.data_dir / ".session.db", timeout=0)) as guard:
        try:
            guard.execute("BEGIN EXCLUSIVE" if exclusive else "BEGIN")
            guard.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.OperationalError as exc:
            raise RuntimeError("Vault busy. Stop serve, tray, MCP and other CLI processes first.") from exc
        yield


def _copy_database(source: Path, target: Path) -> None:
    def check_lock(status, remaining, total):
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise RuntimeError("Database is busy")

    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(target, timeout=0)) as dst:
            # SQLite rolls back the destination transaction on failure.
            src.backup(dst, progress=check_lock)


def publish_index(cfg: VaultConfig, client, folder: str | None = None) -> None:
    with TemporaryDirectory(dir=cfg.data_dir) as tmp:
        snapshot = Path(tmp) / "vault.db"
        _copy_database(cfg.db_path, snapshot)
        digest = snapshot.with_suffix(".db.sha256")
        digest.write_text(compute_sha256(snapshot), encoding="ascii")
        for path in (snapshot, digest):
            if folder is None:
                client.upload_file(path, name=f"index/{path.name}")
            else:
                client.upload_file(path, name=path.name, parent_id=folder)


def pull_index(cfg: VaultConfig) -> Path | None:
    if cfg.effective_storage_backend == "local":
        if not cfg.local_storage_path:
            raise ValueError("local_storage_path is not configured.")
        client = LocalStorageClient(cfg.local_storage_path)
    elif cfg.effective_storage_backend == "rclone":
        client = RcloneDriveClient(cfg)
    else:
        raise ValueError("pull-index requires local or rclone storage. OAuth alone is unsupported.")

    with vault_session(cfg, exclusive=True), TemporaryDirectory(dir=cfg.data_dir) as tmp:
        snapshot = Path(tmp) / "vault.db"
        digest = Path(tmp) / "vault.db.sha256"
        client.download_file("index/vault.db.sha256", digest)
        client.download_file("index/vault.db", snapshot)
        if compute_sha256(snapshot) != digest.read_text("ascii").strip():
            raise ValueError("Index checksum mismatch")
        with closing(sqlite3.connect(snapshot)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Invalid SQLite index")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Broken foreign keys")
            # Never reuse absolute paths or cache eviction targets from another PC.
            db.execute("DELETE FROM pack_cache_state")
            db.execute("UPDATE packs SET source_path=NULL")
            db.execute("UPDATE assets SET local_path=NULL, glb_path=NULL, thumbnail_path=NULL")
            db.execute("SELECT pack_key FROM storage_packs LIMIT 0")
            db.execute("SELECT asset_id FROM asset_pack_entries LIMIT 0")
            db.execute("SELECT asset_id FROM assets_fts LIMIT 0")
            db.commit()

        backup = None
        if cfg.db_path.exists():
            backup = cfg.data_dir / f"vault-{uuid4().hex}.db.bak"
            _copy_database(cfg.db_path, backup)
        _copy_database(snapshot, cfg.db_path)
        return backup
