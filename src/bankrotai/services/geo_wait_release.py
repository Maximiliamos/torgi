"""Release future retries without keeping a database transaction during Redis IO."""
from __future__ import annotations

from datetime import timezone
import json

from sqlalchemy import select, update

from bankrotai.db import GeoFailure as Failure
from bankrotai.services.geo_resilience import last_available_success


def release_waits(scope, now):
    future = (Failure.status == "network_wait", Failure.next_retry_at > now)
    with scope() as db:
        rows = db.execute(select(Failure.id, Failure.last_failed_at, Failure.error_message)
                          .where(*future)).all()
    successes = {}
    ready = []
    for row in rows:
        try:
            payload = json.loads(row.error_message or "")
        except (ValueError, TypeError):
            continue
        attempts = payload.get("attempts") if isinstance(payload, dict) else None
        if not isinstance(attempts, list):
            continue
        provider = next((str(item.get("provider") or item["source"]) for item in reversed(attempts)
                         if isinstance(item, dict) and item.get("operational") and item.get("source")), None)
        if not provider:
            continue
        if provider not in successes:
            successes[provider] = last_available_success(provider)
        success = successes[provider]
        if success and success > row.last_failed_at.replace(tzinfo=timezone.utc).timestamp():
            ready.append(row.id)
    released = 0
    if ready:
        with scope() as db:
            for start in range(0, len(ready), 500):
                # A failure recorded during this probe needs its own later success.
                result = db.execute(update(Failure).where(*future, Failure.last_failed_at < now,
                                    Failure.id.in_(ready[start:start + 500])).values(next_retry_at=now))
                released += result.rowcount
    return released
