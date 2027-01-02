import asyncio
from datetime import timedelta
import pytest
from psycopg.errors import LockNotAvailable, UniqueViolation
from sqlalchemy.exc import OperationalError

from bankrotai.db import LotSyncRun, LotSyncSourceRun, utc_now
from bankrotai.services.database_contention import is_database_lock_contention
from bankrotai.services.ingestion import NationwideIngestionService
from bankrotai.services.ingestion_recovery import fail_expired_runs
from bankrotai.services.quality import _source_error_category
from bankrotai.services.source_resilience import classify_source_error
from test_persistent_ingestion import sessions  # noqa: F401


def test_exact_lock_classification_no_provider_retry():
    error = OperationalError("UPDATE", {}, LockNotAvailable("lock timeout"))
    classified = classify_source_error(error)
    assert is_database_lock_contention(error)
    assert classified.category == "database_lock_contention"
    assert not classified.operational and not classified.retryable
    assert _source_error_category("(psycopg.errors.LockNotAvailable) canceling statement due to lock timeout") == "database_lock_contention"
    unique = OperationalError("INSERT", {}, UniqueViolation("unique"))
    assert not is_database_lock_contention(unique)
    assert classify_source_error(unique).category == "database_integrity"


def test_owner_cas_and_exact_terminal_transition(sessions):
    service = NationwideIngestionService(sessions)
    run_id = service.create_run(triggered_by="api", trigger_type="manual", total_sources=1)
    with sessions() as s:
        s.get(LotSyncRun, run_id).lease_owner = "api-host"
        s.commit()
    service._mark_run_running(run_id)
    with pytest.raises(RuntimeError):
        service._mark_run_running(run_id)
    with sessions() as s:
        run = s.get(LotSyncRun, run_id)
        owner = run.lease_owner
        assert owner != "api-host"
        run.lease_owner = "other-worker"
        s.commit()
    with pytest.raises(RuntimeError, match="lost its active lease"):
        service._heartbeat(run_id)
    with pytest.raises(RuntimeError, match="lost its active lease"):
        service._finalize_run(run_id, {"status": "partial"})
    with sessions() as s:
        run = s.get(LotSyncRun, run_id)
        run.lease_owner = owner
        s.commit()
    payload = {"status": "partial", "sources": [{"status": "failed"}]}
    service._finalize_run(run_id, payload)
    with pytest.raises(RuntimeError):
        service._finalize_run(run_id, {"status": "success"})
    with sessions() as s:
        run = s.get(LotSyncRun, run_id)
        assert run.status == "partial" and run.result_json == payload
        assert run.lease_expires_at is None


def test_expired_parent_global_recovery_preserves_terminal_children(sessions):
    service = NationwideIngestionService(sessions)
    run_id = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    service._mark_run_running(run_id)
    with sessions() as s:
        now = utc_now()
        run = s.get(LotSyncRun, run_id)
        run.lease_expires_at = now - timedelta(seconds=1)
        terminal = LotSyncSourceRun(sync_run_id=run_id, source_system="a", status="failed", error_message="original", finished_at=now)
        older = LotSyncRun(id="older", trigger_type="manual", status="failed", finished_at=now, error_message="Synchronization lease expired before a new run was created")
        s.add_all([terminal, older])
        s.flush()
        orphan = LotSyncSourceRun(sync_run_id="older", source_system="b", status="running")
        s.add(orphan)
        s.commit()
        with pytest.raises(RuntimeError):
            service._finalize_run(run_id, {"status": "success"})
        fail_expired_runs(s, now)
        s.commit()
        assert s.get(LotSyncRun, run_id).status == "failed"
        assert terminal.status == "failed" and terminal.error_message == "original"
        assert orphan.status == "failed"  # global scope: operator must check this set too

