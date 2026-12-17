"""Configuration management for GAssetVault."""

from __future__ import annotations

import os
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_data_dir() -> Path:
    env_dir = os.environ.get("GASSET_VAULT_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".gasset_vault").resolve()


class VaultConfig(BaseSettings):
    """Application settings loaded from environment variables or defaults."""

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

    @property
    def db_path(self) -> Path:
        return self.data_dir / "vault.db"

    @property
    def vault_dir(self) -> Path:
        return self.data_dir / "vault"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def thumbnails_dir(self) -> Path:
        return self.data_dir / "thumbnails"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.thumbnails_dir.mkdir(parents=True, exist_ok=True)
