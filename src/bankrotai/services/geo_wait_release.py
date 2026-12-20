"""Release future retries without keeping a database transaction during Redis IO."""
from __future__ import annotations

from datetime import timezone
import json
from typing import Any

from sqlalchemy import select, tuple_, update

from bankrotai.db import GeoFailure as Failure
from bankrotai.services.geo_resilience import is_operational_category, last_available_success


def _failed_providers(attempts):
    if not isinstance(attempts, list):
        return ()
    return tuple(dict.fromkeys(
        str(item.get("provider") or item["source"])
        for item in attempts
        if isinstance(item, dict) and (item.get("provider") or item.get("source"))
        and (item.get("operational") or is_operational_category(item.get("reason")))
    ))


def encode_operational_failure(payload: dict[str, Any]) -> str:
    """Keep the backoff count and failing providers even when a trace is huge."""
    def encode(data: dict[str, Any]) -> str:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    message = encode(payload)
    if len(message) <= 2000:
        return message
    compact: dict[str, dict[str, Any]] = {}
    for item in payload.get("attempts", []):
        if not isinstance(item, dict) or not (
            item.get("operational") or is_operational_category(item.get("reason"))
        ):
            continue
        provider = item.get("provider") or item.get("source")
        if isinstance(provider, str):
            compact.setdefault(provider[:48], {
                "source": provider[:48], "reason": str(item.get("reason") or "")[:40], "operational": True,
            })
        if len(compact) >= 12:
            break
    attempts = list(compact.values())
    abbreviated = {
        "classification": "operational",
        "meta": payload.get("meta"),
        "error": "Operational geocoding dependency degraded",
        "attempts": attempts,
    }
    message = encode(abbreviated)
    while len(message) > 2000 and attempts:
        attempts.pop()
        message = encode(abbreviated)
    return message


def release_waits(scope, now):
    future = (Failure.status == "network_wait", Failure.next_retry_at > now)
    with scope() as db:
        rows = db.execute(select(Failure.id, Failure.last_failed_at, Failure.next_retry_at, Failure.error_message)
                          .where(*future, Failure.last_failed_at < now)).all()
    successes = {}
    ready = []
    for row in rows:
        try:
            payload = json.loads(row.error_message or "")
        except (ValueError, TypeError):
            # Legacy truncated diagnostics still get their normal due retry.
            continue
        if not isinstance(payload, dict):
            continue
        failed_at = (row.last_failed_at if row.last_failed_at.tzinfo else
                     row.last_failed_at.replace(tzinfo=timezone.utc)).timestamp()
        for provider in _failed_providers(payload.get("attempts")):
            if provider not in successes:
                successes[provider] = last_available_success(provider)
            success = successes[provider]
            if success and success > failed_at:
                ready.append((row.id, row.last_failed_at, row.next_retry_at))
                break
    released = 0
    if ready:
        with scope() as db:
            for start in range(0, len(ready), 250):
                # Compare the exact read generation, not merely probe start:
                # a newer failure/retry schedule needs its own recovery proof.
                result = db.execute(update(Failure).where(*future, tuple_(
                    Failure.id, Failure.last_failed_at, Failure.next_retry_at,
                ).in_(ready[start:start + 250])).values(next_retry_at=now)
                    .execution_options(synchronize_session=False))
                released += result.rowcount
    return released
