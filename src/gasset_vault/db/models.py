"""Pydantic models for database records and queries."""

from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field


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


class TextureBundleRecord(BaseModel):
    id: int | None = None
    pack_id: int
    material_name: str
    base_dir: str
    maps: dict[str, str] = Field(default_factory=dict)


class SearchQuery(BaseModel):
    query: str = ""
    asset_type: str | None = None
    pack_name: str | None = None
    ext: str | None = None
    limit: int = Field(default=20, ge=1, le=200)
    offset: int = Field(default=0, ge=0)
