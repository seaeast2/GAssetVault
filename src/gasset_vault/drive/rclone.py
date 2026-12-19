"""rclone-backed Google Drive client for fast Storage Pack upload/download and ID sync."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from gasset_vault.config import VaultConfig


def find_rclone_executable(configured_path: str | None = None) -> str:
    if configured_path:
        return configured_path
    found = shutil.which("rclone")
    if found:
        return found
    for cand in [
        Path(r"D:\Program Files\rclone\rclone.exe"),
        Path(r"C:\Program Files\rclone\rclone.exe"),
        Path.home() / "rclone" / "rclone.exe",
    ]:
        if cand.exists():
            return str(cand)
    # Try refreshing PATH on Windows from Registry (handles recently installed tools)
    if os.name == "nt":
        try:
            import winreg

            parts: list[str] = []
            for root, subkey in [
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                (winreg.HKEY_CURRENT_USER, r"Environment"),
            ]:
                with winreg.OpenKey(root, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "Path")
                    parts.append(str(val))
            combined = ";".join(parts)
            found = shutil.which("rclone", path=combined)
            if found:
                return found
        except Exception:
            pass
    raise FileNotFoundError(
        "rclone executable not found. Install rclone or set GASSET_VAULT_RCLONE_PATH."
    )


class RcloneDriveClient:
    """Google Drive client wrapping rclone CLI for bulk pack sync and On-Demand downloads."""

    def __init__(self, config: VaultConfig) -> None:
        self.config = config
        self.exe = find_rclone_executable(config.rclone_path)
        self.remote = config.rclone_remote.rstrip("/")

    def _run(self, args: list[str], timeout: int = 1800) -> subprocess.CompletedProcess[str]:
        cmd = [self.exe, *args]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(
                f"rclone command failed (rc={proc.returncode}): {' '.join(args)}\n{proc.stderr.strip()}"
            )
        return proc

    def upload_file(self, local_path: Path, name: str | None = None, parent_id: str | None = None) -> str:
        rel_dest = name or local_path.name
        remote_target = f"{self.remote}/{rel_dest.lstrip('/')}"
        self._run(["copyto", str(local_path), remote_target, "--drive-chunk-size", "32M"])
        return self.get_file_id(rel_dest) or rel_dest

    def download_file(self, remote_ref: str, dest_path: Path) -> Path:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        # remote_ref can be a relative remote path (e.g. "packs/runtime/sp_....zip") or a Drive file_id
        if "/" in remote_ref or remote_ref.endswith(".zip") or remote_ref.endswith(".db"):
            src = f"{self.remote}/{remote_ref.lstrip('/')}"
            self._run(["copyto", src, str(dest_path), "--drive-chunk-size", "32M"])
        else:
            # Download by Drive file_id using rclone backend copyid
            remote_name = self.remote.split(":", 1)[0] + ":"
            self._run(["backend", "copyid", remote_name, remote_ref, str(dest_path)])
        return dest_path

    def copy_directory(
        self,
        local_dir: Path,
        remote_subdir: str = "",
        transfers: int = 8,
        checkers: int = 16,
    ) -> None:
        dest = f"{self.remote}/{remote_subdir.strip('/')}" if remote_subdir.strip("/") else self.remote
        self._run(
            [
                "copy",
                str(local_dir),
                dest,
                "--transfers",
                str(transfers),
                "--checkers",
                str(checkers),
                "--drive-chunk-size",
                "32M",
            ],
            timeout=3600,
        )

    def lsjson(self, remote_subdir: str = "", recursive: bool = True) -> list[dict[str, Any]]:
        target = f"{self.remote}/{remote_subdir.strip('/')}" if remote_subdir.strip("/") else self.remote
        args = ["lsjson", target, "--files-only"]
        if recursive:
            args.append("--recursive")
        proc = self._run(args, timeout=300)
        return json.loads(proc.stdout or "[]")

    def get_file_id(self, rel_path: str) -> str | None:
        try:
            items = self.lsjson(rel_path, recursive=False)
            if items and items[0].get("ID"):
                return str(items[0]["ID"])
        except Exception:
            pass
        return None
