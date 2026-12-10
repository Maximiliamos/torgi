from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from bankrotai.db import Base, LotSyncRun, LotSyncSourceRun, MapDataset, SourceHealthState
from bankrotai.services.production_health import build_phase3_health


def _factory():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _healthy_source(session, now: datetime) -> None:
    run = LotSyncRun(
        id="full-healthy",
        triggered_by="test",
        trigger_type="scheduled_full",
        status="success",
        total_sources=1,
        started_at=(now - timedelta(hours=1)).replace(tzinfo=None),
        finished_at=(now - timedelta(minutes=50)).replace(tzinfo=None),
    )
    session.add(run)
    session.flush()
    session.add(
        LotSyncSourceRun(
            sync_run_id=run.id,
            source_system="torgi.gov.ru",
            status="success",
            complete_source_run=True,
            pages_scanned=10,
            items_seen=100,
            duration_ms=1000,
            started_at=run.started_at,
            finished_at=run.finished_at,
        )
    )


def test_phase3_health_accepts_current_map_and_fresh_complete_source() -> None:
    factory = _factory()
    now = datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=2)).replace(tzinfo=None),
                published_at=(now - timedelta(hours=1)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        session.commit()

        health = build_phase3_health(session, now=now, expected_sources={"torgi.gov.ru"})

    assert health["healthy"] is True
    assert health["critical_failure_count"] == 0
    assert health["summary"]["map_version"] == "healthy-r6-bundle-s3"
    checks = {item["name"]: item for item in health["checks"]}
    assert checks["source-freshness:torgi.gov.ru"]["ok"] is True
    assert checks["source-coverage:torgi.gov.ru"]["ok"] is True
    assert checks["geo-backlog-liveness"]["ok"] is True


def test_phase3_health_exposes_latest_scheduled_preflight_skip() -> None:
    factory = _factory()
    now = datetime(2026, 11, 9, 6, 5, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                published_at=(now - timedelta(minutes=30)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        healthy_run = session.get(LotSyncRun, "full-healthy")
        assert healthy_run is not None
        healthy_run.created_at = (now - timedelta(hours=1)).replace(tzinfo=None)
        session.add(
            LotSyncRun(
                id="scheduled-preflight-skip",
                triggered_by="celery-beat",
                trigger_type="scheduled_incr",
                status="skipped",
                total_sources=7,
                created_at=now.replace(tzinfo=None),
                finished_at=(now + timedelta(seconds=15)).replace(tzinfo=None),
                checkpoint_json={
                    "phase": "skipped_before_ingestion",
                    "skip_reason": "source_preflight_failed",
                    "preflight": {
                        "success": False,
                        "failed_sources": ["m-ets.ru"],
                    },
                },
                result_json={
                    "status": "skipped",
                    "reason": "source_preflight_failed",
                    "mode": "incremental",
                },
            )
        )
        session.commit()

        health = build_phase3_health(
            session,
            now=now + timedelta(minutes=1),
            expected_sources={"torgi.gov.ru"},
        )

    checks = {item["name"]: item for item in health["checks"]}
    scheduled = checks["scheduled-refresh-last-attempt"]
    assert scheduled["ok"] is False
    assert scheduled["severity"] == "warning"
    assert scheduled["run_id"] == "scheduled-preflight-skip"
    assert scheduled["status"] == "skipped"
    assert scheduled["reason"] == "source_preflight_failed"
    assert scheduled["failed_preflight_sources"] == ["m-ets.ru"]
    assert health["summary"]["scheduled_run_id"] == "scheduled-preflight-skip"
    assert health["summary"]["scheduled_run_status"] == "skipped"
    assert health["summary"]["scheduled_preflight_failed_sources"] == ["m-ets.ru"]


def test_phase3_health_exposes_missing_required_sources_for_skipped_schedule() -> None:
    factory = _factory()
    now = datetime(2026, 11, 9, 6, 5, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                published_at=(now - timedelta(minutes=30)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        healthy_run = session.get(LotSyncRun, "full-healthy")
        assert healthy_run is not None
        healthy_run.created_at = (now - timedelta(hours=1)).replace(tzinfo=None)
        session.add(
            LotSyncRun(
                id="scheduled-required-source-skip",
                triggered_by="celery-beat",
                trigger_type="scheduled_incr",
                status="skipped",
                total_sources=7,
                created_at=now.replace(tzinfo=None),
                finished_at=(now + timedelta(seconds=15)).replace(tzinfo=None),
                checkpoint_json={
                    "phase": "skipped_before_ingestion",
                    "skip_reason": "required_source_not_runnable",
                },
                result_json={
                    "status": "skipped",
                    "reason": "required_source_not_runnable",
                    "mode": "incremental",
                    "missing_sources": ["cdtrf.ru", "m-ets.ru"],
                },
            )
        )
        session.commit()
        health = build_phase3_health(
            session,
            now=now + timedelta(minutes=1),
            expected_sources={"torgi.gov.ru"},
        )

    checks = {item["name"]: item for item in health["checks"]}
    scheduled = checks["scheduled-refresh-last-attempt"]
    assert scheduled["reason"] == "required_source_not_runnable"
    assert scheduled["missing_required_sources"] == ["cdtrf.ru", "m-ets.ru"]
    assert scheduled["failed_preflight_sources"] == []
    assert health["summary"]["scheduled_missing_required_sources"] == ["cdtrf.ru", "m-ets.ru"]


def test_phase3_health_fails_for_expired_sync_lease_and_failed_newer_map() -> None:
    factory = _factory()
    now = datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="current-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=3)).replace(tzinfo=None),
                published_at=(now - timedelta(hours=2)).replace(tzinfo=None),
            )
        )
        session.add(
            MapDataset(
                version="failed-next",
                status="failed",
                is_current=False,
                point_count=0,
                tile_count=0,
                created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
            )
        )
        session.add(
            LotSyncRun(
                id="stuck",
                triggered_by="scheduler",
                trigger_type="scheduled_fast",
                status="running",
                total_sources=1,
                started_at=(now - timedelta(hours=2)).replace(tzinfo=None),
                heartbeat_at=(now - timedelta(hours=2)).replace(tzinfo=None),
                lease_expires_at=(now - timedelta(hours=1)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        session.commit()

        health = build_phase3_health(session, now=now, expected_sources={"torgi.gov.ru"})

    assert health["healthy"] is False
    checks = {item["name"]: item for item in health["checks"]}
    assert checks["map-publication-last-attempt"]["ok"] is False
    assert checks["source-sync-lease"]["ok"] is False


def test_phase3_health_reports_missing_source_coverage_as_warning() -> None:
    factory = _factory()
    now = datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                published_at=(now - timedelta(minutes=30)).replace(tzinfo=None),
            )
        )
        fast = LotSyncRun(
            id="fast-only",
            triggered_by="test",
            trigger_type="scheduled_fast",
            status="success",
            total_sources=1,
            started_at=(now - timedelta(minutes=30)).replace(tzinfo=None),
            finished_at=(now - timedelta(minutes=20)).replace(tzinfo=None),
        )
        session.add(fast)
        session.flush()
        session.add(
            LotSyncSourceRun(
                sync_run_id=fast.id,
                source_system="tbankrot.ru",
                status="success",
                complete_source_run=False,
                items_seen=10,
                started_at=fast.started_at,
                finished_at=fast.finished_at,
            )
        )
        session.commit()

        health = build_phase3_health(session, now=now, expected_sources={"tbankrot.ru"})

    assert health["healthy"] is True
    assert health["warning_count"] == 1
    checks = {item["name"]: item for item in health["checks"]}
    assert checks["source-data-availability"]["ok"] is True
    assert checks["source-freshness:tbankrot.ru"]["ok"] is True
    assert checks["source-coverage:tbankrot.ru"]["ok"] is False
    assert checks["source-coverage:tbankrot.ru"]["severity"] == "warning"


def test_phase3_health_fails_when_configured_source_is_missing() -> None:
    factory = _factory()
    now = datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                published_at=(now - timedelta(minutes=30)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        session.commit()

        health = build_phase3_health(
            session,
            now=now,
            expected_sources={"torgi.gov.ru", "missing.example"},
        )

    assert health["healthy"] is False
    check = next(item for item in health["checks"] if item["name"] == "source-health-present")
    assert check["missing_sources"] == ["missing.example"]



def test_phase3_health_keeps_legacy_source_history_out_of_critical_checks() -> None:
    factory = _factory()
    now = datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                published_at=(now - timedelta(minutes=30)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        legacy = LotSyncRun(
            id="legacy-run",
            triggered_by="historical",
            trigger_type="manual_full",
            status="success",
            total_sources=1,
            started_at=(now - timedelta(days=40)).replace(tzinfo=None),
            finished_at=(now - timedelta(days=40)).replace(tzinfo=None),
        )
        session.add(legacy)
        session.flush()
        session.add(
            LotSyncSourceRun(
                sync_run_id=legacy.id,
                source_system="ГИС Торги",
                status="success",
                complete_source_run=True,
                items_seen=10,
                started_at=legacy.started_at,
                finished_at=legacy.finished_at,
            )
        )
        session.commit()

        health = build_phase3_health(
            session,
            now=now,
            expected_sources={"torgi.gov.ru"},
        )

    assert health["healthy"] is True
    assert health["summary"]["source_count"] == 1
    assert health["summary"]["legacy_source_count"] == 1
    checks = {item["name"]: item for item in health["checks"]}
    assert checks["source-health-present"]["legacy_sources"] == ["ГИС Торги"]
    assert "source-freshness:ГИС Торги" not in checks



def test_phase3_full_reconcile_waits_for_home_deploy_and_accepts_terminal_partial() -> None:
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "phase3-lite-full-reconcile.yml"
    ).read_text(encoding="utf-8")

    assert "Wait for the same main revision on the home origin" in workflow
    assert "Deploy home secondary origin" in workflow
    assert "src/bankrotai/services/ingestion.py" in workflow
    assert "src/bankrotai/tasks.py" in workflow
    assert "src/bankrotai/scrapers.py" in workflow
    assert "src/bankrotai/core.py" in workflow
    assert "schedule_nationwide_lot_sync(triggered_by=\"phase3-lite\", mode=\"full\")" in workflow
    assert "except SyncAlreadyRunningError as exc" in workflow
    assert "Adopting already-active full reconciliation run" in workflow
    assert "Waiting for active non-full sync" in workflow
    assert "$state.trigger_type -in @('manual_full', 'scheduled_full')" in workflow
    assert "$state.status -in @('success','partial')" in workflow
    assert "$state.configured_source_count" in workflow
    assert "Full reconciliation left a source run active" in workflow
    assert "Could not obtain a durable full reconciliation within 45 minutes" in workflow
    assert "progress_at" in workflow
    assert "lease_expires_at" in workflow
    assert "Convert-DbUtc" in workflow
    assert "DateTimeStyles]::AssumeUniversal" in workflow
    assert "DateTimeStyles]::AdjustToUniversal" in workflow
    assert "[datetime]::Parse([string]$state.lease_expires_at).ToUniversalTime()" not in workflow
    assert "Full reconciliation stalled before reaching a terminal state" in workflow
    assert "Full reconciliation did not reach a terminal state within 85 minutes" not in workflow
    assert "timeout-minutes: 240" in workflow
    assert 'mode=f"source:{source}"' in workflow
    assert "phase3-lite-targeted-retry" in workflow
    assert "Final source gate failed after targeted retries" in workflow
    assert "$nonReconcilingFullSources = @('torgi-russia.ru','m-ets.ru','cdtrf.ru','nistp.ru')" in workflow
    assert "all configured sources ->" in workflow
    assert "Post-retry MapDataset was not promoted within 20 minutes" in workflow
    assert "$source:" not in workflow
    assert "${source}:" in workflow



def test_phase3_health_allows_stale_successful_source_to_be_refreshed() -> None:
    factory = _factory()
    now = datetime(2026, 11, 10, 15, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r7-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=2)).replace(tzinfo=None),
                published_at=(now - timedelta(hours=1)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        run = session.get(LotSyncRun, "full-healthy")
        assert run is not None
        source = session.query(LotSyncSourceRun).filter_by(
            sync_run_id=run.id, source_system="torgi.gov.ru"
        ).one()
        run.started_at = (now - timedelta(hours=9)).replace(tzinfo=None)
        run.finished_at = (now - timedelta(hours=8, minutes=30)).replace(tzinfo=None)
        source.started_at = run.started_at
        source.finished_at = run.finished_at
        session.commit()

        health = build_phase3_health(
            session, now=now, expected_sources={"torgi.gov.ru"}
        )

    checks = {item["name"]: item for item in health["checks"]}
    assert health["healthy"] is True
    assert checks["source-data-availability"]["ok"] is True
    assert checks["source-data-availability"]["operational_sources"] == ["torgi.gov.ru"]
    assert checks["source-freshness:torgi.gov.ru"]["ok"] is False
    assert checks["source-freshness:torgi.gov.ru"]["severity"] == "warning"


def test_phase3_health_fails_only_when_all_configured_sources_are_unavailable() -> None:
    factory = _factory()
    now = datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                published_at=(now - timedelta(minutes=30)).replace(tzinfo=None),
            )
        )
        failed = LotSyncRun(
            id="failed-source",
            triggered_by="test",
            trigger_type="scheduled_full",
            status="failed",
            total_sources=1,
            started_at=(now - timedelta(hours=2)).replace(tzinfo=None),
            finished_at=(now - timedelta(hours=2)).replace(tzinfo=None),
        )
        session.add(failed)
        session.flush()
        session.add(
            LotSyncSourceRun(
                sync_run_id=failed.id,
                source_system="tbankrot.ru",
                status="failed",
                complete_source_run=False,
                error_message="upstream unavailable",
                started_at=failed.started_at,
                finished_at=failed.finished_at,
            )
        )
        session.commit()

        health = build_phase3_health(
            session,
            now=now,
            expected_sources={"tbankrot.ru"},
        )

    assert health["healthy"] is False
    checks = {item["name"]: item for item in health["checks"]}
    assert checks["source-data-availability"]["ok"] is False
    assert checks["source-freshness:tbankrot.ru"]["severity"] == "warning"


def test_phase3_health_keeps_internal_source_failure_critical() -> None:
    factory = _factory()
    now = datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=1)).replace(tzinfo=None),
                published_at=(now - timedelta(minutes=30)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        failed = LotSyncRun(
            id="failed-internal-source",
            triggered_by="test",
            trigger_type="scheduled_full",
            status="partial",
            total_sources=2,
            started_at=(now - timedelta(minutes=40)).replace(tzinfo=None),
            finished_at=(now - timedelta(minutes=20)).replace(tzinfo=None),
        )
        session.add(failed)
        session.flush()
        session.add(
            LotSyncSourceRun(
                sync_run_id=failed.id,
                source_system="lot-online.ru",
                status="failed",
                complete_source_run=True,
                error_message=(
                    "(psycopg.errors.UniqueViolation) duplicate key value violates "
                    "unique constraint uq_canonical_lots_legacy_processed_lot_id"
                ),
                started_at=failed.started_at,
                finished_at=failed.finished_at,
            )
        )
        session.commit()

        health = build_phase3_health(
            session,
            now=now,
            expected_sources={"torgi.gov.ru", "lot-online.ru"},
        )

    assert health["healthy"] is False
    checks = {item["name"]: item for item in health["checks"]}
    assert checks["source-data-availability"]["ok"] is True
    assert checks["source-freshness:lot-online.ru"]["last_error_category"] == "database_integrity"
    assert checks["source-freshness:lot-online.ru"]["severity"] == "critical"

def test_phase3_health_treats_open_source_circuit_as_unavailable() -> None:
    factory = _factory()
    now = datetime(2026, 10, 5, 16, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add(
            MapDataset(
                version="healthy-r6-bundle-s3",
                status="ready",
                is_current=True,
                point_count=100,
                tile_count=200,
                created_at=(now - timedelta(hours=2)).replace(tzinfo=None),
                published_at=(now - timedelta(hours=1)).replace(tzinfo=None),
            )
        )
        _healthy_source(session, now)
        session.add(
            SourceHealthState(
                source_system="torgi.gov.ru",
                status="failed",
                last_failure_at=(now - timedelta(minutes=5)).replace(tzinfo=None),
                last_error="HTTP 503 upstream unavailable",
                metadata_json={
                    "circuit_state": "open",
                    "circuit_open_until": (now + timedelta(minutes=10)).isoformat(),
                    "next_retry_at": (now + timedelta(minutes=10)).isoformat(),
                    "last_error_category": "http_5xx",
                    "retryable": True,
                    "operational_failure": True,
                    "consecutive_operational_failures": 3,
                },
            )
        )
        session.commit()

        health = build_phase3_health(
            session,
            now=now,
            expected_sources={"torgi.gov.ru"},
        )

    checks = {item["name"]: item for item in health["checks"]}
    assert health["healthy"] is False
    assert checks["source-data-availability"]["ok"] is False
    assert checks["source-circuit:torgi.gov.ru"]["ok"] is False
    assert checks["source-circuit:torgi.gov.ru"]["severity"] == "warning"
    assert checks["source-circuit:torgi.gov.ru"]["last_error_category"] == "http_5xx"



def test_recovery_workflows_reuse_backup_and_surface_retention_backlog() -> None:
    root = Path(__file__).resolve().parents[1]
    backup = (root / ".github" / "workflows" / "phase3-lite-backup.yml").read_text(
        encoding="utf-8"
    )
    p2 = (root / "scripts" / "p2-production-maintenance.ps1").read_text(
        encoding="utf-8"
    )
    tasks = (root / "src" / "bankrotai" / "tasks.py").read_text(encoding="utf-8")

    assert "inputs:" in backup
    assert "force:" in backup
    assert "Reusing fresh restore-verified schema-matching backup" in backup
    assert "source_schema_revision" in backup
    assert "SELECT version_num FROM alembic_version LIMIT 1" in backup
    assert "map-retention-backlog" in p2
    assert "tile_budget_exhausted" in p2
    assert '"schedule": crontab(minute=37)' in tasks
