from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base
from bankrotai.services.operations_status import operations_host_status, record_operations_snapshot


ROOT = Path(__file__).resolve().parents[1]


def test_operations_host_status_combines_disk_backup_and_runner_snapshots() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    now = datetime(2026, 10, 5, 19, 0, 0)

    with Session(engine) as session:
        record_operations_snapshot(
            session,
            "maintenance",
            {
                "checked_at": (now - timedelta(minutes=5)).isoformat(),
                "healthy": True,
                "disk_free_gb_after": 28.4,
            },
        )
        record_operations_snapshot(
            session,
            "backup",
            {
                "created_at": (now - timedelta(hours=2)).isoformat(),
                "restore_verification": "passed",
                "size_bytes": 123,
            },
        )
        record_operations_snapshot(
            session,
            "runner",
            {
                "checked_at": (now - timedelta(minutes=2)).isoformat(),
                "healthy": True,
                "failed_endpoint_count": 0,
            },
        )
        session.commit()

        status = operations_host_status(session, now=now)

    assert status["disk"]["healthy"] is True
    assert status["disk"]["free_gb"] == 28.4
    assert status["backup_healthy"] is True
    assert status["backup_age_hours"] == 2.0
    assert status["runner_healthy"] is True
    assert status["runner_age_seconds"] == 120.0


def test_operations_host_status_marks_stale_or_low_headroom_snapshots_unhealthy() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    now = datetime(2026, 10, 5, 19, 0, 0)

    with Session(engine) as session:
        record_operations_snapshot(
            session,
            "maintenance",
            {"checked_at": now.isoformat(), "disk_free_gb_after": 12.0},
        )
        record_operations_snapshot(
            session,
            "backup",
            {
                "created_at": (now - timedelta(hours=61)).isoformat(),
                "restore_verification": "passed",
            },
        )
        record_operations_snapshot(
            session,
            "runner",
            {
                "checked_at": (now - timedelta(hours=2)).isoformat(),
                "healthy": True,
            },
        )
        session.commit()

        status = operations_host_status(session, now=now)

    assert status["disk"]["healthy"] is False
    assert status["backup_healthy"] is False
    assert status["runner_healthy"] is False


def test_home_runner_diagnostics_runs_after_home_deploy_and_on_schedule() -> None:
    workflow = (
        ROOT / ".github" / "workflows" / "home-runner-network-diagnostics.yml"
    ).read_text(encoding="utf-8")
    assert "cron: '13,43 * * * *'" in workflow
    assert "workflow_run:" in workflow
    assert "Deploy home secondary origin" in workflow
    assert "types: [completed]" in workflow
    assert "runs-on: [self-hosted, Windows, X64, bankrotai-home]" in workflow
