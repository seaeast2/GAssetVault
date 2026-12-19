"""Local Storage Pack cache management and eviction policies."""

from gasset_vault.cache.manager import (
    CacheResolveResult,
    ExtractedFileResult,
    InsufficientCacheSpaceError,
    PackCacheManager,
)
from gasset_vault.cache.policy import (
    compute_decayed_frequency,
    compute_eviction_score,
    select_eviction_victims,
    should_promote_to_protected,
)

__all__ = [
    "CacheResolveResult",
    "ExtractedFileResult",
    "InsufficientCacheSpaceError",
    "PackCacheManager",
    "compute_decayed_frequency",
    "compute_eviction_score",
    "select_eviction_victims",
    "should_promote_to_protected",
]
