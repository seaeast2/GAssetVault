"""Local HDD / NAS folder backend implementing the same interface as Google Drive clients."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any


class LocalStorageClient:
    """Stores ~100 MiB Storage Packs and index/vault.db on a local HDD, external drive, or NAS share."""

    def __init__(self, base_path: Path | str) -> None:
        self.base_path = Path(base_path).expanduser().resolve()

    def _safe_target(self, rel_path: str) -> Path:
        cleaned = rel_path.removeprefix("local:").replace("\\", "/").lstrip("/")
        if not cleaned or ".." in Path(cleaned).parts:
            raise ValueError(f"Invalid relative storage path: {rel_path}")
        target = (self.base_path / cleaned).resolve()
        if not str(target).startswith(str(self.base_path)):
            raise ValueError(f"Storage path escapes root directory: {rel_path}")
        return target

    def upload_file(self, local_path: Path, name: str | None = None, parent_id: str | None = None) -> str:
        rel_name = name or local_path.name
        if parent_id:
            rel_name = f"{parent_id.strip('/')}/{rel_name.lstrip('/')}"
        dest = self._safe_target(rel_name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
        try:
            shutil.copy2(local_path, tmp)
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        rel_posix = dest.relative_to(self.base_path).as_posix()
        return f"local:{rel_posix}"

    def download_file(self, remote_ref: str, dest_path: Path) -> Path:
        src = self._safe_target(remote_ref)
        if not src.exists():
            raise FileNotFoundError(f"File not found in local storage backend: {src}")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest_path.with_name(f".{dest_path.name}.{os.getpid()}.tmp")
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, dest_path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return dest_path

    def copy_directory(self, local_dir: Path, remote_subdir: str = "") -> int:
        count = 0
        for item in sorted(local_dir.glob("*.zip")):
            rel = f"{remote_subdir.strip('/')}/{item.name}" if remote_subdir.strip("/") else item.name
            self.upload_file(item, name=rel)
            count += 1
        return count

    def health_check(self) -> dict[str, Any]:
        try:
            self.base_path.mkdir(parents=True, exist_ok=True)
            probe = self.base_path / f".gasset_vault_probe_{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            usage = shutil.disk_usage(self.base_path)
            return {
                "ok": True,
                "backend": "local",
                "path": str(self.base_path),
                "free_bytes": usage.free,
                "total_bytes": usage.total,
                "message": "로컬 저장소 연결 및 쓰기 테스트 성공",
            }
        except Exception as exc:
            return {
                "ok": False,
                "backend": "local",
                "path": str(self.base_path),
                "message": str(exc),
            }
