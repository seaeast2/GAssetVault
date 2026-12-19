"""Configuration management for GAssetVault with settings.json persistence."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

StorageBackend = Literal["local", "rclone", "api"]

PERSISTABLE_FIELDS: tuple[str, ...] = (
    "host",
    "port",
    "blender_path",
    "unreal_editor_cmd",
    "google_credentials_path",
    "google_drive_root_folder_id",
    "pack_target_bytes",
    "pack_hard_max_bytes",
    "pack_tier_mode",
    "cache_max_packs",
    "cache_min_packs",
    "cache_max_bytes",
    "cache_policy",
    "cache_half_life_days",
    "extracted_cache_max_bytes",
    "min_free_disk_bytes",
    "prefetch_top_k",
    "storage_backend",
    "drive_backend",
    "local_storage_path",
    "rclone_remote",
    "rclone_path",
)


def _default_data_dir() -> Path:
    env_dir = os.environ.get("GASSET_VAULT_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".gasset_vault").resolve()


class VaultConfig(BaseSettings):
    """Application settings loaded from environment variables, settings.json, or defaults."""

    model_config = SettingsConfigDict(
        env_prefix="GASSET_VAULT_",
        env_file=".env",
        extra="ignore",
    )

    data_dir: Path = Field(default_factory=_default_data_dir)
    host: str = "127.0.0.1"
    port: int = 7878
    blender_path: str | None = None
    unreal_editor_cmd: str | None = None
    google_credentials_path: Path | None = None
    google_token_path: Path | None = None
    google_drive_root_folder_id: str | None = None

    # Storage Pack settings (~100 MiB immutable volumes)
    pack_target_bytes: int = 100 * 1024 * 1024
    pack_hard_max_bytes: int = 120 * 1024 * 1024
    pack_tier_mode: Literal["split", "mixed"] = "split"

    # Local pack cache settings (keep ~20-30 packs locally)
    cache_max_packs: int = 25
    cache_min_packs: int = 20
    cache_max_bytes: int = 3 * 1024 * 1024 * 1024  # 3 GiB
    cache_policy: Literal["weighted_slru", "lru", "lfu"] = "weighted_slru"
    cache_half_life_days: float = 14.0
    cache_probation_ratio: float = 0.4
    cache_weight_frequency: float = 0.6
    cache_weight_distinct: float = 0.4
    extracted_cache_max_bytes: int = 512 * 1024 * 1024  # 512 MiB
    min_free_disk_bytes: int = 5 * 1024 * 1024 * 1024  # 5 GiB
    prefetch_top_k: int = 0

    # Storage backend settings (local HDD/NAS, rclone, or Google Drive OAuth API)
    storage_backend: StorageBackend | None = None
    drive_backend: Literal["api", "rclone"] = "rclone"
    local_storage_path: Path | None = None
    rclone_remote: str = "gdrive:GAssetVault"
    rclone_path: str | None = None

    @property
    def effective_storage_backend(self) -> StorageBackend:
        if self.storage_backend is not None:
            return self.storage_backend
        return self.drive_backend

    @property
    def db_path(self) -> Path:
        return self.data_dir / "vault.db"

    @property
    def settings_path(self) -> Path:
        return self.data_dir / "settings.json"

    @property
    def vault_dir(self) -> Path:
        return self.data_dir / "vault"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def packed_dir(self) -> Path:
        return self.data_dir / "packed"

    @property
    def pack_cache_dir(self) -> Path:
        return self.cache_dir / "packs"

    @property
    def extracted_cache_dir(self) -> Path:
        return self.cache_dir / "extracted"

    @property
    def thumbnails_dir(self) -> Path:
        return self.data_dir / "thumbnails"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.packed_dir.mkdir(parents=True, exist_ok=True)
        self.pack_cache_dir.mkdir(parents=True, exist_ok=True)
        (self.pack_cache_dir / ".downloading").mkdir(parents=True, exist_ok=True)
        self.extracted_cache_dir.mkdir(parents=True, exist_ok=True)
        self.thumbnails_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def load_with_settings(cls, data_dir: Path | None = None) -> "VaultConfig":
        """Load config with precedence: explicit env vars > settings.json > .env/defaults."""
        base = cls(data_dir=data_dir) if data_dir is not None else cls()
        if not base.settings_path.exists():
            return base
        try:
            saved = json.loads(base.settings_path.read_text(encoding="utf-8"))
        except Exception:
            return base
        if not isinstance(saved, dict):
            return base

        merged: dict[str, Any] = {}
        for field_name in PERSISTABLE_FIELDS:
            if field_name not in saved:
                continue
            env_name = f"GASSET_VAULT_{field_name.upper()}"
            if env_name in os.environ:
                # Explicit environment variable wins over settings.json
                continue
            merged[field_name] = saved[field_name]

        if not merged:
            return base
        current = base.model_dump()
        current.update(merged)
        return cls.model_validate(current)

    def save_settings(self, updates: dict[str, Any]) -> Path:
        """Validate and persist editable settings into <data_dir>/settings.json."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        existing: dict[str, Any] = {}
        if self.settings_path.exists():
            try:
                raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    existing = raw
            except Exception:
                existing = {}

        filtered = {k: v for k, v in updates.items() if k in PERSISTABLE_FIELDS}
        # Normalize empty strings for optional path/string fields
        for k in (
            "blender_path",
            "unreal_editor_cmd",
            "google_credentials_path",
            "google_drive_root_folder_id",
            "local_storage_path",
            "rclone_path",
        ):
            if k in filtered and filtered[k] == "":
                filtered[k] = None

        # Keep drive_backend coherent when storage_backend switches to rclone/api
        if filtered.get("storage_backend") in ("rclone", "api"):
            filtered["drive_backend"] = filtered["storage_backend"]

        candidate = self.model_dump()
        candidate.update(filtered)
        validated = VaultConfig.model_validate(candidate)

        for field_name in PERSISTABLE_FIELDS:
            if field_name in filtered:
                val = getattr(validated, field_name)
                existing[field_name] = str(val) if isinstance(val, Path) else val
                setattr(self, field_name, val)

        tmp_path = self.settings_path.with_name(f".settings.{os.getpid()}.tmp")
        tmp_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, self.settings_path)
        return self.settings_path

    def public_dict(self) -> dict[str, Any]:
        """Serialize non-sensitive configuration for the Settings UI API."""
        return {
            "data_dir": str(self.data_dir),
            "settings_path": str(self.settings_path),
            "host": self.host,
            "port": self.port,
            "storage_backend": self.effective_storage_backend,
            "local_storage_path": str(self.local_storage_path) if self.local_storage_path else "",
            "rclone_remote": self.rclone_remote,
            "rclone_path": self.rclone_path or "",
            "google_credentials_configured": bool(
                self.google_credentials_path and self.google_credentials_path.exists()
            ),
            "google_credentials_path": str(self.google_credentials_path) if self.google_credentials_path else "",
            "google_drive_root_folder_id": self.google_drive_root_folder_id or "",
            "blender_path": self.blender_path or "",
            "unreal_editor_cmd": self.unreal_editor_cmd or "",
            "pack_target_bytes": self.pack_target_bytes,
            "pack_hard_max_bytes": self.pack_hard_max_bytes,
            "pack_tier_mode": self.pack_tier_mode,
            "cache_max_packs": self.cache_max_packs,
            "cache_min_packs": self.cache_min_packs,
            "cache_max_bytes": self.cache_max_bytes,
            "cache_policy": self.cache_policy,
            "cache_half_life_days": self.cache_half_life_days,
            "extracted_cache_max_bytes": self.extracted_cache_max_bytes,
            "min_free_disk_bytes": self.min_free_disk_bytes,
            "prefetch_top_k": self.prefetch_top_k,
        }
