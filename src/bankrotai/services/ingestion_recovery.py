"""Reconcile abandoned source progress in the replacement run transaction."""
from datetime import datetime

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
