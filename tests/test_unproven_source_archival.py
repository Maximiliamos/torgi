"""An unproven catalogue end must not age out an unseen publication."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from bankrotai.connectors.base import AuctionConnector, ConnectorPage
from bankrotai.connectors.registry import connector_registry
from bankrotai.db import Base, CanonicalLot, SourceLot
from bankrotai.services.ingestion import (
    NationwideIngestionService,
    default_source_specs,
    regional_source_specs,
    source_full_specs,
)


_LEGACY_SOURCES = ("torgi.gov.ru", "lot-online.ru", "bidexpert.ru", "tbankrot.ru")


class _UnprovenEmptyCatalogue(AuctionConnector):
    async def search(self, filters, cursor=None) -> ConnectorPage:
        return ConnectorPage(items=[], metadata={"has_more": False})


@pytest.mark.parametrize("source_id", _LEGACY_SOURCES)
def test_nationwide_and_operator_keep_missing_reconciliation_disabled(source_id: str) -> None:
    scheduled, = (spec for spec in default_source_specs() if spec.source_id == source_id)
    operator, = source_full_specs(source_id)

    assert operator == scheduled
    assert not scheduled.reconcile_missing
    assert scheduled.require_source_end
    assert not connector_registry.create(source_id).safe_for_reconciliation


def test_regional_specs_keep_missing_reconciliation_disabled() -> None:
    specs = regional_source_specs(region_code="76", region_name="Ярославская область")

    assert {spec.source_id for spec in specs} == set(_LEGACY_SOURCES) - {"bidexpert.ru"}
    assert all(not spec.reconcile_missing and spec.require_source_end for spec in specs)


@pytest.mark.parametrize("source_id", _LEGACY_SOURCES)
def test_two_apparent_terminal_pages_do_not_age_out_missing_lot(
    source_id: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "bankrotai.services.ingestion.trusted_utc_now",
        lambda: datetime(2026, 12, 16, tzinfo=timezone.utc),
    )
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    try:
        Base.metadata.create_all(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        with sessions.begin() as session:
            asset = CanonicalLot(canonical_key="test-unproven-catalogue", title="Квартира")
            session.add(asset)
            session.flush()
            session.add(SourceLot(
                canonical_lot_id=asset.id, source_system=source_id, external_id="held-lot",
                is_active=True, is_archived=False, source_status="active",
                missing_successful_runs=1,
            ))
        service = NationwideIngestionService(
            sessions, connector_factory=lambda _: _UnprovenEmptyCatalogue(),
        )
        for _ in range(2):
            run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
            output = asyncio.run(service.run(run_id, source_full_specs(source_id)))
            source, = output["sources"]
            assert source["status"] == "success"
            assert source["complete_source_run"] is False
            assert source["items_archived"] == 0
        with sessions() as session:
            row = session.scalars(select(SourceLot)).one()
            assert row.is_active and not row.is_archived
            assert row.archive_reason is None
            assert row.missing_successful_runs == 1
    finally:
        engine.dispose()


def test_unproven_catalogue_never_finishes_as_complete_even_when_archive_requested(monkeypatch):
    import asyncio
    from sqlalchemy.orm import Session
    from sqlalchemy import create_engine, select
    from bankrotai.connectors.base import AuctionConnector, ConnectorPage
    from bankrotai.db import Base, LotSyncSourceRun
    from bankrotai.services import trusted_time
    from bankrotai.services.ingestion import NationwideIngestionService, SourceSyncSpec

    monkeypatch.setattr(trusted_time, "_probe", lambda: (0.0, "testsystem"))
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    class Fake(AuctionConnector):
        async def search(self, filters, cursor=None):
            if cursor is None:
                # An unproved realty partition can still proceed to land.
                return ConnectorPage([], "land:1", {"catalogue_pagination": "unknown"})
            return ConnectorPage([], None, {"catalogue_pagination": "terminal"})

    service = NationwideIngestionService(lambda: Session(engine), connector_factory=lambda _: Fake())
    run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
    result = asyncio.run(service.run(
        run_id, (SourceSyncSpec("example.test", {}, reconcile_missing=True, require_source_end=True),),
    ))
    row, = result["sources"]
    assert row["status"] == "partial"
    assert row["complete_source_run"] is False and row["items_archived"] == 0
    with Session(engine) as session:
        source_run = session.scalar(select(LotSyncSourceRun))
        assert source_run.checkpoint_json["phase"] == "catalogue_end_unproven"
        assert "terminal evidence" in source_run.error_message
