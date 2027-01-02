from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.core import utc_now
from bankrotai.db import BackgroundTaskState, LotSyncRun, MapDataset
from bankrotai.services.geo_backfill import geocoding_progress
from bankrotai.services.ingestion import default_source_specs
from bankrotai.services.quality import list_source_health
from bankrotai.services.source_resilience import source_global_network_state


_GEO_STALL_AFTER = timedelta(hours=24)
_CRITICAL_SOURCE_ERROR_CATEGORIES = {"database_integrity", "database_lock_contention", "internal_error"}


def _utc_naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.replace(tzinfo=None)


def _age_seconds(now: datetime, value: datetime | None) -> int | None:
    normalized = _utc_naive(value)
    normalized_now = _utc_naive(now)
    if normalized is None or normalized_now is None:
        return None
    return max(0, int((normalized_now - normalized).total_seconds()))


def build_phase3_health(
    session: Session,
    *,
    now: datetime | None = None,
    expected_sources: set[str] | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, *, severity: str = "critical", **details: Any) -> None:
        checks.append({"name": name, "ok": bool(ok), "severity": severity, **details})

    current_maps = session.scalars(
        select(MapDataset).where(MapDataset.is_current.is_(True))
    ).all()
    current = current_maps[0] if len(current_maps) == 1 else None
    add(
        "map-current-dataset",
        current is not None and current.status == "ready" and current.published_at is not None,
        current_count=len(current_maps),
        version=current.version if current is not None else None,
        status=current.status if current is not None else None,
        published_at=current.published_at if current is not None else None,
    )

    latest_failed_map = session.scalar(
        select(MapDataset)
        .where(MapDataset.status == "failed")
        .order_by(MapDataset.created_at.desc(), MapDataset.id.desc())
        .limit(1)
    )
    failed_created_at = _utc_naive(latest_failed_map.created_at) if latest_failed_map is not None else None
    current_published_at = _utc_naive(current.published_at) if current is not None else None
    failed_after_current = bool(
        failed_created_at is not None
        and current_published_at is not None
        and failed_created_at > current_published_at
    )
    add(
        "map-publication-last-attempt",
        not failed_after_current,
        failed_version=latest_failed_map.version if failed_after_current else None,
        failed_at=latest_failed_map.created_at if failed_after_current else None,
    )

    active_sync = session.scalar(
        select(LotSyncRun)
        .where(LotSyncRun.status.in_(("queued", "running")))
        .order_by(LotSyncRun.created_at.desc())
        .limit(1)
    )
    lease_expires_at = _utc_naive(active_sync.lease_expires_at) if active_sync is not None else None
    normalized_now = _utc_naive(now)
    lease_expired = bool(
        lease_expires_at is not None
        and normalized_now is not None
        and lease_expires_at < normalized_now
    )
    add(
        "source-sync-lease",
        not lease_expired,
        run_id=active_sync.id if active_sync is not None else None,
        status=active_sync.status if active_sync is not None else None,
        lease_expires_at=active_sync.lease_expires_at if active_sync is not None else None,
    )

    latest_scheduled = session.scalar(
        select(LotSyncRun)
        .where(LotSyncRun.trigger_type.in_(("scheduled_fast", "scheduled_full", "scheduled_incr", "scheduled_pause")))
        .order_by(LotSyncRun.created_at.desc())
        .limit(1)
    )
    scheduled_result = (
        dict(latest_scheduled.result_json or {})
        if latest_scheduled is not None
        else {}
    )
    scheduled_checkpoint = (
        dict(latest_scheduled.checkpoint_json or {})
        if latest_scheduled is not None
        else {}
    )
    preflight = scheduled_result.get("preflight") or scheduled_checkpoint.get("preflight") or {}
    failed_preflight_sources = list(preflight.get("failed_sources") or []) if isinstance(preflight, dict) else []
    missing_required_sources = list(
        scheduled_result.get("missing_sources")
        or scheduled_checkpoint.get("missing_sources")
        or []
    )
    scheduled_status = latest_scheduled.status if latest_scheduled is not None else None
    scheduled_reason = (
        scheduled_result.get("reason")
        or scheduled_checkpoint.get("skip_reason")
        if latest_scheduled is not None
        else None
    )
    add(
        "scheduled-refresh-last-attempt",
        latest_scheduled is not None and scheduled_status not in {"failed", "skipped"},
        severity="warning",
        run_id=latest_scheduled.id if latest_scheduled is not None else None,
        trigger_type=latest_scheduled.trigger_type if latest_scheduled is not None else None,
        status=scheduled_status,
        created_at=latest_scheduled.created_at if latest_scheduled is not None else None,
        started_at=latest_scheduled.started_at if latest_scheduled is not None else None,
        finished_at=latest_scheduled.finished_at if latest_scheduled is not None else None,
        reason=scheduled_reason,
        failed_preflight_sources=failed_preflight_sources,
        missing_required_sources=missing_required_sources,
    )

    all_sources = list_source_health(session, now=now)
    configured_sources = expected_sources or {spec.source_id for spec in default_source_specs()}
    source_by_name = {source.source_system: source for source in all_sources}
    actual_sources = set(source_by_name)
    missing_sources = sorted(configured_sources - actual_sources)
    legacy_sources = sorted(actual_sources - configured_sources)
    sources = [
        source_by_name[name]
        for name in sorted(configured_sources)
        if name in source_by_name
    ]
    add(
        "source-health-present",
        bool(sources) and not missing_sources,
        source_count=len(sources),
        configured_source_count=len(configured_sources),
        missing_sources=missing_sources,
        legacy_source_count=len(legacy_sources),
        legacy_sources=legacy_sources,
    )
    # Availability must not depend on freshness: full reconciliation is
    # precisely the operation that refreshes stale source data. Requiring a
    # fresh source here creates a circular release gate after any long pause.
    # Keep current failures and open circuits unavailable, while allowing a
    # stale latest-successful source to be refreshed.
    operational_sources = [
        source
        for source in sources
        if source.circuit_state == "closed"
        and (
            source.freshness_status == "running"
            or (
                source.status in {"healthy", "partial"}
                and source.last_success_at is not None
            )
        )
    ]
    source_network = source_global_network_state(session, now=now)
    add(
        "source-global-network",
        not bool(source_network.get("circuit_open")),
        severity="warning",
        circuit_open=bool(source_network.get("circuit_open")),
        circuit_open_until=source_network.get("circuit_open_until"),
        degraded_sources=source_network.get("degraded_sources") or [],
        network_fingerprints=source_network.get("network_fingerprints") or [],
    )
    add(
        "source-data-availability",
        not sources or bool(operational_sources),
        configured_source_count=len(sources),
        operational_source_count=len(operational_sources),
        operational_sources=[source.source_system for source in operational_sources],
    )
    for source in sources:
        freshness_severity = (
            "critical"
            if source.last_error_category in _CRITICAL_SOURCE_ERROR_CATEGORIES
            else "warning"
        )
        add(
            f"source-freshness:{source.source_system}",
            source.freshness_status in {"fresh", "running"},
            severity=freshness_severity,
            status=source.status,
            freshness_status=source.freshness_status,
            freshness_age_seconds=source.freshness_age_seconds,
            last_success_at=source.last_success_at,
            last_error_category=source.last_error_category,
            circuit_state=source.circuit_state,
            circuit_open_until=source.circuit_open_until,
            next_retry_at=source.next_retry_at,
        )
        add(
            f"source-circuit:{source.source_system}",
            source.circuit_state == "closed",
            severity="warning",
            circuit_state=source.circuit_state,
            circuit_open_until=source.circuit_open_until,
            next_retry_at=source.next_retry_at,
            last_error_category=source.last_error_category,
            consecutive_operational_failures=source.consecutive_operational_failures,
            last_probe_at=source.last_probe_at,
            last_probe_success_at=source.last_probe_success_at,
        )
        add(
            f"source-coverage:{source.source_system}",
            source.coverage_status == "fresh",
            severity="warning",
            coverage_status=source.coverage_status,
            complete_snapshot_age_seconds=source.complete_snapshot_age_seconds,
            last_complete_success_at=source.last_complete_success_at,
        )

    geo = geocoding_progress(session)
    latest_geo = session.scalar(
        select(BackgroundTaskState)
        .where(
            BackgroundTaskState.task_type == "geocoding",
            BackgroundTaskState.status == "completed",
        )
        .order_by(BackgroundTaskState.finished_at.desc(), BackgroundTaskState.id.desc())
        .limit(1)
    )
    latest_geo_age = _age_seconds(now, latest_geo.finished_at if latest_geo is not None else None)
    actionable = int(geo.get("actionable_remaining") or 0)
    paused = bool(geo.get("paused"))
    geo_recent = latest_geo_age is not None and latest_geo_age <= int(_GEO_STALL_AFTER.total_seconds())
    add(
        "geo-backlog-liveness",
        actionable == 0 or paused or geo_recent,
        actionable_remaining=actionable,
        paused=paused,
        latest_completed_batch_at=latest_geo.finished_at if latest_geo is not None else None,
        latest_completed_batch_age_seconds=latest_geo_age,
        percent=geo.get("percent"),
    )
    network = geo.get("network") or {}
    external = network.get("external") or {}
    add(
        "geo-external-network",
        not bool(external.get("circuit_open")),
        severity="warning",
        circuit_open=bool(external.get("circuit_open")),
        circuit_open_until=external.get("circuit_open_until"),
        degraded_providers=external.get("degraded_providers") or [],
    )

    critical_failures = [
        check for check in checks if not check["ok"] and check["severity"] == "critical"
    ]
    warnings = [
        check for check in checks if not check["ok"] and check["severity"] == "warning"
    ]
    checked_at = _utc_naive(now)
    if checked_at is None:
        raise RuntimeError("Production health clock is unavailable")
    return {
        "checked_at": checked_at.isoformat() + "Z",
        "healthy": not critical_failures,
        "critical_failure_count": len(critical_failures),
        "warning_count": len(warnings),
        "checks": checks,
        "summary": {
            "map_version": current.version if current is not None else None,
            "source_count": len(sources),
            "legacy_source_count": len(legacy_sources),
            "source_global_network_degraded": bool(source_network.get("circuit_open")),
            "source_global_network_degraded_sources": source_network.get("degraded_sources") or [],
            "scheduled_run_id": latest_scheduled.id if latest_scheduled is not None else None,
            "scheduled_run_status": scheduled_status,
            "scheduled_run_reason": scheduled_reason,
            "scheduled_preflight_failed_sources": failed_preflight_sources,
            "scheduled_missing_required_sources": missing_required_sources,
            "geo_percent": geo.get("percent"),
            "geo_classified_percent": geo.get("classified_percent"),
            "geo_actionable_remaining": actionable,
            "geo_deferred_no_match": geo.get("deferred_no_match"),
            "geo_deferred_validation": geo.get("deferred_validation"),
            "geo_network_wait": geo.get("network_wait"),
            "geo_external_network_degraded": bool(external.get("circuit_open")),
        },
    }
