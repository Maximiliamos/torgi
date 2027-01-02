"""Read-only deployment gate executed inside the existing Home worker via stdin."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import time
from typing import Any, Callable

from sqlalchemy import select

from bankrotai.db import AppSetting, LotSyncRun, LotSyncSourceRun, SessionLocal, utc_now
from bankrotai.services.source_resilience import source_global_network_blocks

MAX_WAIT_SECONDS = 1500
POLL_SECONDS = 10
# Normal durable worker lease is ten minutes, renewed every 200 seconds.
MAX_HEARTBEAT_AGE_SECONDS = 400
TERMINAL = frozenset({"success", "partial", "failed", "skipped", "cancelled", "canceled"})


class GuardBlocked(RuntimeError):
    """Deployment cannot prove the original durable job is safely terminal."""


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _stamp(value: datetime | None) -> str | None:
    return str(value) if value else None


def _active_payload(session, active) -> list[dict[str, Any]]:
    payload = []
    for run in active:
        sources = list(session.scalars(select(LotSyncSourceRun)
                       .where(LotSyncSourceRun.sync_run_id == run.id).order_by(LotSyncSourceRun.id)))
        payload.append({
            "run_id": run.id, "trigger_type": run.trigger_type, "status": run.status,
            "started_at": _stamp(run.started_at), "heartbeat_at": _stamp(run.heartbeat_at),
            "lease_expires_at": _stamp(run.lease_expires_at),
            "sources": [{
                "source_system": row.source_system, "status": row.status,
                "complete_source_run": row.complete_source_run, "pages_scanned": row.pages_scanned,
                "items_seen": row.items_seen, "items_inserted": row.items_inserted,
                "items_updated": row.items_updated, "items_unchanged": row.items_unchanged,
                "items_failed": row.items_failed, "progress_at": _stamp(row.progress_at),
                **{key: (row.checkpoint_json or {}).get(key) for key in (
                    "pages_per_second", "rows_per_second", "catalogue_candidates",
                    "catalogue_observations", "property_hint_candidates", "verified_property_lots",
                    "details_rejected", "detail_rejection_reasons", "detail_attempts",
                    "detail_skipped_unchanged", "detail_cache_hit_rate", "retry_count", "eta_seconds",
                )},
            } for row in sources],
        })
    return payload


def _waitable(session, run, now: datetime) -> None:
    if run.status != "running" or not run.started_at or not run.heartbeat_at or not run.lease_expires_at or not run.lease_owner:
        raise GuardBlocked("Running lease and heartbeat not proven; do not repair or replace worker")
    now = _naive_utc(now)
    heartbeat = _naive_utc(run.heartbeat_at)
    if (_naive_utc(run.started_at) > heartbeat or not 0 <= (now - heartbeat).total_seconds() <= MAX_HEARTBEAT_AGE_SECONDS
            or _naive_utc(run.lease_expires_at) <= now):
        raise GuardBlocked("Stale, expired or invalid durable heartbeat/lease; do not repair")
    _wait_controls(session, run.trigger_type)


def _wait_controls(session, trigger_type: str) -> None:
    holds = {"catalogue_paused"}
    # A discovery-only hold deliberately permits an exact-card date wave.
    if trigger_type != "auction_dates":
        holds.add("catalogue_discovery_paused")
    settings = session.scalars(select(AppSetting).where(AppSetting.key.in_(holds))).all()
    if any(str(row.value).strip().casefold() in {"1", "true", "yes", "on"} for row in settings):
        raise GuardBlocked("Explicit hold prevents waiting for this durable run")
    if source_global_network_blocks(session):
        raise GuardBlocked("Global source network circuit is open; do not wait or replace")


def wait_for_idle(
    session_factory: Callable = SessionLocal,
    *,
    wait_seconds: int = 0,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = utc_now,
    emit: Callable[[str], None] = print,
) -> None:
    """Wait for one initial live run only, or fail closed (no writes or cancellation)."""
    if not 0 <= wait_seconds <= MAX_WAIT_SECONDS:
        raise ValueError(f"Wait bound must be 0..{MAX_WAIT_SECONDS} seconds")
    deadline = monotonic() + wait_seconds
    initial_id = None
    initial_created_at = None
    while True:
        with session_factory() as session:
            active = list(session.scalars(select(LotSyncRun).where(LotSyncRun.status.in_(("queued", "running")))))
            if active and (initial_id is None or any(run.id != initial_id for run in active)):
                emit("ACTIVE_NATIONWIDE_INGESTION=" + json.dumps(_active_payload(session, active), ensure_ascii=False))
            if initial_id is not None:
                # A different new run, even one that became terminal between polls,
                # is not the original authorized wait window. Journal-only skips are not runs.
                # Chrome batches are committed atomically, never own a global
                # lease and cannot be seen until their source result is durable.
                # Match the exact terminal pair, not general manual imports.
                committed_batch = select(LotSyncSourceRun.id).where(
                    LotSyncSourceRun.sync_run_id == LotSyncRun.id,
                    LotSyncSourceRun.source_system == "fedresurs.ru",
                    LotSyncSourceRun.status == "partial",
                    LotSyncSourceRun.finished_at.is_not(None),
                    LotSyncRun.triggered_by == "fedresurs_chrome",
                    LotSyncRun.trigger_type == "manual_chrome",
                    LotSyncRun.status == "partial",
                    LotSyncRun.finished_at.is_not(None),
                    LotSyncRun.lease_owner.is_(None),
                    LotSyncRun.lease_expires_at.is_(None),
                ).exists()
                newer = session.scalar(select(LotSyncRun.id).where(
                    LotSyncRun.created_at >= initial_created_at,
                    LotSyncRun.id != initial_id,
                    LotSyncRun.trigger_type != "scheduled_pause",
                    ~committed_batch,
                ).limit(1))
                if newer is not None:
                    raise GuardBlocked("A different durable run appeared; do not wait for another job")
            if not active:
                if initial_id is not None:
                    original = session.get(LotSyncRun, initial_id)
                    if original is None or original.status not in TERMINAL or original.finished_at is None:
                        raise GuardBlocked("Original durable run has no explicit terminal receipt")
                    if monotonic() > deadline:
                        raise GuardBlocked("Terminal receipt observed after deployment deadline")
                    _wait_controls(session, original.trigger_type)
                emit("NATIONWIDE_INGESTION_IDLE")
                return
            if wait_seconds == 0:
                raise GuardBlocked("Active nationwide ingestion; refuse worker replacement")
            if len(active) != 1 or (initial_id is not None and active[0].id != initial_id):
                raise GuardBlocked("Different or multiple durable runs; refuse worker replacement")
            if initial_id is None:
                initial_id = active[0].id
                initial_created_at = active[0].created_at
                emit(f"Waiting for original durable run {initial_id}, at most {wait_seconds}s")
            _waitable(session, active[0], now())
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise GuardBlocked("Original durable run did not become terminal before deployment deadline")
        sleep(min(POLL_SECONDS, remaining))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait-seconds", type=int, default=0)
    args = parser.parse_args()
    try:
        wait_for_idle(wait_seconds=args.wait_seconds)
    except GuardBlocked as exc:
        print(f"HOME_DEPLOY_GUARD_BLOCKED={exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
