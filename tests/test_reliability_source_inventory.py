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

    assert len(PROFILES) == 23
    assert result["inventory_total"] == 23
    assert len(discovered) == 23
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
    assert "приёмки" in item["readiness_reason"]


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


def _fogsoft_receipt(status="success", **overrides):
    data = {"source_scope": "fogsoft_acceptance_v1", "catalogue_walk_complete": True,
            "catalogue_end_reached": True, "phase": "complete", "quarantined_records": 0,
            "review_pending": 0, "resume_cursor": None, "resumed_from_run_id": None}
    data.update(overrides)
    return data


def _fogsoft_run(session, *, source="zakazrf.ru", run_id="fog", status="success", ago=0, receipt=None):
    now = utc_now() - timedelta(hours=ago)
    session.add(LotSyncRun(id=run_id, trigger_type="manual_fogsoft", status=status,
                          created_at=now, started_at=now, finished_at=now))
    session.flush()
    session.add(LotSyncSourceRun(sync_run_id=run_id, source_system=source, status=status,
        started_at=now, finished_at=now, pages_scanned=1, items_seen=0,
        complete_source_run=False, checkpoint_json=_fogsoft_receipt() if receipt is None else receipt))
    session.commit()


def test_green_zero_eligible_lots_in_selected_catalogue_without_fake_full_snapshot(monkeypatch):
    _isolate_source_registry(monkeypatch, configured=("zakazrf.ru",), registered=("zakazrf.ru","utender.ru"))
    with _sessions()() as session:
        _fogsoft_run(session, ago=8)
        _fogsoft_run(session, source="utender.ru", run_id="ut")
        result = reliability_sources(session)
        assert result["configured_total"] == 2
        assert result["scheduled_total"] == 1
        assert result["healthy"] == 2 and result["degraded"] == 0
        for source in ("zakazrf.ru","utender.ru"):
            row = next(r for r in result["items"] if r["canonical_id"] == source)
            assert row["overall_status"] == "healthy"
            assert row["acceptance_catalogue_fresh"] is True
            assert row["items_seen"] == 0
            assert row["coverage_status"] == "missing"  # not a full provider snapshot
            assert row["last_complete_success_at"] is None
            assert row["snapshot_completeness_status"] == "acceptance_complete"
        assert not next(r for r in result["items"] if r["canonical_id"] == "utender.ru")["scheduled"]


def test_incomplete_or_stale_acceptance_never_turns_green(monkeypatch):
    _isolate_source_registry(monkeypatch, configured=("zakazrf.ru",), registered=("zakazrf.ru",))
    for override, age in [({"review_pending":1},0),({"quarantined_records":1},0),
                          ({"catalogue_walk_complete":False},0),({"catalogue_end_reached":False},0),({},15),
                          ({"resumed_from_run_id":"old"},0),({"source_scope":"unproven"},0)]:
        with _sessions()() as session:
            _fogsoft_run(session, ago=age, receipt=_fogsoft_receipt(**override))
            assert reliability_sources(session)["healthy"] == 0


def test_fresh_old_success_cannot_mask_new_failure_or_owner_pause(monkeypatch):
    _isolate_source_registry(monkeypatch, configured=("zakazrf.ru",), registered=("zakazrf.ru",))
    with _sessions()() as session:
        _fogsoft_run(session, ago=1)
        _fogsoft_run(session, run_id="failure", status="failed")
        assert reliability_sources(session)["healthy"] == 0
    with _sessions()() as session:
        _fogsoft_run(session)
        session.add(AppSetting(key="source_paused:zakazrf.ru",value="true"))
        session.commit()
        assert reliability_sources(session)["healthy"] == 0


