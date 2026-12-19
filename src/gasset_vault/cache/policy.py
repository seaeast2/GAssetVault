"""Cache scoring and eviction policies (LRU, LFU, Weighted SLRU with exponential decay)."""

from __future__ import annotations

import math
from datetime import datetime, timezone

from gasset_vault.db.models import PackCacheState


def _parse_iso(ts: str | None, fallback: datetime) -> datetime:
    if not ts:
        return fallback
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return fallback


def compute_decayed_frequency(
    prev_decayed: float,
    prev_accessed_at: str | None,
    now: datetime,
    half_life_days: float = 14.0,
) -> float:
    """Apply exponential time decay to the accumulated hit count and add 1.0 for the new hit."""
    if half_life_days <= 0:
        return prev_decayed + 1.0
    prev_dt = _parse_iso(prev_accessed_at, now)
    delta_days = max((now - prev_dt).total_seconds() / 86400.0, 0.0)
    lam = math.log(2.0) / half_life_days
    return prev_decayed * math.exp(-lam * delta_days) + 1.0


def compute_eviction_score(
    state: PackCacheState,
    now: datetime,
    half_life_days: float = 14.0,
    weight_frequency: float = 0.6,
    weight_distinct: float = 0.4,
) -> float:
    """Weighted Frequency-Recency Hybrid score; lower scores are evicted first."""
    last_dt = _parse_iso(state.last_accessed_at, now)
    delta_days = max((now - last_dt).total_seconds() / 86400.0, 0.0)
    decay = 1.0 if half_life_days <= 0 else math.exp(-(math.log(2.0) / half_life_days) * delta_days)
    freq_term = weight_frequency * math.log1p(max(state.decayed_score, 0.0))
    distinct_term = weight_distinct * math.log1p(max(state.distinct_assets_hit, 0))
    return (freq_term + distinct_term) * decay


def should_promote_to_protected(access_count: int, distinct_assets_hit: int) -> bool:
    """Promote from probation to protected after repeated hits or multi-asset use."""
    return access_count >= 2 or distinct_assets_hit >= 2


def select_eviction_victims(
    states: list[PackCacheState],
    *,
    policy: str = "weighted_slru",
    max_packs: int = 25,
    min_packs: int = 20,
    max_bytes: int = 3 * 1024 * 1024 * 1024,
    probation_ratio: float = 0.4,
    in_flight_ids: set[int] | None = None,
    extra_bytes_needed: int = 0,
    now: datetime | None = None,
    half_life_days: float = 14.0,
    weight_frequency: float = 0.6,
    weight_distinct: float = 0.4,
) -> list[PackCacheState]:
    """Select ordered eviction victims while respecting pinned and in-flight packs."""
    now_dt = now or datetime.now(timezone.utc)
    locked = in_flight_ids or set()
    active = [s for s in states if s.state == "cached"]
    total_count = len(active)
    total_bytes = sum(s.cached_bytes for s in active)

    over_count = total_count > max_packs
    over_bytes = (total_bytes + extra_bytes_needed) > max_bytes
    if not over_count and not over_bytes:
        return []

    target_count = min(min_packs, max_packs) if over_count else total_count
    target_bytes = int(max_bytes * 0.90) if over_bytes else max_bytes

    eligible = [s for s in active if not s.is_pinned and s.storage_pack_id not in locked]
    if not eligible:
        return []

    def sort_key(s: PackCacheState) -> tuple[int, float, str]:
        if policy == "lru":
            return (0, _parse_iso(s.last_accessed_at, now_dt).timestamp(), s.last_accessed_at or "")
        if policy == "lfu":
            return (0, float(s.access_count), s.last_accessed_at or "")
        # weighted_slru: evict probation segment first, then lowest decayed score
        seg_rank = 0 if s.segment == "probation" else 1
        score = compute_eviction_score(
            s,
            now=now_dt,
            half_life_days=half_life_days,
            weight_frequency=weight_frequency,
            weight_distinct=weight_distinct,
        )
        return (seg_rank, score, s.last_accessed_at or "")

    ordered = sorted(eligible, key=sort_key)

    # Also keep protected segment bounded when over probation ratio? (Only evict as needed for budget.)
    victims: list[PackCacheState] = []
    rem_count = total_count
    rem_bytes = total_bytes + extra_bytes_needed
    for cand in ordered:
        if rem_count <= target_count and rem_bytes <= target_bytes:
            break
        victims.append(cand)
        rem_count -= 1
        rem_bytes -= cand.cached_bytes

    return victims
