from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import runpy

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from bankrotai.db import AppSetting, Base, LotSyncRun


ROOT = Path(__file__).resolve().parents[1]
# The exact file is piped into the already deployed worker's Python interpreter.
guard = runpy.run_path(str(ROOT / "scripts/home_ingestion_deploy_guard.py"))
wait_for_idle = guard["wait_for_idle"]
GuardBlocked = guard["GuardBlocked"]


@pytest.fixture
def factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


NOW = datetime(2026, 12, 24, 2, 46)


def add_active(factory, **changes):
    with factory.begin() as session:
        session.add(LotSyncRun(**{
            "id": "original", "trigger_type": "auction_dates", "status": "running",
            "created_at": NOW-timedelta(minutes=2), "started_at": NOW-timedelta(minutes=2),
            "heartbeat_at": NOW-timedelta(seconds=30), "lease_expires_at": NOW+timedelta(minutes=9),
            "lease_owner": "trusted-worker", **changes,
        }))


def complete(session):
    run = session.get(LotSyncRun, "original")
    run.status = "success"
    run.finished_at = NOW


def run_guard(factory, seconds, on_sleep=lambda: None):
    elapsed = 0.0
    sleeps = []
    output = []

    def advance(duration):
        nonlocal elapsed
        elapsed += duration
        sleeps.append(duration)
        on_sleep()

    wait_for_idle(factory, wait_seconds=seconds, monotonic=lambda: elapsed, sleep=advance,
                  now=lambda: NOW+timedelta(seconds=elapsed), emit=output.append)
    return sleeps, output


def test_waits_for_only_initial_date_run_with_live_lease_even_if_discovery_paused(factory):
    add_active(factory)
    with factory.begin() as session:
        session.add(AppSetting(key="catalogue_discovery_paused", value="true"))

    def finish_original():
        with factory.begin() as session:
            complete(session)
            session.add(LotSyncRun(id="skip-marker", trigger_type="scheduled_pause", status="skipped",
                                  created_at=NOW+timedelta(seconds=1), finished_at=NOW))

    sleeps, output = run_guard(factory, 25, finish_original)
    assert sleeps == [10]
    assert output[0].startswith("ACTIVE_NATIONWIDE_INGESTION=")
    assert output[-1] == "NATIONWIDE_INGESTION_IDLE"
    with factory() as session:
        run = session.get(LotSyncRun, "original")
        assert run.status == "success"
        assert run.lease_owner == "trusted-worker"
        assert run.lease_expires_at == NOW+timedelta(minutes=9)
        assert run.heartbeat_at == NOW-timedelta(seconds=30)


@pytest.mark.parametrize("changes", [
    {"status": "queued"},
    {"heartbeat_at": NOW-timedelta(seconds=401)},
    {"heartbeat_at": NOW+timedelta(seconds=1)},
    {"heartbeat_at": None},
    {"lease_expires_at": NOW},
    {"lease_owner": None},
    {"started_at": None},
])
def test_unproven_active_lease_fails_immediately(factory, changes):
    add_active(factory, **changes)
    with pytest.raises(GuardBlocked):
        run_guard(factory, 25, lambda: pytest.fail("Must not wait for an unproven lease"))
    with factory() as session:
        run = session.get(LotSyncRun, "original")
        assert run.status == changes.get("status", "running")
        assert run.lease_owner == changes.get("lease_owner", "trusted-worker")


def test_strict_gate_still_blocks_even_a_live_run(factory):
    add_active(factory)
    with pytest.raises(GuardBlocked, match="refuse worker replacement"):
        run_guard(factory, 0, lambda: pytest.fail("Strict gate must not sleep"))


def test_idle_gate_is_allowed_with_explicit_hold(factory):
    with factory.begin() as session:
        session.add(AppSetting(key="catalogue_paused", value="true"))
    assert run_guard(factory, 25) == ([], ["NATIONWIDE_INGESTION_IDLE"])


