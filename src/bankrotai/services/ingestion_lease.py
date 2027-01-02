"""Owner-checked ingestion lease transitions and bounded lock-timeout handling."""
from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from bankrotai.db import LotSyncRun
from bankrotai.services.database_contention import is_database_lock_contention


def finalize_run(
    session_factory: Callable[[], Session], run_id: str, payload: dict[str, Any],
    now_factory: Callable[[], datetime],
) -> None:
    # Only retry a known aborted PostgreSQL lock-timeout statement, in a
    # new transaction. Never retry a potentially ambiguous commit failure.
    status = payload.get("status")
    if status not in ("success", "partial", "failed"):
        raise ValueError("Synchronization finalizer requires a terminal status")
    deadline = time.monotonic() + 75
    for attempt in range(12):
        now = now_factory()
        updating = False
        try:
            with session_factory() as session:
                clock = func.timezone("UTC", func.clock_timestamp()) if session.get_bind().dialect.name == "postgresql" else now
                updating = True
                result = session.execute(
                    update(LotSyncRun).where(
                        LotSyncRun.id == run_id,
                        LotSyncRun.status == "running",
                        LotSyncRun.lease_owner == socket.gethostname(),
                        LotSyncRun.lease_expires_at > clock,
                    ).values(
                        status=status, finished_at=now,
                        heartbeat_at=now, lease_expires_at=None, result_json=payload,
                    ).returning(LotSyncRun.id)
                )
                if result.scalar_one_or_none() != run_id:
                    raise RuntimeError("Synchronization terminal transition lost its active lease")
                updating = False
                session.commit()
                return
        except OperationalError as exc:
            if not updating or not is_database_lock_contention(exc) or attempt == 11 or time.monotonic() >= deadline:
                raise
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                raise


def mark_run_running(
    session_factory: Callable[[], Session], run_id: str, lease_minutes: int,
    now_factory: Callable[[], datetime],
) -> None:
    now = now_factory()
    with session_factory() as session:
        result = session.execute(
            update(LotSyncRun).where(
                LotSyncRun.id == run_id,
                LotSyncRun.status == "queued",
            ).values(
                status="running", started_at=func.coalesce(LotSyncRun.started_at, now), heartbeat_at=now,
                lease_owner=socket.gethostname(),
                lease_expires_at=now + timedelta(minutes=lease_minutes),
            ).returning(LotSyncRun.id)
        )
        if result.scalar_one_or_none() != run_id:
            raise RuntimeError("Synchronization start lost its queued lease")
        session.commit()


def heartbeat_run(
    session_factory: Callable[[], Session], run_id: str, lease_minutes: int,
    now_factory: Callable[[], datetime],
) -> None:
    now = now_factory()
    with session_factory() as session:
        clock = func.timezone("UTC", func.clock_timestamp()) if session.get_bind().dialect.name == "postgresql" else now
        result = session.execute(
            update(LotSyncRun).where(
                LotSyncRun.id == run_id,
                LotSyncRun.status.in_(("queued", "running")),
                LotSyncRun.lease_owner == socket.gethostname(),
                LotSyncRun.lease_expires_at > clock,
            ).values(heartbeat_at=now, lease_expires_at=now + timedelta(minutes=lease_minutes)).returning(LotSyncRun.id)
        )
        if result.scalar_one_or_none() != run_id:
            run = session.get(LotSyncRun, run_id)
            if run is not None and run.status not in {"queued", "running"} and run.lease_expires_at is None:
                return
            raise RuntimeError("Synchronization heartbeat lost its active lease")
        session.commit()


async def await_with_lease_heartbeat(
    run_id: str, awaitable: Any, heartbeat: Callable[[str], None], interval: float,
) -> Any:
    """Renew the durable lease while an upstream request or enrichment is slow."""
    task = asyncio.ensure_future(awaitable)
    try:
        heartbeat(run_id)
        while not task.done():
            done, _pending = await asyncio.wait(
                {task}, timeout=interval,
            )
            if task in done:
                break
            heartbeat(run_id)
        return task.result()
    except BaseException:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
