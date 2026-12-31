"""Bounded, exact-generation deferral for confirmed circuit-only GEO waits."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
from typing import Any, Callable

from sqlalchemy import exists, select, update

from bankrotai.db import GeoFailure, ProcessedLot
from bankrotai.services.geo_resilience import (
    EXTERNAL_PROVIDERS, LOCAL_PROVIDERS, is_operational_category, provider_circuit_deadline, retry_delay_seconds,
)
from bankrotai.services.geographic_source_identity import geographic_source_identity_condition
from bankrotai.services.map_lifecycle import active_map_condition


def _epoch(now: datetime) -> float:
    return (now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)).timestamp()


def _exact_deadline(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value) and value > 0:
        return float(value)
    return None


def circuit_failure_policy(payload: dict[str, Any], reason: str, previous_attempts: int,
                           now: datetime, input_hash: str | None) -> tuple[dict[str, Any], float]:
    """A circuit-only refusal is a skipped attempt, not a network failure."""
    attempts = payload.get("attempts")
    blocked = [item for item in attempts if isinstance(item, dict) and item.get("reason") == "circuit_open"] if isinstance(attempts, list) else []
    operational = [item for item in attempts if isinstance(item, dict) and (
        item.get("operational") or is_operational_category(item.get("reason"))
    )] if isinstance(attempts, list) else []
    if not blocked or len(blocked) != len(operational):
        count = previous_attempts + 1
        return {"operational_attempt_count": count}, retry_delay_seconds(reason, count) or 900
    meta: dict[str, Any] = {"operational_attempt_count": previous_attempts}
    # A healthy alternative already returned a definitive rejection for
    # this exact query. Delay a repeat only until the blocked alternative
    # can reopen, never when a different provider fault is still unresolved.
    if not isinstance(attempts, list) or not all(isinstance(item, dict) and (
        item.get("reason") in {"circuit_open", "no_coordinates", "low_confidence", "approximate_provider_point"}
        or str(item.get("reason") or "").endswith("_mismatch")
    ) for item in attempts):
        return meta, 60
    # Persist complete, pre-compaction proof; old or mixed traces cannot
    # authorize a future whole-lot skip. Missing deadlines use normal short
    # retry because their provider's recovery time is unknown.
    meta["circuit_only"] = True
    providers = {str(item.get("provider") or item.get("source") or "") for item in blocked}
    if input_hash and providers and providers <= EXTERNAL_PROVIDERS | LOCAL_PROVIDERS:
        meta["circuit_providers"] = sorted(providers)
        meta["input_hash"] = input_hash
    deadlines = [_exact_deadline(item.get("retry_at")) for item in blocked]
    seconds = min((value - _epoch(now) if value is not None else 60) for value in deadlines)
    return meta, max(60, min(86400, seconds))


def _defer_circuit_waits(session_factory: Callable[[], Any], now: datetime, limit: int,
                         lot_ids: tuple[int, ...] = ()) -> set[int]:
    """Avoid submitting unchanged work until one skipped provider can reopen.

    Read a bounded, oldest-first set once, check Redis outside the DB transaction,
    then compare the exact persisted failure generation and GEO input before moving
    its due time. Do not change failure counters, status or last-failed ordering.
    """
    due = (GeoFailure.status == "network_wait", GeoFailure.next_retry_at <= now)
    scoped = (
        ProcessedLot.current_geo_lat.is_(None), ProcessedLot.current_geo_lon.is_(None),
        ProcessedLot.geo_input_hash.is_not(None), ProcessedLot.duplicate_of_id.is_(None),
        active_map_condition(), geographic_source_identity_condition(),
    )
    with session_factory() as session:
        rows = session.execute(select(
            GeoFailure.id, GeoFailure.lot_id, GeoFailure.last_failed_at, GeoFailure.next_retry_at,
            GeoFailure.error_message, ProcessedLot.geo_input_hash,
        ).join(ProcessedLot, ProcessedLot.id == GeoFailure.lot_id).where(
            *due, *scoped, GeoFailure.error_message.contains('"circuit_only":true'),
            *((GeoFailure.lot_id.in_(lot_ids),) if lot_ids else ()),
        ).order_by(GeoFailure.last_failed_at, GeoFailure.id).limit(max(1, min(limit, 1000)))).all()

    deadlines: dict[str, float | None] = {}
    deferred = []
    for row in rows:
        try:
            meta = json.loads(row.error_message)["meta"]
            providers = meta.get("circuit_providers")
        except (KeyError, AttributeError, TypeError, ValueError):
            continue
        if (meta.get("circuit_only") is not True or meta.get("input_hash") != row.geo_input_hash
                or not isinstance(providers, list) or not providers
                or not all(isinstance(p, str) and p in EXTERNAL_PROVIDERS | LOCAL_PROVIDERS for p in providers)):
            continue
        for provider in providers:
            if provider not in deadlines:
                deadlines[provider] = _exact_deadline(provider_circuit_deadline(
                    provider, external=provider in EXTERNAL_PROVIDERS,
                ))
        blocked = [deadlines[p] for p in providers]
        if any(value is None or value <= _epoch(now) for value in blocked):
            continue
        until = min(value for value in blocked if value is not None)
        deferred.append((row, now + timedelta(seconds=max(60, min(86400, until - _epoch(now))))))

    if not deferred:
        return set()
    changed: set[int] = set()
    with session_factory() as session:
        for row, deadline in deferred:
            result = session.execute(update(GeoFailure).where(
                *due, GeoFailure.id == row.id, GeoFailure.last_failed_at == row.last_failed_at,
                GeoFailure.next_retry_at == row.next_retry_at, GeoFailure.error_message == row.error_message,
                exists().where(ProcessedLot.id == row.lot_id, ProcessedLot.geo_input_hash == row.geo_input_hash, *scoped),
            ).values(next_retry_at=deadline).execution_options(synchronize_session=False))
            if (result.rowcount or 0) > 0:
                changed.add(row.lot_id)
        session.commit()
    return changed


def defer_due_circuit_waits(session_factory: Callable[[], Any], now: datetime, limit: int) -> int:
    return len(_defer_circuit_waits(session_factory, now, limit))


def defer_selected_circuit_waits(session_factory: Callable[[], Any], now: datetime,
                                 lot_ids: list[int]) -> set[int]:
    """Recheck only selected network-lane IDs after the initial bounded preflight.

    The preflight can defer its entire window while the due queue extends past
    it, or a provider can open between preflight and selection. Compare the
    same immutable failure generation and input hash, and return only IDs
    actually deferred. Never suppress changed/unknown/reopened provider routes.
    """
    selected = tuple(dict.fromkeys(lot_ids))
    if not selected:
        return set()
    if len(selected) > 1000:
        raise ValueError("Selected GEO circuit recheck requires a bounded batch")
    return _defer_circuit_waits(session_factory, now, len(selected), selected)
