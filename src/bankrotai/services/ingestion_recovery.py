"""Reconcile abandoned source progress in the replacement run transaction."""
from datetime import datetime

from sqlalchemy import update
from sqlalchemy.orm import Session

from bankrotai.db import LotSyncRun, LotSyncSourceRun


def fail_expired_runs(session: Session, now: datetime) -> None:
    abandoned = session.scalars(
        update(LotSyncRun)
        .where(
            LotSyncRun.status.in_(("queued", "running")),
            LotSyncRun.lease_expires_at.is_(None) | (LotSyncRun.lease_expires_at <= now),
        )
        .values(
            status="failed",
            finished_at=now,
            error_message="Synchronization lease expired before a new run was created",
        )
        .returning(LotSyncRun.id)
    ).all()
    if abandoned:
        session.execute(
            update(LotSyncSourceRun)
            .where(
                LotSyncSourceRun.sync_run_id.in_(abandoned),
                LotSyncSourceRun.status.in_(("queued", "running")),
            )
            .values(
                status="failed",
                complete_source_run=False,
                finished_at=now,
                error_message="Parent synchronization lease expired before source completion",
            )
        )
