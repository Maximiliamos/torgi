from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from bankrotai import api, tasks
from bankrotai.auth import AuthenticatedUser
from bankrotai.db import AppSetting, Base, LotSyncRun, LotSyncSourceRun, SourceHealthState, utc_now
from bankrotai.services.production_health import build_phase3_health
from bankrotai.services.quality import list_source_health, operational_quality_report
from bankrotai.services.sales_quality import sales_quality
from bankrotai.services.scheduled_refresh_attempt import SCHEDULED_PAUSE_TRIGGER


@pytest.mark.parametrize(("pause_key", "active_trigger"), [
    ("catalogue_discovery_paused", "auction_dates"),
    ("catalogue_paused", "scheduled_incr"),
])
def test_paused_beat_journals_one_terminal_receipt_without_touching_active_lease_or_source_kpis(
    monkeypatch, pause_key, active_trigger,
):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    now = utc_now()
    start = now - timedelta(minutes=5)
    expired = now - timedelta(minutes=1)
    with factory.begin() as session:
        session.add_all([
            AppSetting(key=pause_key, value="true"),
            SourceHealthState(source_system="torgi.gov.ru", status="healthy", items_seen=7,
                              last_success_at=start),
            LotSyncRun(id="good", trigger_type="scheduled_full", status="success",
                       created_at=start-timedelta(hours=1), started_at=start-timedelta(hours=1),
                       finished_at=start),
            LotSyncRun(id="active", trigger_type=active_trigger, status="running",
                       created_at=start, started_at=start, heartbeat_at=start,
                       lease_owner="worker", lease_expires_at=expired,
                       checkpoint_json={"preflight": {"required_sources": ["bidexpert.ru"]}}),
        ])
        session.flush()
        session.add(LotSyncSourceRun(sync_run_id="good", source_system="torgi.gov.ru",
                       status="success", started_at=start-timedelta(hours=1), finished_at=start,
                       pages_scanned=3, items_seen=7, complete_source_run=True))

    @contextmanager
    def scope():
        with factory() as session:
            yield session

    def unexpected(*args, **kwargs):
        pytest.fail("A paused schedule must not access the actual source or lease")

    monkeypatch.setattr(tasks, "SessionLocal", factory)
    monkeypatch.setattr(tasks, "get_app_setting", lambda key, default: "true" if key == pause_key else default)
    monkeypatch.setattr(tasks.ScheduledRefreshAttempt, "create", unexpected)
    monkeypatch.setattr(tasks.NationwideIngestionService, "create_run", unexpected)
    monkeypatch.setattr(tasks, "_global_source_network_blocked", unexpected)
    monkeypatch.setattr(tasks, "scheduled_specs", unexpected)
    monkeypatch.setattr(tasks, "run_scheduled_source_preflight", unexpected)
    monkeypatch.setattr(api, "read_session_scope", scope)
    actor = AuthenticatedUser(id=1, username="test", role="reader")
    with factory() as session:
        before_sources = [source.model_dump() for source in list_source_health(session, now=now)]
        before_sales = sales_quality(session)
        before_actual = operational_quality_report(session)["last_sync"]
    before_operations = api.get_operations_progress(actor)["sync"]
    task = tasks.automatic_nationwide_lot_refresh_task
    task.push_request(id="same-celery-id")
    try:
        first = task.run("incremental")
        second = task.run("incremental")
        monkeypatch.setattr(tasks, "get_app_setting", lambda key, default: "false")
        replay_after_hold = task.run("incremental")
    finally:
        task.pop_request()
    assert first == second == replay_after_hold
    assert first["status"] == "skipped"
    assert first["reason"] == pause_key
    with factory() as session:
        active = session.get(LotSyncRun, "active")
        assert active.status == "running"
        assert active.lease_owner == "worker"
        assert active.lease_expires_at == expired
        assert active.heartbeat_at == start
        assert active.finished_at is None
        rows = session.scalars(select(LotSyncRun).where(LotSyncRun.trigger_type == SCHEDULED_PAUSE_TRIGGER)).all()
        assert len(rows) == 1
        marker = rows[0]
        assert marker.id == first["run_id"]
        assert marker.status == "skipped"
        assert marker.started_at is None and marker.finished_at is not None
        assert marker.lease_owner is None and marker.lease_expires_at is None and marker.heartbeat_at is None
        assert marker.total_sources == 0
        assert marker.checkpoint_json["skip_reason"] == pause_key
        assert session.query(LotSyncSourceRun).count() == 1
        assert session.scalar(select(AppSetting).where(AppSetting.key == pause_key)).value == "true"
        assert [source.model_dump() for source in list_source_health(session, now=now)] == before_sources
        after_sales = sales_quality(session)
        assert after_sales["items"] == before_sales["items"]
        assert after_sales["run_at"] == before_sales["run_at"]
        assert after_sales["run_status"] == before_sales["run_status"]
        assert after_sales["scheduled_pause_reason"] == pause_key
        assert after_sales["scheduled_pause_at"] == marker.created_at
        assert operational_quality_report(session)["last_sync"] == before_actual
        health = build_phase3_health(session, expected_sources={"torgi.gov.ru"})
        assert health["summary"]["scheduled_run_id"] == marker.id
        assert health["summary"]["scheduled_run_status"] == "skipped"
        assert health["summary"]["scheduled_run_reason"] == pause_key
        assert health["summary"]["scheduled_preflight_failed_sources"] == []
    assert api.get_operations_progress(actor)["sync"] == before_operations
    engine.dispose()

def test_pause_receipt_busy_retry_remains_skipped_after_unpause(monkeypatch):
    from celery.exceptions import Retry
    from bankrotai.services import map_page_write

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(tasks, "SessionLocal", factory)
    monkeypatch.setattr(tasks, "_automatic_catalogue_pause_reason", lambda: "catalogue_paused")

    def busy(_session):
        raise map_page_write.MapPromotionBusy("promotion active")

    monkeypatch.setattr(map_page_write, "require_map_write_admission", busy)
    captured = {}

    def retry(**kwargs):
        captured.update(kwargs)
        raise Retry()

    def unexpected(*_args, **_kwargs):
        pytest.fail("Must not admit or fetch a source after unpause")

    monkeypatch.setattr(tasks.ScheduledRefreshAttempt, "create", unexpected)
    monkeypatch.setattr(tasks.NationwideIngestionService, "create_run", unexpected)
    monkeypatch.setattr(tasks, "scheduled_specs", unexpected)
    monkeypatch.setattr(tasks, "_global_source_network_blocked", unexpected)
    task = tasks.automatic_nationwide_lot_refresh_task
    monkeypatch.setattr(task, "retry", retry)
    task.push_request(id="paused-map-admission", retries=0)
    try:
        with pytest.raises(Retry):
            task.run("full")
        assert captured["args"] == ("full",)
        assert captured["kwargs"] == {"paused_retry_reason": "catalogue_paused"}
        with factory() as session:
            assert session.query(LotSyncRun).count() == 0
        monkeypatch.setattr(tasks, "_automatic_catalogue_pause_reason", lambda: None)
        monkeypatch.setattr(map_page_write, "require_map_write_admission", lambda _session: None)
        recorded = task.run(*captured["args"], **captured["kwargs"])
        assert recorded["status"] == "skipped"
        assert recorded["reason"] == "catalogue_paused"
        assert task.run("full") == recorded
        with factory() as session:
            assert session.query(LotSyncRun).count() == 1
            assert session.query(LotSyncSourceRun).count() == 0
    finally:
        task.pop_request()
        engine.dispose()
