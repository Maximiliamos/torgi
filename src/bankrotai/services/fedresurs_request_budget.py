"""One public-catalogue request budget across API/search/ingestion workers."""
from __future__ import annotations

import math
import os
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache

from redis import Redis
from redis.exceptions import RedisError

_LOCK = threading.Lock()
_NEXT_AT = 0.0
KEY = "bankrotai:fedresurs:public-request-slot:v1"


def retry_after_seconds(value: str | None, *, now: datetime | None = None, reference_date: str | None = None) -> int | None:
    """Normalize RFC Retry-After delta-seconds or HTTP-date without retrying."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 128:
        return None
    if raw.isascii() and raw.isdecimal():
        seconds = int(raw)
    else:
        try:
            target = parsedate_to_datetime(raw)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            current = now or datetime.now(timezone.utc)
            if current.tzinfo is None:
                current = current.replace(tzinfo=timezone.utc)
            if reference_date and len(reference_date) <= 128:
                try:
                    server = parsedate_to_datetime(reference_date)
                    if server.tzinfo is None:
                        server = server.replace(tzinfo=timezone.utc)
                    # A fast local clock must not shorten the provider's hold.
                    current = min(current, server)
                except (ValueError, TypeError, OverflowError):
                    pass
            seconds = max(0, math.ceil((target - current).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            return None
    return seconds if seconds <= 2**31 - 1 else None


@lru_cache(maxsize=2)
def _redis_client(url: str) -> Redis:
    return Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)


def wait_for_request(interval: float, *, deadline: float | None = None) -> None:
    """Reserve a start slot; coordination failures must not unleash requests.

    Production workers share Redis. A single-process installation without a
    configured Redis URL shares a lock. This budget is not provider permission.
    """
    if not math.isfinite(interval) or interval < 0:
        raise ValueError("Invalid Fedresurs request interval")
    if interval == 0:  # Deterministic fake-transport tests.
        return
    until = min(deadline, time.monotonic() + 30) if deadline is not None else time.monotonic() + 30
    url = os.environ.get("REDIS_URL")
    if url:
        try:
            client = _redis_client(url)
            while time.monotonic() < until:
                if client.set(KEY, "reserved", nx=True, px=max(1, math.ceil(interval * 1000))):
                    return
                time.sleep(min(.1, max(0, until - time.monotonic())))
        except RedisError:
            raise RuntimeError("Fedresurs shared request budget unavailable; no request sent") from None
        raise RuntimeError("Fedresurs request budget deadline exceeded; no request sent")
    global _NEXT_AT
    with _LOCK:
        now = time.monotonic()
        start = max(now, _NEXT_AT)
        if start >= until:
            raise RuntimeError("Fedresurs request budget deadline exceeded; no request sent")
        _NEXT_AT = start + interval
    if start > now:
        time.sleep(start - now)