def test_real_targeted_journal_zero_property_with_verified_nonproperty_classifier(monkeypatch):
    import asyncio
    from bankrotai.connectors.base import ConnectorPage
    from bankrotai.connectors.etp_sources.common import EtpSearchFilters
    from bankrotai.connectors.etp_sources.zakazrf import parse_detail
    from bankrotai.services.fogsoft_targeted_refresh import TargetedIngestion, CapturedConnector
    from bankrotai.services.ingestion import SourceSyncSpec
    from bankrotai.services.sales_quality import sales_quality
    from bankrotai.db import ProcessedLot
    from sqlalchemy import select, func
    _isolate_source_registry(monkeypatch, configured=("zakazrf.ru",), registered=("zakazrf.ru",))
    factory = _sessions()
    html = """<html><body>Информация о лоте №1 Номер: 1
      Наименование: Должник, субсидиарная ответственность по обязательствам
      Дата начала представления заявок на участие: 01.01.2027 09:00
      Статус: Прием заявок
      Дата окончания представления заявок: 20.01.2027 14:00
      Дата проведения: 25.01.2027 14:00
      Начальная цена, руб.: 1000,00
      Классификатор ЕФРСБ: Права требования
      Обеспечение заявки </body></html>"""
    lot = parse_detail(html, detail_url="https://bankrot.zakazrf.ru/public/auctions/lots/view/123/")
    assert lot.category == "receivables"
    page = ConnectorPage(items=[lot], metadata={"source": "zakazrf.ru", "page": 1,
        "catalogue_lots": 1, "catalogue_pagination": "terminal", "source_scope": "fogsoft_acceptance_v1"})
    service = TargetedIngestion(factory, connector_factory=lambda source: CapturedConnector(source, [page]))
    spec = SourceSyncSpec("zakazrf.ru", EtpSearchFilters(), reconcile_missing=False, require_source_end=True, max_batches=30)
    monkeypatch.setattr("bankrotai.services.ingestion.default_source_specs", lambda: (spec,))
    run_id = service.create_run(triggered_by="test",trigger_type="manual_fogsoft",total_sources=1)
    result = asyncio.run(service.run(run_id, (spec,)))
    assert result["status"] == "success"
    with factory() as session:
        health = reliability_sources(session)
        assert health["healthy"] == 1
        assert session.scalar(select(func.count(ProcessedLot.id))) == 0
        row = next(r for r in sales_quality(session)["items"] if r["source"] == "zakazrf.ru")
        assert row["counts"]["active"] == 0 and row["acceptance_catalogue_complete"]


def test_targeted_workflow_preserves_home_write_gates():
    from pathlib import Path
    workflow = Path(".github/workflows/fogsoft-targeted-refresh.yml").read_text()
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "default: false" in workflow
    assert "verify-etp-canary-acceptance.ps1" in workflow
    assert "restore_verification" in workflow and "Get-FileHash" in workflow
    assert "FOGSOFT_BACKUP_VERIFIED=1" in workflow
    assert "bankrotai.services.fogsoft_targeted_refresh" in workflow
    assert "automatic_nationwide_lot_refresh_task" not in workflow
    assert "publish_dirty_map" not in workflow


def test_torgi_russia_green_only_after_proven_clean_default_regions_walk(monkeypatch):
    from bankrotai.services.ingestion_models import SourceSyncResult
    from bankrotai.services.ingestion_incremental import checkpoint_payload
    from bankrotai.torgi_russia import PUBLIC_REGION_FILTER_IDS

    source = "torgi-russia.ru"
    regions = len(PUBLIC_REGION_FILTER_IDS)
    _isolate_source_registry(monkeypatch, configured=(source,), registered=(source,))
    result = SourceSyncResult(source, status="success", catalogue_end_reached=True)
    result.phase = "complete"
    result.full_walk_requested = True
    result.pages_scanned = 1239
    result.progress_current = result.progress_total = regions
    receipt = checkpoint_payload(result)
    assert receipt["source_scope"] == "torgi_russia_property_regions_v1"
    assert receipt["catalogue_walk_complete"] is True
    assert not result.complete_source_run
    for overrides, age, status, pages, expected in (
        ({}, 8, "success", 1239, True),
        ({"source_scope": None}, 0, "success", 1239, False),
        ({"catalogue_walk_complete": None, "catalogue_end_reached": None, "review_pending": None}, 0, "success", 1239, False),
        ({"review_pending": 3212, "quarantined_records": 14}, 0, "partial", 1229, False),
        ({"review_pending": 1}, 0, "success", 1239, False),
        ({"quarantined_records": 1}, 0, "success", 1239, False),
        ({"catalogue_walk_complete": False}, 0, "success", 1239, False),
        ({"catalogue_end_reached": False}, 0, "success", 1239, False),
        ({"full_walk_requested": False}, 0, "success", 1239, False),
        ({"progress_total": regions - 1}, 0, "success", 1239, False),
        ({"progress_current": regions - 1}, 0, "success", 1239, False),
        ({"resume_cursor": "region:15:10"}, 0, "success", 1239, False),
        ({"resumed_from_run_id": "previous"}, 0, "success", 1239, False),
        ({}, 0, "success", regions - 1, False),
        ({}, 15, "success", 1239, False),
    ):
        factory = _sessions()
        with factory() as session:
            now = utc_now() - timedelta(hours=age)
            session.add(LotSyncRun(id="catalogue", trigger_type="scheduled_incr", status=status,
                                  created_at=now, started_at=now, finished_at=now))
            session.flush()
            session.add(LotSyncSourceRun(sync_run_id="catalogue", source_system=source,
                status=status, started_at=now, finished_at=now, pages_scanned=pages,
                complete_source_run=False, checkpoint_json={**receipt, **overrides}))
            session.commit()
            health = reliability_sources(session)
            row = next(r for r in health["items"] if r["canonical_id"] == source)
            assert bool(health["healthy"]) is expected, overrides
            assert row["acceptance_catalogue_fresh"] is expected
            assert row["last_complete_success_at"] is None
            assert row["coverage_status"] == "missing"


