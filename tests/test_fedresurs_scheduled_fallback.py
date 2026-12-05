from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from bankrotai.db import Base, LotSyncRun, SourceHealthState
from bankrotai.services.fedresurs_access import APPROVAL_ENV, automatic_access_error, queue_scheduled_fallback
from bankrotai.services.scheduled_refresh_attempt import ScheduledRefreshAttempt
from bankrotai.services import source_resilience


@pytest.fixture
def sessions(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def test_healthy_fedresurs_gets_source_only_run_when_a_required_peer_is_down(sessions, monkeypatch):
    calls = []
    monkeypatch.setattr(source_resilience, "probe_source_endpoint", lambda source: {"success": True, "source_system": source})
    def enqueue(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(id="fedresurs-isolated")
    skipped = {"status": "skipped", "reason": "required_source_not_runnable", "missing_sources": ["rus-on.ru"]}
    result = queue_scheduled_fallback(skipped, session_factory=sessions, paused=lambda _: False, enqueue=enqueue)
    assert result["status"] == "queued"
    assert calls == [{"args": ["fedresurs.ru", "incremental"], "countdown": 60}]
    with sessions.begin() as s:
        s.add(LotSyncRun(id="scheduled", trigger_type="scheduled_incr", status="skipped", result_json=skipped))
    attempt = ScheduledRefreshAttempt(run_id="scheduled", mode="incremental", session_factory=sessions)
    attempt.attach_result_details({"isolated_source_fallback": result})
    with sessions() as s:
        run = s.get(LotSyncRun, "scheduled")
        assert run.status == "skipped"
        assert run.result_json["missing_sources"] == ["rus-on.ru"]
        assert run.result_json["isolated_source_fallback"]["task_id"] == "fedresurs-isolated"


@pytest.mark.parametrize(("reason", "missing", "paused"), [
    ("global_source_network_circuit", [], False),
    ("required_source_not_runnable", ["fedresurs.ru"], False),
    ("required_source_not_runnable", ["rus-on.ru"], True),
])
def test_fallback_does_not_bypass_global_or_own_source_guards(sessions, monkeypatch, reason, missing, paused):
    def forbidden(*_args, **_kwargs): raise AssertionError("must not probe or enqueue")
    monkeypatch.setattr(source_resilience, "probe_source_endpoint", forbidden)
    assert queue_scheduled_fallback({"reason": reason, "missing_sources": missing},
        session_factory=sessions, paused=lambda _: paused, enqueue=forbidden) is None


def test_recorded_451_does_not_trigger_another_probe(sessions, monkeypatch):
    with sessions.begin() as s:
        source_resilience.record_source_outcome(s, "fedresurs.ru", success=False, error="Fedresurs HTTP 451")
    def forbidden(*_args, **_kwargs): raise AssertionError("must not retry refusal")
    monkeypatch.setattr(source_resilience, "probe_source_endpoint", forbidden)
    assert queue_scheduled_fallback({"reason": "required_source_not_runnable", "missing_sources": ["rus-on.ru"]},
        session_factory=sessions, paused=lambda _: False, enqueue=forbidden) is None


def test_failed_preflight_records_refusal_and_never_queues_bulk(sessions, monkeypatch):
    monkeypatch.setattr(source_resilience, "probe_source_endpoint", lambda _: {"success": False, "error": "Fedresurs HTTP 451"})
    def forbidden(**_kwargs): raise AssertionError("must not enqueue bulk")
    result = queue_scheduled_fallback({"reason": "required_source_not_runnable", "missing_sources": ["rus-on.ru"]},
        session_factory=sessions, paused=lambda _: False, enqueue=forbidden)
    assert result["status"] == "blocked"
    with sessions() as s:
        state = s.scalar(select(SourceHealthState))
        assert state.metadata_json["fedresurs_access_refused_at"]
        assert "provider refused" in automatic_access_error(s)