def test_initial_heartbeat_failure_cancels_pending_awaitable(sessions, monkeypatch):
    service = NationwideIngestionService(sessions)
    started = []

    async def upstream():
        started.append(True)
        await asyncio.sleep(0)

    def denied(_):
        raise OperationalError("UPDATE", {}, LockNotAvailable("timeout"))

    monkeypatch.setattr(service, "_heartbeat", denied)
    with pytest.raises(OperationalError):
        asyncio.run(service._await_with_lease_heartbeat("test-run", upstream()))
    assert not started


def test_real_integrity_error_not_retried(sessions, monkeypatch):
    service = NationwideIngestionService(sessions)
    attempts = []
    from contextlib import contextmanager

    @contextmanager
    def invalid_session():
        attempts.append(True)
        raise OperationalError("INSERT", {}, UniqueViolation("constraint"))
        yield

    monkeypatch.setattr(service, "session_factory", invalid_session)
    with pytest.raises(OperationalError):
        service._finalize_run("test", {"status": "failed"})
    assert len(attempts) == 1

def test_exact_atomic_partial_completion_never_commits_outer(sessions):
    from bankrotai.services.ingestion_recovery import finalize_atomic_fedresurs_partial
    now = utc_now()
    payload = {"status": "partial", "sources": [
        {"source_system": "fedresurs.ru", "status": "partial", "complete_source_run": False},
    ]}
    with sessions() as session:
        run = LotSyncRun(id="atomic", trigger_type="manual_chrome", triggered_by="fedresurs_chrome",
                         status="partial", total_sources=1, started_at=now)
        session.add(run)
        session.flush()
        with pytest.raises(RuntimeError):
            finalize_atomic_fedresurs_partial(session, run.id, {"status": "success", "sources": []}, now)
        finalize_atomic_fedresurs_partial(session, run.id, payload, now)
        assert run.status == "partial" and run.result_json == payload
        assert run.finished_at == now and run.lease_owner is None
        with pytest.raises(RuntimeError):
            finalize_atomic_fedresurs_partial(session, run.id, payload, now)
        session.rollback()
    with sessions() as session:
        assert session.get(LotSyncRun, "atomic") is None

def test_generic_chrome_failed_claim_preserves_original_error(monkeypatch):
    from types import SimpleNamespace
    from bankrotai import tasks
    from bankrotai.connectors.etp_sources.chrome_import import write
    from bankrotai.services import ingestion
    from unittest.mock import Mock

    service = Mock()
    service.create_run.return_value = "queued"
    service._mark_run_running.side_effect = RuntimeError("original claim error")
    monkeypatch.setattr(ingestion, "NationwideIngestionService", lambda _factory: service)
    monkeypatch.setattr(tasks, "_source_is_paused", lambda _source: False)
    with pytest.raises(RuntimeError, match="original claim error"):
        asyncio.run(write("test-source", [SimpleNamespace(source_system="test-source")], 1, [], True))
    service._finalize_run.assert_not_called()
    service._upsert_source_run.assert_not_called()

def test_lock_timeout_during_commit_is_not_retried(sessions, monkeypatch):
    from unittest.mock import MagicMock
    service = NationwideIngestionService(sessions)
    session = MagicMock()
    session.get_bind.return_value.dialect.name = "sqlite"
    session.execute.return_value.scalar_one_or_none.return_value = "test"
    session.commit.side_effect = OperationalError("COMMIT", {}, LockNotAvailable("ambiguous"))
    context = MagicMock()
    context.__enter__.return_value = session
    factory = MagicMock(return_value=context)
    monkeypatch.setattr(service, "session_factory", factory)
    with pytest.raises(OperationalError):
        service._finalize_run("test", {"status": "partial"})
    factory.assert_called_once()
    session.commit.assert_called_once()


@pytest.mark.parametrize("status", ["queued", "running", "unknown", None, [], {}])
def test_invalid_terminal_status_never_accesses_database(sessions, monkeypatch, status):
    from unittest.mock import Mock
    service = NationwideIngestionService(sessions)
    factory = Mock()
    monkeypatch.setattr(service, "session_factory", factory)
    with pytest.raises(ValueError, match="terminal status"):
        service._finalize_run("test", {"status": status})
    factory.assert_not_called()
