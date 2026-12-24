from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import sys
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from bankrotai.db import AppSetting, Base, LotSyncRun, utc_now
from bankrotai.services import fogsoft_targeted_refresh as refresh


@pytest.fixture
def sessions(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(refresh, "SessionLocal", factory)
    yield factory
    engine.dispose()


def fake_clock(monkeypatch, on_sleep=lambda: None):
    elapsed = 0.0
    sleeps = []

    async def sleep(duration):
        nonlocal elapsed
        elapsed += duration
        sleeps.append(duration)
        on_sleep()

    monkeypatch.setattr(refresh, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(refresh.asyncio, "sleep", sleep)
    return sleeps


def add_run(sessions, status="running"):
    with sessions.begin() as session:
        session.add(LotSyncRun(
            id="existing-run", trigger_type="auction_dates", status=status,
            lease_owner="worker", lease_expires_at=utc_now() - timedelta(minutes=5),
        ))


def test_wait_only_entrypoint_waits_for_real_terminal_run(monkeypatch, sessions, capsys):
    add_run(sessions)

    def complete_existing():
        with sessions.begin() as session:
            session.get(LotSyncRun, "existing-run").status = "success"

    sleeps = fake_clock(monkeypatch, complete_existing)
    monkeypatch.setattr(sys, "argv", ["refresh", "--source", "utender.ru",
                                     "--wait-only", "--wait-for-idle-seconds", "20"])
    assert refresh.main() == 0
    assert sleeps == [5]
    assert json.loads(capsys.readouterr().out) == {
        "source": "utender.ru", "idle_window": True, "writes": False,
    }
    with sessions() as session:
        assert session.query(LotSyncRun).count() == 1
        assert session.get(LotSyncRun, "existing-run").lease_owner == "worker"


@pytest.mark.parametrize("status", ["queued", "running"])
def test_expired_unresolved_run_is_never_cleared_on_timeout(monkeypatch, sessions, status):
    add_run(sessions, status)
    sleeps = fake_clock(monkeypatch)
    with pytest.raises(refresh.DurableRunBusyError, match="do not clear its lease"):
        asyncio.run(refresh.wait_for_operator_window("zakazrf.ru", timeout_seconds=12))
    assert sleeps == [5, 5, 2]
    with sessions() as session:
        assert session.query(LotSyncRun).count() == 1
        row = session.get(LotSyncRun, "existing-run")
        assert row.status == status
        assert row.lease_owner == "worker"
        assert row.lease_expires_at < utc_now()


def test_hold_during_wait_fails_immediately(monkeypatch, sessions):
    add_run(sessions)

    def set_hold():
        with sessions.begin() as session:
            session.add(AppSetting(key="catalogue_paused", value="true"))

    sleeps = fake_clock(monkeypatch, set_hold)
    with pytest.raises(RuntimeError, match="Explicit source/catalogue hold"):
        asyncio.run(refresh.wait_for_operator_window("utender.ru", timeout_seconds=15))
    assert sleeps == [5]


def test_provider_circuit_is_not_waited_out(monkeypatch, sessions):
    add_run(sessions)
    monkeypatch.setattr(refresh, "source_circuit_blocks", lambda *_: True)
    sleeps = fake_clock(monkeypatch)
    with pytest.raises(RuntimeError, match="Provider/network circuit is open"):
        asyncio.run(refresh.wait_for_operator_window("utender.ru", timeout_seconds=20))
    assert sleeps == []


@pytest.mark.parametrize("timeout", [-1, 1501])
def test_wait_bound_is_validated(timeout):
    with pytest.raises(ValueError, match="Idle wait"):
        asyncio.run(refresh.wait_for_operator_window("utender.ru", timeout_seconds=timeout))


def test_probe_rechecks_gate_before_each_detail(monkeypatch, sessions):
    calls = []

    class Connector:
        async def search(self, filters, cursor):
            calls.append("search")
            return SimpleNamespace(
                items=[SimpleNamespace(external_id="a")],
                metadata={"source_scope": "fogsoft_acceptance_v1", "catalogue_pagination": "terminal"},
            )

        async def enrich_lot(self, lot):
            calls.append("detail")
            pytest.fail("No source request may occur after the hold")

    from bankrotai.connectors.etp_sources import acceptance
    monkeypatch.setattr(acceptance, "configure", lambda *_: None)
    monkeypatch.setattr(refresh.connector_registry, "create", lambda *_: Connector())

    def pause():
        with sessions.begin() as session:
            session.add(AppSetting(key="catalogue_paused", value="true"))

    fake_clock(monkeypatch, pause)
    with pytest.raises(RuntimeError, match="Explicit source/catalogue hold"):
        asyncio.run(refresh.execute("zakazrf.ru", apply=False, expected_sha=None))
    assert calls == ["search"]
