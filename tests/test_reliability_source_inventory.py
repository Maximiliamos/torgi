from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from bankrotai.db import AppSetting, Base, LotSyncRun, LotSyncSourceRun, utc_now
from bankrotai.connectors.registry.direct_etp_catalogue import PROFILES
from bankrotai.services.reliability import reliability_sources


def _sessions():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _isolate_source_registry(monkeypatch, *, configured=(), registered=()):
    monkeypatch.setattr(
        "bankrotai.services.ingestion.default_source_specs",
        lambda: tuple(SimpleNamespace(source_id=source_id) for source_id in configured),
    )
    monkeypatch.setattr(
        "bankrotai.connectors.registry.connector_registry.source_ids",
        lambda: tuple(registered),
    )


def test_reliability_inventory_contains_all_22_profiles_without_run_history(monkeypatch):
    _isolate_source_registry(monkeypatch)
    factory = _sessions()
    with factory() as session:
        result = reliability_sources(session)

    discovered = [item for item in result["items"] if item["discovered"]]
    discovered_ids = {item["canonical_id"] for item in discovered}

    assert len(PROFILES) == 22
    assert result["inventory_total"] == 22
    assert len(discovered) == 22
    assert discovered_ids == {profile.source_id for profile in PROFILES}
    assert len({item["canonical_id"] for item in result["items"]}) == len(result["items"])
    assert all(item["readiness_stage"] == "discovered" for item in discovered)


def test_connector_registration_and_configuration_do_not_fake_readiness(monkeypatch):
    _isolate_source_registry(
        monkeypatch,
        configured=("cdtrf.ru",),
        registered=("cdtrf.ru",),
    )
    factory = _sessions()
    with factory() as session:
        result = reliability_sources(session)

    item = next(value for value in result["items"] if value["canonical_id"] == "cdtrf.ru")
    assert item["configured"] is True
    assert item["registered"] is True
    assert item["pilot"] is False
    assert item["readiness_stage"] == "discovered"
    assert item["readiness_evidence"]["production_enabled"]["verified"] is False
    assert "acceptance" in item["readiness_reason"]


def test_pause_setting_is_exposed_as_timestamped_readiness_evidence(monkeypatch):
    _isolate_source_registry(monkeypatch)
    factory = _sessions()
    with factory() as session:
        session.add(AppSetting(key="source_paused:cdtrf.ru", value="true"))
        session.commit()
        result = reliability_sources(session)

    item = next(value for value in result["items"] if value["canonical_id"] == "cdtrf.ru")
    evidence = item["readiness_evidence"]["paused"]
    assert item["paused"] is True
    assert item["effective_scheduled"] is False
    assert item["readiness_stage"] == "paused"
    assert evidence["active"] is True
    assert evidence["evidence"] == "source_paused:cdtrf.ru"
    assert evidence["verified_at"] is not None

def test_retired_historical_source_remains_visible_with_explicit_evidence(monkeypatch):
    _isolate_source_registry(monkeypatch)
    factory = _sessions()
    with factory() as session:
        session.add(AppSetting(key="source_retired:legacy-etp.example", value="true"))
        session.commit()
        result = reliability_sources(session)

    item = next(
        value for value in result["items"]
        if value["canonical_id"] == "legacy-etp.example"
    )
    assert item["retired"] is True
    assert item["historical_only"] is True
    assert item["overall_status"] == "paused"
    assert item["readiness_stage"] == "retired"
    assert item["readiness_evidence"]["retired"]["evidence"] == "source_retired:legacy-etp.example"


def test_partial_latest_attempt_does_not_erase_last_complete_snapshot(monkeypatch):
    _isolate_source_registry(monkeypatch, configured=("cdtrf.ru",))
    factory = _sessions()
    now = utc_now().replace(tzinfo=None)
    with factory() as session:
        session.add(
            LotSyncRun(
                id="run-complete",
                trigger_type="test",
                status="success",
                total_sources=1,
                started_at=now - timedelta(hours=3),
                finished_at=now - timedelta(hours=2),
            )
        )
        session.add(
            LotSyncSourceRun(
                sync_run_id="run-complete",
                source_system="cdtrf.ru",
                status="success",
                complete_source_run=True,
                pages_scanned=4,
                items_seen=80,
                started_at=now - timedelta(hours=3),
                finished_at=now - timedelta(hours=2),
            )
        )
        session.add(
            LotSyncRun(
                id="run-partial",
                trigger_type="test",
                status="partial",
                total_sources=1,
                started_at=now - timedelta(hours=1),
                finished_at=now,
            )
        )
        session.add(
            LotSyncSourceRun(
                sync_run_id="run-partial",
                source_system="cdtrf.ru",
                status="success",
                complete_source_run=False,
                pages_scanned=2,
                items_seen=20,
                started_at=now - timedelta(hours=1),
                finished_at=now,
            )
        )
        session.commit()
        result = reliability_sources(session)

    item = next(value for value in result["items"] if value["canonical_id"] == "cdtrf.ru")
    assert item["snapshot_completeness_status"] == "partial"
    assert item["last_attempt_status"] == "partial"
    assert item["last_success_at"] is not None
    assert item["last_full_snapshot_at"] is not None
    assert item["last_full_snapshot_at"] != item["last_success_at"]
    assert item["last_full_snapshot_age_seconds"] is not None
