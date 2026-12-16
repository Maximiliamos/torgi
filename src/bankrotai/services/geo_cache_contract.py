"""Contract for reusable coordinate observations, separate from retry strategy."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

CACHE_CONTRACT = "exact-input-v2"


def utc_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def cache_observed_at(payload: Any, *, now: datetime, expires_at: datetime) -> datetime | None:
    """Reject legacy and malformed entries; TTL is not an observation timestamp."""
    if not isinstance(payload, dict) or payload.get("cache_contract") != CACHE_CONTRACT:
        return None
    try:
        stamp = datetime.fromisoformat(payload["observed_at"].replace("Z", "+00:00"))
    except (KeyError, AttributeError, TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        return None
    stamp = utc_datetime(stamp)
    now, expires = utc_datetime(now), utc_datetime(expires_at)
    return stamp if stamp <= now < expires else None
