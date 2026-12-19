"""Pydantic models for database records and queries."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field

StoragePackTier = Literal["runtime", "source", "thumbnails", "mixed"]
StoragePackStatus = Literal["building", "sealed", "uploaded", "deprecated"]
AssetVariant = Literal["glb", "orig", "thumbnail"]
CacheSegment = Literal["probation", "protected"]
CacheState = Literal["downloading", "cached", "evicting", "corrupt"]


class PackRecord(BaseModel):
    id: int | None = None
    name: str
    source_path: str | None = None
    source_engine: str = "generic"
    created_at: str | None = None


class AssetRecord(BaseModel):
    id: str
    pack_id: int
    pack_name: str = ""
    name: str
    relative_path: str
    asset_type: str  # "3d", "texture", "audio", "other"
    ext: str
    sha256: str
    file_size: int
    local_path: str | None = None
    glb_path: str | None = None
    drive_file_id: str | None = None
    drive_glb_file_id: str | None = None
    thumbnail_path: str | None = None
    source_unit: str = "m"
    bounds_meters: list[float] | None = None  # [width, height, depth]
    pivot: str = "bottom_center"
    placement_type: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    created_at: str | None = None
    # Optional cache/pack enrichment fields populated on search/details queries
    thumbnail_url: str | None = None
    storage_pack_id: int | None = None
    pack_size_bytes: int | None = None
    is_cached: bool | None = None
    estimated_download_bytes: int | None = None
    access_count: int = 0


class TextureBundleRecord(BaseModel):
    id: int | None = None
    pack_id: int
    material_name: str
    base_dir: str
    maps: dict[str, str] = Field(default_factory=dict)


class StoragePackRecord(BaseModel):
    id: int | None = None
    pack_key: str
    tier: StoragePackTier
    format: str = "zip"
    target_bytes: int
    actual_bytes: int = 0
    file_count: int = 0
    is_oversized: bool = False
    sha256: str | None = None
    drive_file_id: str | None = None
    drive_path: str | None = None
    source_pack_hint: str | None = None
    status: StoragePackStatus = "building"
    created_at: str | None = None
    uploaded_at: str | None = None


class AssetPackEntry(BaseModel):
    asset_id: str
    variant: AssetVariant
    storage_pack_id: int
    entry_path: str
    uncompressed_size: int
    compressed_size: int = 0
    entry_crc32: int | None = None
    byte_offset: int | None = None
    sha256: str


class PackCacheState(BaseModel):
    storage_pack_id: int
    local_path: str
    cached_bytes: int
    segment: CacheSegment = "probation"
    state: CacheState = "cached"
    access_count: int = 0
    decayed_score: float = 0.0
    distinct_assets_hit: int = 0
    first_cached_at: str | None = None
    last_accessed_at: str | None = None
    last_verified_at: str | None = None
    is_pinned: bool = False
    pin_reason: str | None = None


class AssetAccessLog(BaseModel):
    id: int | None = None
    asset_id: str
    storage_pack_id: int | None = None
    project_id: str | None = None
    engine_profile: str | None = None
    cache_hit: bool = False
    download_ms: int = 0
    extract_ms: int = 0
    accessed_at: str | None = None


class SearchQuery(BaseModel):
    query: str = ""
    asset_type: str | None = None
    pack_name: str | None = None
    ext: str | None = None
    limit: int = Field(default=20, ge=1, le=200)
    offset: int = Field(default=0, ge=0)