def test_torgi_russia_date_success_cannot_mask_new_incomplete_catalogue(monkeypatch):
    from bankrotai.services.ingestion_models import SourceSyncResult
    from bankrotai.services.ingestion_incremental import checkpoint_payload
    from bankrotai.torgi_russia import PUBLIC_REGION_FILTER_IDS

    source = "torgi-russia.ru"
    regions = len(PUBLIC_REGION_FILTER_IDS)
    _isolate_source_registry(monkeypatch, configured=(source,), registered=(source,))
    proven = SourceSyncResult(source, status="success", catalogue_end_reached=True)
    proven.phase = "complete"
    proven.full_walk_requested = True
    proven.pages_scanned = 1239
    proven.progress_current = proven.progress_total = regions
    with _sessions()() as session:
        for key, trigger, status, age, receipt in (
            ("old", "scheduled_incr", "success", 3, checkpoint_payload(proven)),
            ("partial", "scheduled_incr", "partial", 2, {"catalogue_end_reached": True,
                    "catalogue_walk_complete": False, "review_pending": 3212, "quarantined_records": 14}),
            ("date", "auction_dates", "success", 0, {}),
        ):
            now = utc_now() - timedelta(hours=age)
            session.add(LotSyncRun(id=key, trigger_type=trigger, status=status,
                                  created_at=now, started_at=now, finished_at=now))
            session.flush()
            session.add(LotSyncSourceRun(sync_run_id=key, source_system=source,
                status=status, started_at=now, finished_at=now, pages_scanned=1239,
                complete_source_run=False, checkpoint_json=receipt))
        session.commit()
        row = next(r for r in reliability_sources(session)["items"] if r["canonical_id"] == source)
        assert row["overall_status"] != "healthy"
        assert row["acceptance_catalogue_fresh"] is False


def test_akosta_only_clean_exact_native_scope_is_green(monkeypatch):
    from bankrotai.services.ingestion_models import SourceSyncResult
    from bankrotai.services.ingestion_incremental import checkpoint_payload, apply_page_metadata
    from bankrotai.services.sales_quality import sales_quality
    source="akosta.info"
    _isolate_source_registry(monkeypatch, configured=(source,), registered=(source,))
    result=SourceSyncResult(source,status="success",catalogue_end_reached=True)
    result.phase="complete";result.full_walk_requested=True;result.pages_scanned=5
    result.progress_current=result.progress_total=223
    apply_page_metadata(result,{"source_scope":"akosta_acceptance_v1","progress_current":223,"progress_total":223,"catalogue_lots":223,"detail_attempts":223},None)
    receipt=checkpoint_payload(result)
    assert receipt["source_scope"]=="akosta_acceptance_v1" and receipt["catalogue_walk_complete"] is True
    assert not result.complete_source_run
    for overrides, pages, age, status, expected in (
        ({},5,0,"success",True), ({"progress_current":214},5,0,"success",False),
        ({"review_pending":1},5,0,"success",False), ({"quarantined_records":1},5,0,"success",False),
        ({"full_walk_requested":False},5,0,"success",False), ({"source_scope":"unproven"},5,0,"success",False),
        ({"resumed_from_run_id":"previous"},5,0,"success",False), ({},4,0,"success",False),
        ({},5,15,"success",False), ({},5,0,"failed",False),
    ):
        with _sessions()() as session:
            now=utc_now()-timedelta(hours=age)
            session.add(LotSyncRun(id="akosta",trigger_type="manual_source_full",status=status,created_at=now,started_at=now,finished_at=now));session.flush()
            session.add(LotSyncSourceRun(sync_run_id="akosta",source_system=source,status=status,started_at=now,finished_at=now,pages_scanned=pages,complete_source_run=False,checkpoint_json={**receipt,**overrides}));session.commit()
            health=reliability_sources(session)
            row=next(r for r in health["items"] if r["canonical_id"]==source)
            assert bool(health["healthy"]) is expected, overrides
            assert row["acceptance_catalogue_fresh"] is expected
            assert row["last_complete_success_at"] is None
            assert row["coverage_status"]=="missing"
            sales=next(r for r in sales_quality(session)["items"] if r["source"]==source)
            if expected:assert sales["acceptance_catalogue_complete"] is True