@pytest.mark.parametrize(("key", "trigger"), [
    ("catalogue_paused", "auction_dates"), ("catalogue_discovery_paused", "scheduled_incr"),
])
def test_applicable_hold_blocks_wait(factory, key, trigger):
    add_active(factory, trigger_type=trigger)
    with factory.begin() as session:
        session.add(AppSetting(key=key, value="true"))
    with pytest.raises(GuardBlocked, match="Explicit hold"):
        run_guard(factory, 25, lambda: pytest.fail("Must not sleep while held"))


def test_network_circuit_aborts_wait(factory, monkeypatch):
    add_active(factory)
    monkeypatch.setitem(wait_for_idle.__globals__, "source_global_network_blocks", lambda _: True)
    with pytest.raises(GuardBlocked, match="network circuit"):
        run_guard(factory, 25, lambda: pytest.fail("Must not sleep with network circuit"))


def test_new_explicit_hold_after_wait_aborts_even_if_original_ended(factory):
    add_active(factory)

    def hold_and_finish():
        with factory.begin() as session:
            complete(session)
            session.add(AppSetting(key="catalogue_paused", value="true"))

    with pytest.raises(GuardBlocked, match="Explicit hold"):
        run_guard(factory, 25, hold_and_finish)


@pytest.mark.parametrize("status", ["running", "success"])
def test_any_new_run_in_wait_window_blocks_even_if_already_terminal(factory, status):
    add_active(factory)

    def other_run():
        with factory.begin() as session:
            complete(session)
            session.flush()
            session.add(LotSyncRun(id="different", trigger_type="auction_dates", status=status,
                                  created_at=NOW+timedelta(seconds=1),
                                  finished_at=NOW if status == "success" else None))

    with pytest.raises(GuardBlocked, match="different durable run"):
        run_guard(factory, 25, other_run)


def test_missing_terminal_finish_stamp_blocks(factory):
    add_active(factory)

    def invalid_terminal():
        with factory.begin() as session:
            session.get(LotSyncRun, "original").status = "success"

    with pytest.raises(GuardBlocked, match="no explicit terminal receipt"):
        run_guard(factory, 25, invalid_terminal)


def test_timeout_never_repairs_or_replaces_worker(factory):
    add_active(factory)
    sleeps = []
    with pytest.raises(GuardBlocked, match="deadline"):
        run_guard(factory, 12, lambda: sleeps.append(True))
    assert len(sleeps) == 2  # 10 and 2 second waits, no second run/retry
    with factory() as session:
        original = session.get(LotSyncRun, "original")
        assert original.status == "running"
        assert original.finished_at is None
        assert original.lease_owner == "trusted-worker"
        assert original.lease_expires_at == NOW+timedelta(minutes=9)


@pytest.mark.parametrize("seconds", [-1, 1501])
def test_wait_is_bounded(seconds, factory):
    with pytest.raises(ValueError, match="Wait bound"):
        run_guard(factory, seconds)


@pytest.mark.parametrize("source,finished", [("fedresurs.ru", True), ("other", True), ("fedresurs.ru", False)])
def test_only_committed_fedresurs_batch_can_overlap_wait(factory, source, finished):
    from bankrotai.db import LotSyncSourceRun
    add_active(factory)

    def finish():
        with factory.begin() as s:
            complete(s)
            s.add(LotSyncRun(id="batch", trigger_type="manual_chrome", triggered_by="fedresurs_chrome",
                             status="partial", created_at=NOW, finished_at=NOW))
            s.flush()
            s.add(LotSyncSourceRun(sync_run_id="batch", source_system=source, status="partial",
                                   finished_at=NOW if finished else None))

    if source == "fedresurs.ru" and finished:
        assert run_guard(factory, 25, finish)[0] == [10]
    else:
        with pytest.raises(GuardBlocked):
            run_guard(factory, 25, finish)
