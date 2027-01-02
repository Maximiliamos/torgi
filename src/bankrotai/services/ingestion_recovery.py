"""Reconcile abandoned source progress in the replacement run transaction."""
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from bankrotai.db import LotSyncRun, LotSyncSourceRun


def fail_expired_runs(session: Session, now: datetime) -> None:
    expired = "Synchronization lease expired before a new run was created"
    session.execute(
        update(LotSyncRun)
        .where(
            LotSyncRun.status.in_(("queued", "running")),
            LotSyncRun.lease_expires_at.is_(None) | (LotSyncRun.lease_expires_at <= now),
        )
        .values(
            status="failed",
            finished_at=now,
            error_message=expired,
        )
    )
    # Older workers closed only the parent. Recover their dangling checkpoints
    # too, retaining the original failure timestamp and all completed sources.
    failed = select(LotSyncRun.id).where(
        LotSyncRun.status == "failed", LotSyncRun.error_message == expired,
        LotSyncRun.finished_at.is_not(None),
    )
    finished = select(LotSyncRun.finished_at).where(
        LotSyncRun.id == LotSyncSourceRun.sync_run_id,
    ).scalar_subquery()
    session.execute(
        update(LotSyncSourceRun)
        .where(
            LotSyncSourceRun.sync_run_id.in_(failed),
            LotSyncSourceRun.status.in_(("queued", "running")),
        )
        .values(
            status="failed",
            complete_source_run=False,
            finished_at=finished,
            error_message="Parent synchronization lease expired before source completion",
        )
    )

def finalize_atomic_fedresurs_partial(
    session: Session, run_id: str, payload: dict[str, Any], now: datetime,
) -> None:
    """Finish only an existing atomic, ownerless manual partial import; never commit."""
    run = session.get(LotSyncRun, run_id)
    sources = payload.get("sources")
    if (
        run is None or run.triggered_by != "fedresurs_chrome"
        or run.trigger_type != "manual_chrome" or run.status != "partial"
        or run.total_sources != 1 or run.lease_owner is not None
        or run.lease_expires_at is not None or run.finished_at is not None
        or payload.get("status") != "partial" or not isinstance(sources, list)
        or len(sources) != 1 or sources[0].get("source_system") != "fedresurs.ru"
        or sources[0].get("status") != "partial" or sources[0].get("complete_source_run") is not False
    ):
        raise RuntimeError("Invalid atomic partial import terminal transition")
    run.finished_at = now
    run.heartbeat_at = now
    run.result_json = payload
    session.flush()
