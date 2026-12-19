import sqlite3
from pathlib import Path

import pytest

from gasset_vault.config import VaultConfig
from gasset_vault.db.repository import VaultRepository
from gasset_vault.index_sync import pull_index, vault_session
from gasset_vault.pack.extractor import compute_sha256
from gasset_vault.sync_service import sync_push_vault


@pytest.fixture
def consumer(tmp_path):
    share = tmp_path / "NAS 공유"
    producer = VaultConfig(data_dir=tmp_path / "publisher", storage_backend="local", local_storage_path=share)
    origin = VaultRepository(producer.db_path)
    origin.get_or_create_pack("Remote")
    sync_push_vault(producer, origin)
    cfg = VaultConfig(data_dir=tmp_path / "consumer", storage_backend="local", local_storage_path=share)
    VaultRepository(cfg.db_path).get_or_create_pack("Original")
    return cfg


def test_exclusive_restore_and_backup(consumer):
    with vault_session(consumer), vault_session(consumer):
        with pytest.raises(RuntimeError, match="busy"):
            pull_index(consumer)
    with vault_session(consumer, exclusive=True):
        with pytest.raises(RuntimeError, match="busy"):
            with vault_session(consumer):
                pytest.fail("shared access during pull")
    backup = pull_index(consumer)
    assert VaultRepository(backup).list_packs()[0].name == "Original"
    assert VaultRepository(consumer.db_path).list_packs()[0].name == "Remote"


@pytest.mark.parametrize("failure", ["checksum", "sqlite", "missing", "wrong_schema"])
def test_failed_pull_preserves_database(consumer, failure):
    before = compute_sha256(consumer.db_path)
    db = consumer.local_storage_path / "index/vault.db"
    if failure == "missing":
        db.unlink()
    else:
        db.write_bytes(b"" if failure == "wrong_schema" else b"invalid")
        if failure != "checksum":
            db.with_suffix(".db.sha256").write_text(compute_sha256(db))
    with pytest.raises((ValueError, sqlite3.DatabaseError, FileNotFoundError)):
        pull_index(consumer)
    assert compute_sha256(consumer.db_path) == before
    assert not list(consumer.data_dir.glob("*.bak"))


def test_desktop_reuses_only_matching_server(consumer, monkeypatch):
    import httpx
    from gasset_vault import tray

    opened = []
    monkeypatch.setattr(tray, "_is_port_in_use", lambda *_: True)
    monkeypatch.setattr(tray.webbrowser, "open", opened.append)
    payload = {}
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        200, json=payload, request=httpx.Request("GET", url)))
    with pytest.raises(RuntimeError, match="Port"):
        tray.run_desktop(consumer)
    payload.update(status="ok", db_path=str(consumer.db_path))
    assert tray.run_desktop(consumer) == 0
    assert opened == [f"http://{consumer.host}:{consumer.port}"]
