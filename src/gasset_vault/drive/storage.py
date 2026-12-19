"""Google Drive API client with Exponential Backoff and On-Demand local cache resolver."""

from __future__ import annotations

import io
import random
import time
from pathlib import Path
from typing import Any, Callable, Protocol, TypeVar

from gasset_vault.config import VaultConfig
from gasset_vault.db.models import AssetRecord

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]
T = TypeVar("T")


class DriveClientProtocol(Protocol):
    def upload_file(self, local_path: Path, name: str, parent_id: str | None = None) -> str: ...
    def download_file(self, file_id: str, dest_path: Path) -> Path: ...


def retry_with_backoff(
    fn: Callable[[], T],
    max_retries: int = 5,
    base_delay: float = 1.0,
    max_delay: float = 60.0,
) -> T:
    """Retry Google Drive API calls on 403/429/5xx using Exponential Backoff + Jitter."""
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            retryable = status in (403, 429, 500, 502, 503, 504)
            if not retryable or attempt >= max_retries:
                raise
            delay = min(base_delay * (2**attempt) + random.uniform(0.0, 0.5), max_delay)
            time.sleep(delay)
    raise RuntimeError("Unreachable retry loop exit")


class DriveStorage:
    """Wrapper around Google Drive API v3 for On-Demand asset and Storage Pack sync."""

    def __init__(self, config: VaultConfig) -> None:
        self.config = config
        self._service: Any | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.config.google_credentials_path and self.config.google_credentials_path.exists())

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service

        if not self.is_configured:
            raise RuntimeError(
                "Google Drive credentials are not configured. "
                "Set GASSET_VAULT_GOOGLE_CREDENTIALS_PATH to your OAuth client secrets JSON."
            )

        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        token_path = self.config.google_token_path or (self.config.data_dir / "google_token.json")
        creds: Credentials | None = None

        if token_path.exists():
            creds = Credentials.from_authorized_user_file(str(token_path), DRIVE_SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    str(self.config.google_credentials_path), DRIVE_SCOPES
                )
                creds = flow.run_local_server(port=0)
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(creds.to_json(), encoding="utf-8")

        self._service = build("drive", "v3", credentials=creds)
        return self._service

    def ensure_folder(self, name: str, parent_id: str | None = None) -> str:
        service = self._get_service()
        parent = parent_id or self.config.google_drive_root_folder_id
        q = f"name = '{name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        if parent:
            q += f" and '{parent}' in parents"
        res = retry_with_backoff(
            lambda: service.files().list(q=q, fields="files(id, name)", pageSize=1).execute()
        )
        files = res.get("files", [])
        if files:
            return str(files[0]["id"])

        metadata: dict[str, Any] = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
        }
        if parent:
            metadata["parents"] = [parent]
        created = retry_with_backoff(
            lambda: service.files().create(body=metadata, fields="id").execute()
        )
        return str(created["id"])

    def upload_file(self, local_path: Path, name: str | None = None, parent_id: str | None = None) -> str:
        from googleapiclient.http import MediaFileUpload

        service = self._get_service()
        metadata: dict[str, Any] = {"name": name or local_path.name}
        parent = parent_id or self.config.google_drive_root_folder_id
        if parent:
            metadata["parents"] = [parent]

        media = MediaFileUpload(
            str(local_path),
            resumable=True,
            chunksize=32 * 1024 * 1024,
        )
        created = retry_with_backoff(
            lambda: service.files().create(body=metadata, media_body=media, fields="id").execute()
        )
        return str(created["id"])

    def download_file(self, file_id: str, dest_path: Path) -> Path:
        from googleapiclient.http import MediaIoBaseDownload

        service = self._get_service()
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        request = service.files().get_media(fileId=file_id)
        with io.FileIO(str(dest_path), "wb") as fh:
            downloader = MediaIoBaseDownload(fh, request, chunksize=32 * 1024 * 1024)
            done = False
            while not done:
                _, done = retry_with_backoff(downloader.next_chunk)
        return dest_path


def resolve_asset_file(
    asset: AssetRecord,
    config: VaultConfig,
    prefer_glb: bool = True,
    drive_client: DriveClientProtocol | None = None,
) -> Path:
    """Resolve an asset's local file path, downloading On-Demand from Google Drive if needed."""
    local_candidates = (
        [asset.glb_path, asset.local_path] if prefer_glb else [asset.local_path, asset.glb_path]
    )
    for raw in local_candidates:
        if raw:
            p = Path(raw)
            if p.exists():
                return p

    drive_candidates = (
        [
            (asset.drive_glb_file_id, config.cache_dir / "drive" / f"{asset.id}.glb"),
            (asset.drive_file_id, config.cache_dir / "drive" / f"{asset.id}.{asset.ext}"),
        ]
        if prefer_glb
        else [
            (asset.drive_file_id, config.cache_dir / "drive" / f"{asset.id}.{asset.ext}"),
            (asset.drive_glb_file_id, config.cache_dir / "drive" / f"{asset.id}.glb"),
        ]
    )
    for file_id, cached_path in drive_candidates:
        if not file_id:
            continue
        if cached_path.exists():
            return cached_path
        client = drive_client or DriveStorage(config)
        return client.download_file(file_id, cached_path)

    raise FileNotFoundError(f"Asset '{asset.id}' ({asset.name}) has no local file or Drive file_id.")
