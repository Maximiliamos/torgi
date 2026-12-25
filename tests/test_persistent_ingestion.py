from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from bankrotai.connectors.base import AuctionConnector, ConnectorPage, json_safe_value
from bankrotai.db import (
    Base,
    CanonicalLot,
    LotGeoSnapshot,
    LotNote,
    LotPriceEvent,
    LotStatusHistory,
    LotSyncRun,
    LotSyncSourceRun,
    ProcessedLot,
    SourceLot,
    Watchlist,
    utc_now,
)
from bankrotai.domain import NormalizedLot
from bankrotai.logic import _promote_active_projection, persist_lot, normalize_status
from bankrotai.services.batch_persistence import persist_changed_lots_batch
from bankrotai.services.ingestion import (
    NationwideIngestionService,
    SourceSyncResult,
    SourceSyncSpec,
    SyncAlreadyRunningError,
    fast_source_specs,
    regional_source_specs,
    source_full_specs,
)


def lot(
    external_id: str = "lot-1",
    *,
    price: float = 500_000,
    region_code: str = "76",
) -> NormalizedLot:
    return NormalizedLot(
        external_id=external_id,
        source="test",
        source_system="test-source",
        title="Квартира",
        description="Жилая недвижимость",
        category="apartment",
        region_slug="yaroslavl",
        region_name="Ярославская область",
        address="Ярославская область, г. Ярославль",
        cadastral_number="76:23:010101:1",
        vin=None,
        area=40,
        start_price=price,
        current_price=price,
        auction_status="active",
        lot_url="https://example.test/lot-1",
        source_url="https://example.test/lot-1",
        detail_level="search",
        raw_data={"region_code": region_code},
    )


class FakeConnector(AuctionConnector):
    source_id = "test-source"

    def __init__(self, pages: list[list[NormalizedLot]] | None = None, error: Exception | None = None) -> None:
        self.pages = pages or []
        self.error = error

    async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
        if self.error is not None:
            raise self.error
        index = int(cursor or "1") - 1
        items = self.pages[index] if index < len(self.pages) else []
        next_cursor = str(index + 2) if index + 1 < len(self.pages) else None
        return ConnectorPage(items=items, next_cursor=next_cursor, metadata={"catalogue_pagination": "more" if next_cursor else "terminal"})


@pytest.fixture
def sessions():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def test_unchanged_source_repairs_stale_projection_on_repeat_ingestion(sessions):
    incoming = lot("projection-drift")
    connector = FakeConnector([[incoming]])
    service = NationwideIngestionService(sessions, connector_factory=lambda _: connector)
    spec = (SourceSyncSpec("test-source", {}, reconcile_missing=False),)
    first = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
    asyncio.run(service.run(first, spec))
    with sessions() as session:
        processed = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == incoming.external_id))
        processed.address = "stale wrong address"
        processed.start_price = 1
        session.commit()
    second = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
    asyncio.run(service.run(second, spec))
    with sessions() as session:
        processed = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == incoming.external_id))
        assert processed.address == incoming.address
        assert float(processed.start_price) == incoming.start_price
        assert processed.review_status is None


def test_detail_revealed_vehicle_is_rejected_before_persistence(sessions):
    class VehicleDetail(FakeConnector):
        capabilities = frozenset({"search", "detail_enrichment"})

        async def enrich_lot(self, normalized):
            normalized.title = "Грузовой автомобиль МАЗ"
            normalized.category = "car"
            return normalized

    connector = VehicleDetail([[lot("vehicle-after-detail")]])
    service = NationwideIngestionService(sessions, connector_factory=lambda _: connector)
    run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
    output = asyncio.run(service.run(run_id, (SourceSyncSpec("test-source", {}, reconcile_missing=False),)))
    assert output["sources"][0]["items_rejected"] == 1
    with sessions() as session:
        assert session.scalars(select(ProcessedLot)).all() == []
        assert session.scalars(select(SourceLot)).all() == []


def test_user_deleted_identity_is_not_recreated_on_repeat_source_pass(sessions):
    from bankrotai.services.source_lot_exclusions import register_exclusion
    from bankrotai.services.ingestion_incremental import checkpoint_payload

    with sessions() as session:
        register_exclusion(session, source_system="test-source", external_id="deleted", reason="explicit user deletion")
        session.commit()
    service = NationwideIngestionService(sessions, connector_factory=lambda _: FakeConnector([[lot("deleted"), lot("kept")]]))
    for _ in range(2):
        run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
        output = asyncio.run(service.run(run_id, (SourceSyncSpec("test-source", {}, reconcile_missing=False),)))
        assert output["sources"][0]["items_user_excluded"] == 1
    with sessions() as session:
        assert [row.external_id for row in session.scalars(select(ProcessedLot))] == ["kept"]
    assert checkpoint_payload(SourceSyncResult(source_system="test-source", items_user_excluded=2))["items_user_excluded"] == 2


def run_with(service: NationwideIngestionService, connector: AuctionConnector) -> tuple[str, dict]:
    service.connector_factory = lambda _source: connector
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    result = asyncio.run(service.run(run_id, (SourceSyncSpec("test-source", {}),)))
    return run_id, result


def test_connector_evidence_datetimes_are_json_safe() -> None:
    value = json_safe_value({"started": datetime(2026, 8, 30, 12, 30), "nested": [datetime(2026, 9, 1, 9, 0)]})

    assert value == {"started": "2026-08-30T12:30:00", "nested": ["2026-09-01T09:00:00"]}


def test_streaming_sync_is_idempotent_and_persists_region_and_price(sessions) -> None:
    service = NationwideIngestionService(sessions)
    _, first = run_with(service, FakeConnector([[lot()]]))
    _, second = run_with(service, FakeConnector([[lot()]]))

    assert first["sources"][0]["items_inserted"] == 1
    assert second["sources"][0]["items_inserted"] == 0
    assert second["sources"][0]["items_updated"] == 0
    assert second["sources"][0]["items_unchanged"] == 1
    with sessions() as session:
        rows = session.scalars(select(SourceLot)).all()
        assert len(rows) == 1
        assert rows[0].region_code == "76"
        assert float(rows[0].start_price or 0) == 500_000


def test_same_deadline_in_different_timezones_counts_as_unchanged(sessions) -> None:
    # CDTRF-like Moscow-aware deadline must compare as the same UTC instant.
    from datetime import timezone

    first_lot = lot("cdtrf-deadline-same-instant")
    second_lot = lot("cdtrf-deadline-same-instant")
    first_lot.application_deadline = datetime(
        2026, 11, 12, 9, tzinfo=timezone(timedelta(hours=3))
    )
    second_lot.application_deadline = datetime(2026, 11, 12, 6, tzinfo=timezone.utc)

    service = NationwideIngestionService(sessions)
    _, first = run_with(service, FakeConnector([[first_lot]]))
    _, second = run_with(service, FakeConnector([[second_lot]]))

    assert first["sources"][0]["items_inserted"] == 1
    assert second["sources"][0]["items_updated"] == 0
    assert second["sources"][0]["items_unchanged"] == 1


def test_source_lot_observation_timestamps_remain_ordered_on_resync(sessions) -> None:
    service = NationwideIngestionService(sessions)
    run_with(service, FakeConnector([[lot()]]))
    with sessions() as session:
        original = session.scalar(select(SourceLot))
        assert original is not None
        first_seen = original.first_seen_at
        assert first_seen is not None
        assert original.last_seen_at is not None
        assert first_seen <= original.last_seen_at
        processed = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "lot-1"))
        assert processed is not None
        assert processed.region_code == "76"

    run_with(service, FakeConnector([[lot(price=350_000)]]))
    with sessions() as session:
        refreshed = session.scalar(select(SourceLot))
        assert refreshed is not None
        assert refreshed.first_seen_at == first_seen
        assert refreshed.first_seen_at <= refreshed.last_seen_at


def test_legacy_import_records_consistent_first_and_last_seen(sessions) -> None:
    with sessions.begin() as session:
        persist_lot(session, lot("legacy-timestamp"))

    with sessions() as session:
        row = session.scalar(
            select(SourceLot).where(SourceLot.external_id == "legacy-timestamp")
        )
        assert row is not None
        assert row.first_seen_at is not None
        assert row.last_seen_at is not None
        assert row.first_seen_at <= row.last_seen_at


def test_legacy_persistence_keeps_business_dates_on_moscow_clock(sessions) -> None:
    item = lot("legacy-moscow-clock")
    item.application_deadline = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)
    item.auction_at = datetime(2026, 11, 13, 7, 30, tzinfo=timezone.utc)
    item.published_at = datetime(2026, 11, 12, 6, 0, tzinfo=timezone.utc)

    with sessions.begin() as session:
        persist_lot(session, item)

    with sessions() as session:
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == "legacy-moscow-clock"))
        processed = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "legacy-moscow-clock"))
        assert source is not None and processed is not None
        assert source.application_deadline == datetime(2026, 11, 12, 18, 0)
        assert source.auction_at == datetime(2026, 11, 13, 10, 30)
        assert source.published_at == datetime(2026, 11, 12, 9, 0)
        assert source.auction_timezone == "Europe/Moscow"
        assert processed.published_at == datetime(2026, 11, 12, 9, 0)


def test_region_code_change_requeues_batch_geo(sessions) -> None:
    service = NationwideIngestionService(sessions)
    run_with(service, FakeConnector([[lot()]]))
    with sessions.begin() as session:
        row = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "lot-1"))
        assert row is not None
        row.needs_geo_check = False
        row.geo_input_hash = "a" * 64

    changed = lot(region_code="01")
    run_with(service, FakeConnector([[changed]]))
    with sessions() as session:
        updated = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "lot-1"))
        assert updated is not None
        assert updated.region_code == "01"
        assert updated.needs_geo_check is True
        assert updated.geo_input_hash is None


def test_source_run_records_real_progress_timestamp_and_phase(sessions) -> None:
    service = NationwideIngestionService(sessions)
    run_id, _ = run_with(service, FakeConnector([[lot()]]))

    with sessions() as session:
        source = session.scalar(
            select(LotSyncSourceRun).where(LotSyncSourceRun.sync_run_id == run_id)
        )
        assert source is not None
        assert source.progress_at is not None
        assert source.checkpoint_json is not None
        assert source.checkpoint_json["phase"] == "complete"


def test_stall_detection_uses_progress_age_relative_to_lease_window(sessions) -> None:
    service = NationwideIngestionService(sessions, lease_minutes=1)
    run_id = service.create_run(triggered_by="test", trigger_type="manual", total_sources=1)
    old = datetime.utcnow() - timedelta(minutes=3)
    with sessions.begin() as session:
        session.add(
            LotSyncSourceRun(
                sync_run_id=run_id,
                source_system="test-source",
                status="running",
                started_at=old,
                progress_at=old,
            )
        )

    assert service._source_progress_stalled(run_id) is True


def test_stall_detection_is_not_masked_by_fresh_concurrent_source(sessions) -> None:
    service = NationwideIngestionService(sessions, lease_minutes=1)
    run_id = service.create_run(triggered_by="test", trigger_type="manual", total_sources=2)
    old = datetime.utcnow() - timedelta(minutes=3)
    fresh = datetime.utcnow()
    with sessions.begin() as session:
        session.add_all(
            [
                LotSyncSourceRun(
                    sync_run_id=run_id,
                    source_system="stalled-source",
                    status="running",
                    started_at=old,
                    progress_at=old,
                ),
                LotSyncSourceRun(
                    sync_run_id=run_id,
                    source_system="healthy-source",
                    status="running",
                    started_at=fresh,
                    progress_at=fresh,
                ),
            ]
        )

    assert service._source_progress_stalled(run_id) is True


def test_non_gis_source_uses_bounded_set_based_persistence(sessions) -> None:
    service = NationwideIngestionService(sessions, profile_timings=True)
    items = [lot(f"lot-{index}") for index in range(25)]

    _, result = run_with(service, FakeConnector([items]))

    source = result["sources"][0]
    assert source["items_inserted"] == 25
    assert source["profile"]["sql_statements"] < 20


def test_changed_geo_input_resets_hash_and_requeues_lot(sessions) -> None:
    with sessions.begin() as session:
        processed = persist_lot(session, lot())
        processed.geo_input_hash = "a" * 64
        processed.needs_geo_check = False

    changed = lot()
    changed.address = "Ярославль, улица Свободы, 1"
    with sessions.begin() as session:
        processed = persist_lot(session, changed)
        assert processed.needs_geo_check is True
        assert processed.geo_input_hash is None


def test_changed_alternate_cadastral_number_invalidates_current_geo(sessions) -> None:
    initial = lot()
    initial.raw_data["cadastral_numbers"] = [
        "76:23:010101:1",
        "76:23:010101:2",
    ]
    with sessions.begin() as session:
        processed = persist_lot(session, initial)
        processed.geo_input_hash = "b" * 64
        processed.needs_geo_check = False
        processed.current_geo_lat = 57.6261
        processed.current_geo_lon = 39.8845
        processed.current_geo_source = "nspd"
        processed.current_geo_confidence = "high"

    changed = lot()
    changed.raw_data["cadastral_numbers"] = [
        "76:23:010101:1",
        "76:23:010101:3",
    ]
    with sessions.begin() as session:
        processed = persist_lot(session, changed)
        assert processed.needs_geo_check is True
        assert processed.geo_input_hash is None
        assert processed.current_geo_lat is None
        assert processed.current_geo_lon is None
        assert processed.current_geo_source is None
        assert processed.current_geo_confidence is None


def test_legacy_persistence_records_only_actual_current_price_changes(sessions) -> None:
    with sessions.begin() as session:
        persist_lot(session, lot(price=500_000))
        persist_lot(session, lot(price=500_000))
        persist_lot(session, lot(price=475_000))

    with sessions() as session:
        events = session.scalars(select(LotPriceEvent).order_by(LotPriceEvent.id)).all()
        assert [(event.price_kind, float(event.amount)) for event in events] == [
            ("current", 500_000),
            ("current", 475_000),
        ]


@pytest.mark.parametrize("source_id", ["lot-online.ru", "torgi-russia.ru", "future-detail-source"])
def test_detail_sources_enrich_only_new_or_changed_listings(sessions, source_id: str) -> None:
    class LotOnlineConnector(FakeConnector):
        capabilities = frozenset({"search", "detail_enrichment"})

        def __init__(self) -> None:
            super().__init__()
            self.source_id = source_id
            self.enrichment_calls = 0
            self.listing_fingerprint = "stable"

        async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
            item = lot(f"{source_id}:1")
            item.source = source_id
            item.source_system = self.source_id
            item.description = item.title
            item.address = None
            item.cadastral_number = None
            item.raw_data = {"region_code": "76", "listing_fingerprint": self.listing_fingerprint}
            return ConnectorPage(items=[item])

        async def enrich_lot(self, item: NormalizedLot) -> NormalizedLot:
            self.enrichment_calls += 1
            item.address = "Ярославль, ул. Свободы, 1"
            item.cadastral_number = "76:23:010101:99"
            item.description = "Полное описание карточки"
            item.detail_level = "detail"
            item.raw_data["detail_enrichment_status"] = "success"
            return item

    connector = LotOnlineConnector()
    service = NationwideIngestionService(sessions, connector_factory=lambda _source: connector)
    for _ in range(2):
        run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
        asyncio.run(service.run(run_id, (SourceSyncSpec(source_id, {}),)))

    assert connector.enrichment_calls == 1
    connector.detail_enrichment_version = 2
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(source_id, {}),)))
    assert connector.enrichment_calls == 2
    connector.listing_fingerprint = "changed"
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(source_id, {}),)))
    assert connector.enrichment_calls == 3
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None
        assert row.address == "Ярославль, ул. Свободы, 1"
        assert row.cadastral_number == "76:23:010101:99"
        assert row.description == "Полное описание карточки"
        assert row.raw_data["detail_enrichment_status"] == "success"


def test_compatible_detail_version_reuses_persisted_enrichment(sessions) -> None:
    class CompatibleConnector(FakeConnector):
        source_id = "torgi-russia.ru"
        capabilities = frozenset({"search", "detail_enrichment"})
        detail_enrichment_version = 3

        def __init__(self) -> None:
            super().__init__()
            self.enrichment_calls = 0
            self.listing_fingerprint = "stable"

        async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
            item = lot("torgi-russia:1")
            item.source = "torgi-russia.ru"
            item.source_system = self.source_id
            item.description = item.title
            item.address = None
            item.cadastral_number = None
            item.raw_data = {"region_code": "76", "listing_fingerprint": self.listing_fingerprint}
            return ConnectorPage(items=[item])

        async def enrich_lot(self, item: NormalizedLot) -> NormalizedLot:
            self.enrichment_calls += 1
            item.address = "Ярославль, ул. Свободы, 1"
            item.cadastral_number = "76:23:010101:99"
            item.description = "Полное описание карточки"
            item.detail_level = "detail"
            item.raw_data["detail_enrichment_status"] = "success"
            return item

    connector = CompatibleConnector()
    service = NationwideIngestionService(sessions, connector_factory=lambda _source: connector)

    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(connector.source_id, {}),)))
    assert connector.enrichment_calls == 1

    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None
        assert row.raw_data["detail_enrichment_version"] == 3

    connector.detail_enrichment_version = 4
    connector.compatible_detail_enrichment_versions = frozenset({3, 4})
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(connector.source_id, {}),)))
    assert connector.enrichment_calls == 1

    connector.listing_fingerprint = "changed"
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(connector.source_id, {}),)))
    assert connector.enrichment_calls == 2



def test_connector_can_reuse_detail_when_listing_fingerprint_changes(sessions) -> None:
    class StableDetailConnector(FakeConnector):
        source_id = "torgi-russia.ru"
        capabilities = frozenset({"search", "detail_enrichment"})
        detail_enrichment_version = 4
        compatible_detail_enrichment_versions = frozenset({3, 4})
        detail_enrichment_on_listing_change = False

        def __init__(self) -> None:
            super().__init__()
            self.enrichment_calls = 0
            self.listing_fingerprint = "old-transport"
            self.price = 500_000
            self.fail = False

        async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
            item = lot("torgi-russia:stable-detail")
            item.source = "torgi-russia"
            item.source_system = self.source_id
            item.description = item.title
            item.start_price = None
            item.current_price = self.price
            item.address = None
            item.cadastral_number = None
            item.raw_data = {
                "region_code": "76",
                "listing_fingerprint": self.listing_fingerprint,
            }
            return ConnectorPage(items=[item])

        async def enrich_lot(self, item: NormalizedLot) -> NormalizedLot:
            self.enrichment_calls += 1
            item.address = "Ярославль, ул. Свободы, 1"
            item.cadastral_number = "76:23:010101:99"
            item.description = "Стабильные detail-поля"
            item.start_price = 1_000_000
            item.raw_data["cadastral_numbers"] = ["76:23:010101:99", "76:23:010101:98"]
            if self.fail:
                item.start_price = -1
                item.address = "Unverified partial mutation"
                item.raw_data["cadastral_numbers"] = ["invalid"]
                raise RuntimeError("upstream detail unavailable")
            item.detail_level = "detail"
            item.raw_data["detail_enrichment_status"] = "success"
            return item

    connector = StableDetailConnector()
    service = NationwideIngestionService(sessions, connector_factory=lambda _source: connector)

    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(connector.source_id, {}),)))
    assert connector.enrichment_calls == 1

    connector.listing_fingerprint = "new-nextjs-transport"
    connector.price = 450_000
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(connector.source_id, {}),)))

    assert connector.enrichment_calls == 1
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None
        assert row.address == "Ярославль, ул. Свободы, 1"
        assert row.cadastral_number == "76:23:010101:99"
        assert row.raw_data["listing_fingerprint"] == "new-nextjs-transport"
        assert row.raw_data["detail_enrichment_status"] == "success"
        assert row.start_price == 1_000_000
        assert row.current_price == 450_000
        assert row.raw_data["cadastral_numbers"] == ["76:23:010101:99", "76:23:010101:98"]
        # Catalogue observations must never extend the independent detail age.
        row.raw_data = {**row.raw_data, "detail_fetched_at": "2020-01-01T00:00:00Z"}
        session.commit()
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(connector.source_id, {}),)))
    assert connector.enrichment_calls == 2

    with sessions() as session:
        row = session.scalar(select(SourceLot))
        row.raw_data = {**row.raw_data, "detail_fetched_at": "2020-01-01T00:00:00Z"}
        session.commit()
    connector.fail = True
    connector.price = 400_000
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(run_id, (SourceSyncSpec(connector.source_id, {}),)))
    assert connector.enrichment_calls == 3
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row.start_price == 1_000_000 and row.current_price == 400_000
        assert row.address == "Ярославль, ул. Свободы, 1"
        assert row.raw_data["cadastral_numbers"] == ["76:23:010101:99", "76:23:010101:98"]
        assert row.raw_data["detail_enrichment_status"] == "failed"
        assert row.raw_data["detail_fetched_at"] == "2020-01-01T00:00:00Z"


def test_duplicate_external_id_across_pages_is_counted_once(sessions) -> None:
    service = NationwideIngestionService(sessions)
    _, result = run_with(service, FakeConnector([[lot()], [lot()]]))

    source = result["sources"][0]
    assert source["items_seen"] == 1
    assert source["items_inserted"] == 1
    assert source["items_duplicates"] == 1
    with sessions() as session:
        assert len(session.scalars(select(SourceLot)).all()) == 1


def test_detail_rate_limit_stops_queued_requests_and_missing_lot_reconciliation(sessions):
    import requests

    class RefusingConnector(FakeConnector):
        capabilities = frozenset({"search", "detail_enrichment"})
        calls = 0

        async def enrich_lot(self, item):
            self.calls += 1
            response = requests.Response()
            response.status_code = 429
            raise requests.HTTPError("429 Too Many Requests", response=response)

    connector = RefusingConnector([[lot(str(i)) for i in range(20)], [lot("next-page")]])
    service = NationwideIngestionService(sessions, connector_factory=lambda _: connector)
    run_id = service.create_run(triggered_by="test", trigger_type="test", total_sources=1)
    result = asyncio.run(service.run(run_id, (SourceSyncSpec("test-source", {}),)))
    source = result["sources"][0]
    assert result["status"] == source["status"] == "failed"
    assert connector.calls == 1
    assert source["items_failed"] == 20
    assert source["pages_scanned"] == 1 and not source["complete_source_run"]
    assert source["items_archived"] == 0
    assert "429" in source["error"]


@pytest.mark.parametrize("title,category,negative", [
    ("Автомобиль МАЗ", "real_estate", True),
    ("Право требования, залог — квартира", "real_estate", True),
    ("Право аренды земельного участка", "land", True),
    ("Объект", "other", False),
])
def test_rejected_refresh_excludes_existing_copy_only_with_positive_evidence(sessions, title, category, negative):
    connector = FakeConnector([[lot("old-property")]])
    service = NationwideIngestionService(sessions, connector_factory=lambda _: connector)
    specs = (SourceSyncSpec("test-source", {}, reconcile_missing=False),)
    first = service.create_run(triggered_by="test", trigger_type="manual", total_sources=1)
    asyncio.run(service.run(first, specs))
    with sessions() as session:
        row = session.scalar(select(ProcessedLot))
        row.review_status, row.rating = "approved", 8.5
        session.add(LotNote(lot_id=row.id, user_id="owner", content="Keep this note"))
        session.commit()
    candidate = lot("old-property")
    candidate.title, candidate.category = title, category
    if not negative:
        candidate.description, candidate.address, candidate.cadastral_number = "", None, None
    connector.pages = [[candidate]]
    previous_evidence_time = None
    for _ in (1, 2):
        run_id = service.create_run(triggered_by="test", trigger_type="manual", total_sources=1)
        result = asyncio.run(service.run(run_id, specs))
        assert result["sources"][0]["items_rejected"] == 1
        with sessions() as session:
            row = session.scalar(select(ProcessedLot))
            source = session.scalar(select(SourceLot))
            assert row.review_status == "approved" and row.rating == 8.5
            assert session.scalar(select(LotNote.content)) == "Keep this note"
            assert (source.raw_data.get("source_sale_eligibility") is False) is negative
            if negative:
                stamp = source.raw_data["source_sale_eligibility_evidence"]["checked_at_utc"]
                if previous_evidence_time is not None:
                    assert stamp == previous_evidence_time
                previous_evidence_time = stamp
                assert source.last_sync_run_id == run_id


def test_missing_lot_archives_only_after_two_complete_successful_runs(sessions) -> None:
    service = NationwideIngestionService(sessions)
    run_with(service, FakeConnector([[lot()]]))
    run_with(service, FakeConnector([[]]))
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None and row.is_archived is False
        assert row.missing_successful_runs == 1

    _, third = run_with(service, FakeConnector([[]]))
    assert third["sources"][0]["items_archived"] == 1
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None and row.is_archived is True
        assert row.archive_reason == "missing_after_two_complete_syncs"


def test_auction_start_does_not_archive_lot_and_explicit_closed_status_does(sessions) -> None:
    now = datetime(2026, 8, 24, 12, 0)
    with sessions() as session:
        old_processed = ProcessedLot(
            external_id="expiring",
            source="test",
            source_system="test",
            title="Лот",
            description="",
            category="land",
            auction_status="active",
        )
        current_processed = ProcessedLot(
            external_id="current",
            source="test",
            source_system="test",
            title="Лот",
            description="",
            category="land",
            auction_status="active",
        )
        session.add_all([old_processed, current_processed])
        session.flush()
        old_processed.review_status = "approved"
        session.add(
            LotGeoSnapshot(
                lot_id=old_processed.id,
                geo_source="nspd",
                geo_method="cadastral",
                geo_confidence="high",
                centroid_lat=57.6261,
                centroid_lon=39.8845,
            )
        )
        session.add_all(
            [
                LotNote(lot_id=old_processed.id, user_id="operator", content="keep"),
                Watchlist(lot_id=old_processed.id, user_id="operator"),
            ]
        )
        # The active cross-source card was previously deduplicated under the
        # older primary.  Closing that primary must promote this sibling or
        # MapDataset would filter both rows out.
        current_processed.duplicate_of_id = old_processed.id
        canonical = CanonicalLot(
            canonical_key="expiration-test",
            legacy_processed_lot_id=old_processed.id,
            title="Лот",
            category="land",
        )
        session.add(canonical)
        session.flush()
        session.add_all(
            [
                SourceLot(
                    canonical_lot_id=canonical.id,
                    processed_lot_id=old_processed.id,
                    source_system="old-source",
                    external_id="old",
                    title="Лот",
                    category="land",
                    source_status="closed",
                    auction_at=now - timedelta(minutes=16),
                ),
                SourceLot(
                    canonical_lot_id=canonical.id,
                    processed_lot_id=current_processed.id,
                    source_system="current-source",
                    external_id="current",
                    title="Лот",
                    category="land",
                    source_status="active",
                    auction_at=now - timedelta(minutes=14),
                ),
            ]
        )
        session.commit()

    service = NationwideIngestionService(sessions)
    assert service._expire_elapsed_auctions(now=now) == 1
    with sessions() as session:
        rows = {row.external_id: row for row in session.scalars(select(SourceLot)).all()}
        processed = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "current"))
        expired = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "expiring"))
        assert rows["old"].archive_reason == "explicit_source_status_closed"
        assert rows["current"].is_active is True
        assert processed is not None and processed.is_archived is False and processed.duplicate_of_id is None
        assert processed.review_status == "approved"
        assert processed.current_geo_lat == pytest.approx(57.6261)
        assert processed.current_geo_lon == pytest.approx(39.8845)
        assert processed.current_geo_source == "nspd"
        assert processed.current_geo_confidence == "high"
        assert expired is not None and expired.is_archived is True and expired.duplicate_of_id == processed.id
        assert session.scalar(select(LotNote.lot_id)) == processed.id
        assert session.scalar(select(Watchlist.lot_id)) == processed.id

    assert service._expire_elapsed_auctions(now=now + timedelta(minutes=2)) == 0
    with sessions() as session:
        processed = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "current"))
        assert processed is not None and processed.is_archived is False
        current = session.scalar(select(SourceLot).where(SourceLot.external_id == "current"))
        assert current is not None and current.is_active is True


def test_promote_active_projection_releases_stale_canonical_legacy_owner(sessions) -> None:
    with sessions() as session:
        archived = ProcessedLot(
            external_id="archived-primary",
            source="old-source",
            source_system="old-source",
            title="Old",
            description="",
            category="land",
            auction_status="expired",
            is_archived=True,
        )
        active = ProcessedLot(
            external_id="active-projection",
            source="new-source",
            source_system="new-source",
            title="New",
            description="",
            category="land",
            auction_status="active",
            is_archived=False,
        )
        session.add_all([archived, active])
        session.flush()

        target = CanonicalLot(
            canonical_key="target-canonical",
            legacy_processed_lot_id=archived.id,
            title="Target",
            category="land",
        )
        stale_owner = CanonicalLot(
            canonical_key="stale-owner",
            legacy_processed_lot_id=active.id,
            title="Stale",
            category="land",
        )
        session.add_all([target, stale_owner])
        session.flush()
        session.add(
            SourceLot(
                canonical_lot_id=target.id,
                processed_lot_id=archived.id,
                source_system="old-source",
                external_id="archived-primary",
            )
        )
        session.flush()

        _promote_active_projection(
            session,
            archived_primary=archived,
            active_projection=active,
        )
        session.flush()
        session.commit()

    with sessions() as session:
        target = session.scalar(select(CanonicalLot).where(CanonicalLot.canonical_key == "target-canonical"))
        stale_owner = session.scalar(select(CanonicalLot).where(CanonicalLot.canonical_key == "stale-owner"))
        assert target is not None and target.legacy_processed_lot_id == active.id
        assert stale_owner is not None and stale_owner.legacy_processed_lot_id is None


def test_public_offer_is_not_archived_at_intermediate_stage_boundary(sessions) -> None:
    now = datetime(2026, 9, 21, 12, 0)
    with sessions() as session:
        processed = ProcessedLot(
            external_id="public-offer",
            source="test",
            source_system="test",
            title="Лот",
            description="",
            category="land",
            auction_status="active",
        )
        session.add(processed)
        session.flush()
        canonical = CanonicalLot(
            canonical_key="public-offer-test",
            legacy_processed_lot_id=processed.id,
            title="Лот",
            category="land",
        )
        session.add(canonical)
        session.flush()
        session.add(
            SourceLot(
                canonical_lot_id=canonical.id,
                processed_lot_id=processed.id,
                source_system="tbankrot.ru",
                external_id="tbankrot:7991236",
                title="Лот",
                category="land",
                source_status="active",
                auction_type="public_offer",
                next_price_reduction_at=now - timedelta(days=7),
                public_offer_schedule=[
                    {"starts_at": "2026-09-08T10:00:00", "ends_at": "2026-09-14T10:00:00", "price": 4_500_000},
                    {"starts_at": "2026-09-14T10:00:00", "ends_at": "2026-09-21T10:00:00", "price": 4_275_000},
                    {"starts_at": "2026-09-21T10:00:00", "ends_at": "2026-09-28T10:00:00", "price": 4_050_000},
                ],
            )
        )
        session.commit()

    service = NationwideIngestionService(sessions)

    assert service._expire_elapsed_auctions(now=now) == 0
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None and row.is_active is True and row.is_archived is False


def test_elapsed_public_offer_schedule_requires_terminal_source_status(sessions) -> None:
    now = datetime(2026, 9, 29, 12, 0)
    with sessions() as session:
        processed = ProcessedLot(
            external_id="ended-public-offer",
            source="test",
            source_system="test",
            title="Лот",
            description="",
            category="land",
            auction_status="active",
        )
        session.add(processed)
        session.flush()
        canonical = CanonicalLot(
            canonical_key="ended-public-offer-test",
            legacy_processed_lot_id=processed.id,
            title="Лот",
            category="land",
        )
        session.add(canonical)
        session.flush()
        session.add(
            SourceLot(
                canonical_lot_id=canonical.id,
                processed_lot_id=processed.id,
                source_system="test",
                external_id="ended",
                title="Лот",
                category="land",
                source_status="active",
                auction_type="public_offer",
                public_offer_schedule=[
                    {"starts_at": "2026-09-14T10:00:00", "ends_at": "2026-09-21T10:00:00", "price": 100},
                    {"starts_at": "2026-09-21T10:00:00", "ends_at": "2026-09-28T10:00:00", "price": 90},
                ],
            )
        )
        session.commit()

    service = NationwideIngestionService(sessions)

    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None
        complete = row.public_offer_schedule
        row.public_offer_schedule = [*complete, {"ends_at": None}]
        session.commit()
    assert service._expire_elapsed_auctions(now=now) == 0
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None and row.is_active
        row.public_offer_schedule = complete
        session.commit()
    assert service._expire_elapsed_auctions(now=now) == 0
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None and row.is_active and not row.is_archived
        row.source_status = "closed"
        session.commit()
    assert service._expire_elapsed_auctions(now=now) == 1
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None and row.is_archived is True
        assert row.archive_reason == "explicit_source_status_closed"


def test_source_fingerprint_detects_schedule_and_gallery_changes() -> None:
    row = SourceLot(
        canonical_lot_id=1,
        source_system="test-source",
        external_id="one",
        title="Лот",
        public_offer_schedule=[{"price": 100}],
        next_interval_price=90,
        raw_data={"image_urls": ["https://example.test/one.jpg"]},
    )
    original = NationwideIngestionService._source_fingerprint(row)

    row.public_offer_schedule = [{"price": 90}]
    assert NationwideIngestionService._source_fingerprint(row) != original

    row.public_offer_schedule = [{"price": 100}]
    row.raw_data = {"image_urls": ["https://example.test/two.jpg"]}
    assert NationwideIngestionService._source_fingerprint(row) != original


def test_failed_source_never_increments_missing_or_archives(sessions) -> None:
    service = NationwideIngestionService(sessions)
    run_with(service, FakeConnector([[lot()]]))
    _, result = run_with(service, FakeConnector(error=TimeoutError("source unavailable")))

    assert result["status"] == "failed"
    assert result["sources"][0]["complete_source_run"] is False
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None and row.is_archived is False
        assert row.missing_successful_runs == 0


def test_fast_discovery_never_reconciles_missing_rows(sessions) -> None:
    service = NationwideIngestionService(sessions)
    run_with(service, FakeConnector([[lot("existing")]]))
    service.connector_factory = lambda _source: FakeConnector([[]])
    run_id = service.create_run(triggered_by="admin", trigger_type="manual_fast", total_sources=1)
    result = asyncio.run(
        service.run(
            run_id,
            (SourceSyncSpec("test-source", {}, reconcile_missing=False, max_batches=1),),
        )
    )

    assert result["sources"][0]["status"] == "success"
    assert result["sources"][0]["complete_source_run"] is False
    assert result["sources"][0]["items_archived"] == 0
    with sessions() as session:
        row = session.scalar(select(SourceLot))
        assert row is not None and row.missing_successful_runs == 0 and row.is_archived is False
        source_run = session.scalar(
            select(LotSyncSourceRun).where(
                LotSyncSourceRun.sync_run_id == run_id,
                LotSyncSourceRun.source_system == "test-source",
            )
        )
        assert source_run is not None
        assert source_run.duration_ms is not None and source_run.duration_ms >= 0



def test_operator_nonreconciling_requires_last_page_and_does_not_archive(sessions) -> None:
    service = NationwideIngestionService(sessions)
    service.connector_factory = lambda _source: FakeConnector([[lot("first")], [lot("second")]])
    run_id = service.create_run(triggered_by="operator", trigger_type="manual_etp", total_sources=1)
    result = asyncio.run(service.run(run_id, (
        SourceSyncSpec(
            "test-source", {}, reconcile_missing=False,
            max_batches=1, require_source_end=True,
        ),
    )))
    source = result["sources"][0]
    assert source["status"] == "failed"
    assert source["complete_source_run"] is False
    assert source["items_archived"] == 0
    assert "page limit exhausted before last page" in source["error"]
    with sessions() as session:
        first = session.scalar(select(SourceLot).where(SourceLot.external_id == "first"))
        assert first is not None
        assert first.is_archived is False


def test_operator_nonreconciling_accepts_proven_last_page(sessions) -> None:
    service = NationwideIngestionService(sessions)
    service.connector_factory = lambda _source: FakeConnector([[lot("first")], [lot("second")]])
    run_id = service.create_run(triggered_by="operator", trigger_type="manual_etp", total_sources=1)
    result = asyncio.run(service.run(run_id, (
        SourceSyncSpec(
            "test-source", {}, reconcile_missing=False,
            max_batches=2, require_source_end=True,
        ),
    )))
    source = result["sources"][0]
    assert source["status"] == "success"
    assert source["pages_scanned"] == 2
    assert source["items_archived"] == 0
    # Intentionally no claim of complete reconciliable inventory.
    assert source["complete_source_run"] is False

def test_fast_source_specs_are_bounded_and_gis_uses_overlap_date() -> None:
    specs = fast_source_specs(gis_publish_date_from="2026-08-22")

    assert len(specs) == 25
    assert len({spec.source_id for spec in specs}) == 25
    assert {"m-ets.ru", "cdtrf.ru", "nistp.ru", "fedresurs.ru"} <= {spec.source_id for spec in specs}
    fedresurs, = (spec for spec in specs if spec.source_id == "fedresurs.ru")
    assert fedresurs.filters.full_catalogue is False
    assert all(spec.reconcile_missing is False and spec.max_batches == 1 for spec in specs)
    assert specs[0].filters.publish_date_from == "2026-08-22"


def test_source_full_specs_walk_bidexpert_without_missing_reconciliation() -> None:
    specs = source_full_specs("bidexpert.ru")
    assert len(specs) == 1
    assert specs[0].source_id == "bidexpert.ru"
    assert specs[0].reconcile_missing is False
    assert specs[0].require_source_end is True
    assert specs[0].max_batches is None


def test_source_full_specs_reject_unknown_source() -> None:
    with pytest.raises(ValueError, match="Unsupported source-only"):
        source_full_specs("unknown.example")


def test_incomplete_connector_cannot_reconcile_missing(sessions) -> None:
    class IncompleteConnector(FakeConnector):
        safe_for_reconciliation = False

        async def search(self, filters, cursor=None):
            raise AssertionError("search must not run before the reconciliation gate")

    service = NationwideIngestionService(
        sessions, connector_factory=lambda _source_id: IncompleteConnector([])
    )
    run_id = service.create_run(triggered_by="test", trigger_type="manual", total_sources=1)
    result = asyncio.run(service._sync_source(
        run_id, SourceSyncSpec("incomplete-etp", {}, reconcile_missing=True)
    ))
    assert result.status == "failed"
    assert "reconciliation is forbidden" in (result.error or "")


def test_fast_sources_execute_concurrently(sessions, monkeypatch) -> None:
    service = NationwideIngestionService(sessions)

    # Test the concurrency property, not the wall-clock speed of SQLite
    # plus an overloaded shared CI runner. Sequential execution cannot
    # satisfy this barrier and deterministically fails the 5s timeout.
    entered: set[str] = set()
    all_entered = asyncio.Event()

    async def delayed(_run_id, spec):
        entered.add(spec.source_id)
        if len(entered) == 2:
            all_entered.set()
        await asyncio.wait_for(all_entered.wait(), timeout=5.0)
        return SourceSyncResult(source_system=spec.source_id, status="success")

    monkeypatch.setattr(service, "_sync_source", delayed)
    specs = (
        SourceSyncSpec("source-a", {}, reconcile_missing=False, max_batches=1),
        SourceSyncSpec("source-b", {}, reconcile_missing=False, max_batches=1),
    )
    run_id = service.create_run(triggered_by="admin", trigger_type="manual_fast", total_sources=2)
    result = asyncio.run(service.run(run_id, specs))
    assert entered == {"source-a", "source-b"}
    assert result["status"] == "success"


def test_slow_source_request_renews_lease_before_page_completion(sessions, monkeypatch) -> None:
    class SlowConnector(FakeConnector):
        async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
            await asyncio.sleep(0.03)
            return await super().search(filters, cursor)

    service = NationwideIngestionService(sessions, connector_factory=lambda _source: SlowConnector([[lot()]]))
    service._lease_heartbeat_interval_seconds = 0.01
    renewals: list[str] = []

    # This test exercises event-loop heartbeat renewal around a slow upstream
    # request. Keep the independent watchdog passive so SQLite StaticPool is
    # not accessed concurrently from two threads, which would make the unit
    # test timing-dependent even though production uses PostgreSQL.
    def passive_watchdog(_run_id, stop_event, _stall_event) -> None:
        stop_event.wait()

    monkeypatch.setattr(service, "_lease_watchdog", passive_watchdog)
    monkeypatch.setattr(service, "_heartbeat", lambda run_id: renewals.append(run_id))
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)

    result = asyncio.run(service.run(run_id, (SourceSyncSpec("test-source", {}),)))

    assert result["status"] == "success"
    assert renewals.count(run_id) >= 3


def test_watchdog_renews_lease_while_event_loop_is_blocked(sessions, monkeypatch) -> None:
    service = NationwideIngestionService(sessions)
    service._lease_heartbeat_interval_seconds = 0.01
    renewals: list[str] = []

    async def blocked_run(_run_id: str, _specs: tuple[SourceSyncSpec, ...]) -> dict:
        # Observe the watchdog while the event loop stays blocked. Fixed 50 ms
        # sleeps were shorter than a few Windows scheduler ticks under load.
        deadline = time.monotonic() + 2.0
        while len(renewals) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(renewals) >= 3
        return {"status": "success", "sources": []}

    monkeypatch.setattr(service, "_heartbeat", lambda run_id: renewals.append(run_id))
    monkeypatch.setattr(service, "_run_active", blocked_run)
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)

    result = asyncio.run(service.run(run_id, (SourceSyncSpec("test-source", {}),)))

    assert result["status"] == "success"
    assert renewals.count(run_id) >= 3
    with sessions() as session:
        run = session.get(LotSyncRun, run_id)
        assert run is not None
        assert run.status == "success"
        assert run.lease_expires_at is None


def test_mark_running_refreshes_lease_and_finished_run_cannot_be_resurrected(sessions) -> None:
    service = NationwideIngestionService(sessions, lease_minutes=10)
    run_id = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    with sessions() as session:
        run = session.get(LotSyncRun, run_id)
        assert run is not None
        run.lease_expires_at = datetime(2000, 1, 1)
        session.commit()

    service._mark_run_running(run_id)

    with sessions() as session:
        run = session.get(LotSyncRun, run_id)
        assert run is not None
        assert run.status == "running"
        assert run.lease_expires_at is not None
        assert run.lease_expires_at > utc_now()
        run.status = "success"
        run.lease_expires_at = None
        session.commit()

    service._heartbeat(run_id)

    with sessions() as session:
        run = session.get(LotSyncRun, run_id)
        assert run is not None
        assert run.status == "success"
        assert run.lease_expires_at is None


def test_regional_run_does_not_reconcile_lots_outside_its_scope(sessions) -> None:
    service = NationwideIngestionService(sessions)
    run_with(service, FakeConnector([[lot("yaroslavl"), lot("moscow", region_code="77")]]))
    service.connector_factory = lambda _source: FakeConnector([[]])
    for _ in range(2):
        run_id = service.create_run(triggered_by="admin", trigger_type="pilot", total_sources=1)
        asyncio.run(
            service.run(
                run_id,
                (SourceSyncSpec("test-source", {}, archive_region_code="76"),),
            )
        )

    with sessions() as session:
        rows = {row.external_id: row for row in session.scalars(select(SourceLot)).all()}
        assert rows["yaroslavl"].is_archived is True
        assert rows["moscow"].is_archived is False
        assert rows["moscow"].missing_successful_runs == 0


def test_cardinality_collapse_is_not_treated_as_complete_source_run(sessions) -> None:
    service = NationwideIngestionService(sessions)
    baseline = [lot(f"lot-{index}") for index in range(20)]
    run_with(service, FakeConnector([baseline]))

    _, result = run_with(service, FakeConnector([[baseline[0]]]))

    source = result["sources"][0]
    assert source["status"] == "failed"
    assert source["complete_source_run"] is False
    assert "coverage guard" in source["error"]
    with sessions() as session:
        rows = session.scalars(select(SourceLot)).all()
        assert all(row.is_archived is False for row in rows)
        assert all(row.missing_successful_runs == 0 for row in rows)


def test_torgi_russia_repeatable_collapse_requires_one_guard_failure_then_two_complete_runs(sessions) -> None:
    source_id = "torgi-russia.ru"

    def source_lot(index: int) -> NormalizedLot:
        item = lot(f"torgi-russia:{index}")
        item.source = "torgi-russia"
        item.source_system = source_id
        return item

    def run_source(service: NationwideIngestionService, items: list[NormalizedLot]) -> dict:
        service.connector_factory = lambda _source: FakeConnector([items])
        run_id = service.create_run(triggered_by="admin", trigger_type="manual_source_full", total_sources=1)
        return asyncio.run(service.run(run_id, (SourceSyncSpec(source_id, {}),)))

    service = NationwideIngestionService(sessions)
    baseline = [source_lot(index) for index in range(50)]
    reduced = baseline[:24]
    assert run_source(service, baseline)["status"] == "success"

    first = run_source(service, reduced)
    assert first["status"] == "failed"

    second = run_source(service, reduced)
    assert second["status"] == "success"
    assert second["sources"][0]["complete_source_run"] is True
    assert second["sources"][0]["items_archived"] == 0
    with sessions() as session:
        missing = session.scalars(
            select(SourceLot).where(SourceLot.external_id.not_in({item.external_id for item in reduced}))
        ).all()
        assert len(missing) == 26
        assert all(row.missing_successful_runs == 1 and row.is_archived is False for row in missing)

    third = run_source(service, reduced)
    assert third["status"] == "success"
    assert third["sources"][0]["items_archived"] == 26
    with sessions() as session:
        archived = session.scalars(select(SourceLot).where(SourceLot.is_archived.is_(True))).all()
        assert len(archived) == 26
        assert all(row.archive_reason == "missing_after_two_complete_syncs" for row in archived)


def test_torgi_russia_repeatable_collapse_rejects_unstable_cardinality(sessions) -> None:
    source_id = "torgi-russia.ru"

    def source_lot(index: int) -> NormalizedLot:
        item = lot(f"torgi-russia:{index}")
        item.source = "torgi-russia"
        item.source_system = source_id
        return item

    def run_source(service: NationwideIngestionService, items: list[NormalizedLot]) -> dict:
        service.connector_factory = lambda _source: FakeConnector([items])
        run_id = service.create_run(triggered_by="admin", trigger_type="manual_source_full", total_sources=1)
        return asyncio.run(service.run(run_id, (SourceSyncSpec(source_id, {}),)))

    service = NationwideIngestionService(sessions)
    baseline = [source_lot(index) for index in range(50)]
    assert run_source(service, baseline)["status"] == "success"
    assert run_source(service, baseline[:24])["status"] == "failed"

    unstable = run_source(service, baseline[:20])
    assert unstable["status"] == "failed"
    assert unstable["sources"][0]["complete_source_run"] is False
    assert "coverage guard" in unstable["sources"][0]["error"]


def test_yaroslavl_pilot_builds_three_region_scoped_sources() -> None:
    specs = regional_source_specs(region_code="76", region_name="Ярославская область")

    assert tuple(spec.source_id for spec in specs) == (
        "torgi.gov.ru",
        "tbankrot.ru",
        "lot-online.ru",
    )
    assert all(spec.archive_region_code == "76" for spec in specs)
    assert specs[0].filters.subject_rf == "76"
    assert specs[1].filters.region is not None
    assert specs[2].filters.region_feature == "Ярославская область"


def test_active_database_lease_prevents_duplicate_full_sync(sessions) -> None:
    service = NationwideIngestionService(sessions)
    first = service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    with pytest.raises(SyncAlreadyRunningError) as exc_info:
        service.create_run(triggered_by="admin", trigger_type="manual", total_sources=1)
    assert exc_info.value.run_id == first
    with sessions() as session:
        assert session.get(LotSyncRun, first).status == "queued"


def test_orchestration_failure_finalizes_run_and_releases_lease(sessions) -> None:
    service = NationwideIngestionService(sessions)
    run_id = service.create_run(
        triggered_by="test", trigger_type="manual", total_sources=2
    )

    result = asyncio.run(
        service.run(
            run_id,
            (
                SourceSyncSpec("duplicate-source", {}),
                SourceSyncSpec("duplicate-source", {}),
            ),
        )
    )

    assert result["status"] == "failed"
    assert "duplicate source_id" in result["error"]
    with sessions() as session:
        run = session.get(LotSyncRun, run_id)
        assert run is not None
        assert run.status == "failed"
        assert run.finished_at is not None
        assert run.lease_expires_at is None


def test_database_constraint_prevents_two_active_sync_runs(sessions) -> None:
    now = datetime.now()
    with sessions() as session:
        session.add(
            LotSyncRun(
                id="active-1",
                trigger_type="manual",
                status="queued",
                total_sources=1,
                lease_expires_at=now + timedelta(minutes=5),
            )
        )
        session.commit()

    with sessions() as session:
        session.add(
            LotSyncRun(
                id="active-2",
                trigger_type="scheduled",
                status="running",
                total_sources=1,
                lease_expires_at=now + timedelta(minutes=5),
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_expired_sync_run_is_failed_before_replacement(sessions) -> None:
    with sessions() as session:
        session.add(
            LotSyncRun(
                id="expired",
                trigger_type="manual",
                status="running",
                total_sources=3,
                lease_expires_at=datetime(2000, 1, 1),
            )
        )
        session.flush()
        for state in ("queued", "running", "success"):
            session.add(LotSyncSourceRun(
                sync_run_id="expired", source_system=state, status=state,
                items_seen=42, complete_source_run=state == "success",
            ))
        session.commit()

    replacement = NationwideIngestionService(sessions).create_run(
        triggered_by="admin", trigger_type="manual", total_sources=1
    )

    with sessions() as session:
        expired = session.get(LotSyncRun, "expired")
        assert expired.status == "failed"
        assert expired.finished_at is not None
        children = {s.source_system: s for s in session.scalars(select(LotSyncSourceRun))}
        for state in ("queued", "running"):
            assert children[state].status == "failed"
            assert children[state].finished_at == expired.finished_at
            assert children[state].items_seen == 42
            assert not children[state].complete_source_run
        assert children["success"].status == "success"
        assert children["success"].complete_source_run
        assert session.get(LotSyncRun, replacement).status == "queued"


def test_p14_unknown_revokes_legacy_active_projection(sessions) -> None:
    current = lot("p14-legacy")
    with sessions.begin() as session:
        persist_lot(session, current)
    uncertain = lot("p14-legacy")
    uncertain.auction_status = "unknown"
    with sessions.begin() as session:
        persist_lot(session, uncertain)
    with sessions() as session:
        primary = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "p14-legacy"))
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == "p14-legacy"))
        assert primary.auction_status == "unknown"
        assert source.source_status == "unknown"
        assert source.is_active is False
        assert source.archive_reason == "source_status_unverified"
        histories = session.scalars(
            select(LotStatusHistory).where(LotStatusHistory.lot_id == primary.id).order_by(LotStatusHistory.id)
        ).all()
        assert [entry.new_status for entry in histories] == ["active", "unknown"]


def test_p14_unknown_does_not_unarchive_closed_legacy_projection(sessions) -> None:
    closed = lot("p14-closed")
    closed.auction_status = "closed"
    uncertain = lot("p14-closed")
    uncertain.auction_status = "unknown"
    with sessions.begin() as session:
        persist_lot(session, lot("p14-closed"))
        persist_lot(session, closed)
        persist_lot(session, uncertain)
    with sessions() as session:
        primary = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "p14-closed"))
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == "p14-closed"))
        assert primary.auction_status == "unknown"
        assert primary.is_archived is True
        assert source.is_active is False
        assert source.is_archived is True


def test_p14_unknown_revokes_batch_active_projection(sessions) -> None:
    active = lot("p14-batch")
    unknown = lot("p14-batch")
    unknown.auction_status = "unknown"
    with sessions.begin() as session:
        persist_changed_lots_batch(session, [active], "p14-run-1")
    with sessions.begin() as session:
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == "p14-batch"))
        persist_changed_lots_batch(
            session, [unknown], "p14-run-2", existing_sources={"p14-batch": source}
        )
    with sessions() as session:
        primary = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "p14-batch"))
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == "p14-batch"))
        assert primary.auction_status == "unknown"
        assert source.source_status == "unknown"
        assert source.is_active is False
        assert source.is_archived is False
        assert source.archive_reason == "source_status_unverified"
        statuses = session.scalars(
            select(LotStatusHistory).where(LotStatusHistory.lot_id == primary.id).order_by(LotStatusHistory.id)
        ).all()
        assert [entry.new_status for entry in statuses] == ["active", "unknown"]


def test_p14_normalize_explicit_cancel_and_archive_into_closed() -> None:
    assert normalize_status("Отменён") == "closed"
    assert normalize_status("Архив") == "closed"
    assert normalize_status("expired") == "closed"
    assert normalize_status("unknown") == "unknown"



def test_p14_new_confirmed_active_can_restore_unknown_batch_source(sessions) -> None:
    original = lot("p14-reopen")
    uncertain = lot("p14-reopen")
    uncertain.auction_status = "unknown"
    confirmed = lot("p14-reopen")
    with sessions.begin() as session:
        persist_changed_lots_batch(session, [original], "p14-1")
    with sessions.begin() as session:
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == original.external_id))
        persist_changed_lots_batch(session, [uncertain], "p14-2", existing_sources={original.external_id: source})
    with sessions.begin() as session:
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == original.external_id))
        persist_changed_lots_batch(session, [confirmed], "p14-3", existing_sources={original.external_id: source})
    with sessions() as session:
        projection = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == original.external_id))
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == original.external_id))
        assert projection.auction_status == "active"
        assert source.source_status == "active"
        assert source.is_active is True and source.is_archived is False
        assert source.archive_reason is None
        assert [row.new_status for row in session.scalars(
            select(LotStatusHistory).where(LotStatusHistory.lot_id == projection.id).order_by(LotStatusHistory.id)
        ).all()] == ["active", "unknown", "active"]



def test_scheduled_nistp_persists_only_independently_verified_active_lots(sessions) -> None:
    """A leaked terminal row and a missing shared-trade section never enter DB."""
    class NistpConnector(FakeConnector):
        source_id = "nistp.ru"
        capabilities = frozenset({"search", "detail_enrichment"})

        def __init__(self) -> None:
            super().__init__()
            self.detail_attempts: list[str] = []

        @staticmethod
        def item(external_id: str, *, status: str = "Прием заявок") -> NormalizedLot:
            candidate = lot(external_id)
            candidate.source = "nistp"
            candidate.source_system = "nistp.ru"
            candidate.auction_status = "active"
            candidate.lot_url = "https://nistp.ru/bankrot/trade_view.php?trade_nid=502957"
            candidate.source_url = candidate.lot_url
            candidate.raw_data = {
                "region_code": "76",
                "trade_id": "72113-ОАОФ",
                "lot_number": external_id.rsplit(":", 1)[-1],
                "catalogue_source_status_text": status,
            }
            return candidate

        async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
            return ConnectorPage(items=[
                self.item("nistp.ru:502957:4"),
                self.item("nistp.ru:502379:259"),  # no individual section
                self.item("nistp.ru:502957:5", status="Торги завершены"),
                self.item("nistp.ru:502957:6", status="Неизвестно"),
                self.item("nistp.ru:502957:7"),  # over the per-page attempt cap
            ])

        async def enrich_lot(self, item: NormalizedLot) -> NormalizedLot:
            self.detail_attempts.append(item.external_id)
            if item.external_id == "nistp.ru:502379:259":
                raise ValueError("requested_lot_missing_in_trade_card")
            item.detail_level = "detail"
            item.raw_data.update({
                "detail_enrichment_status": "success",
                "individual_lot_identity_verified": True,
                "detail_start_price_verified": True,
                "detail_status_normalized": "active",
            })
            return item

    connector = NistpConnector()
    service = NationwideIngestionService(
        sessions, connector_factory=lambda _source: connector,
    )
    run_id = service.create_run(
        triggered_by="test", trigger_type="manual", total_sources=1,
    )
    output = asyncio.run(service.run(run_id, (
        SourceSyncSpec(
            "nistp.ru", {}, reconcile_missing=False, max_batches=5,
            max_detail_attempts_per_page=2,
        ),
    )))
    source = output["sources"][0]
    assert connector.detail_attempts == [
        "nistp.ru:502957:4", "nistp.ru:502379:259",
    ]
    assert source["items_inserted"] == 1
    assert source["items_failed"] == 0
    assert source["items_rejected"] == 1
    assert source["items_archived"] == 0
    assert source["complete_source_run"] is False
    with sessions() as session:
        rows = session.scalars(select(SourceLot)).all()
        assert [row.external_id for row in rows] == ["nistp.ru:502957:4"]
        assert rows[0].raw_data["individual_lot_identity_verified"] is True
        assert rows[0].raw_data["detail_status_normalized"] == "active"


def test_scheduled_nistp_rejects_unknown_detail_status_even_if_listing_active(sessions) -> None:
    class UnprovenNistp(FakeConnector):
        source_id = "nistp.ru"
        capabilities = frozenset({"search", "detail_enrichment"})

        async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
            value = lot("nistp.ru:502957:4")
            value.source = "nistp"
            value.source_system = "nistp.ru"
            value.raw_data = {
                "catalogue_source_status_text": "Прием заявок",
                "trade_id": "72113-ОАОФ",
            }
            return ConnectorPage(items=[value])

        async def enrich_lot(self, item: NormalizedLot) -> NormalizedLot:
            item.detail_level = "detail"
            item.raw_data.update({
                "detail_enrichment_status": "success",
                "individual_lot_identity_verified": True,
                "detail_start_price_verified": True,
                "detail_status_normalized": "unknown",
            })
            return item

    service = NationwideIngestionService(
        sessions, connector_factory=lambda _source: UnprovenNistp(),
    )
    run_id = service.create_run(triggered_by="test", trigger_type="manual", total_sources=1)
    output = asyncio.run(service.run(run_id, (
        SourceSyncSpec("nistp.ru", {}, reconcile_missing=False, max_batches=5),
    )))
    assert output["sources"][0]["items_seen"] == 0
    assert output["sources"][0]["items_failed"] == 0
    assert output["sources"][0]["items_rejected"] == 1
    with sessions() as session:
        assert session.scalars(select(SourceLot)).all() == []


def test_scheduled_nistp_detail_cap_fails_closed_on_bad_configuration(sessions) -> None:
    class OneNistp(FakeConnector):
        source_id = "nistp.ru"

        async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
            item = lot("nistp.ru:502957:4")
            item.source = "nistp"
            item.source_system = "nistp.ru"
            item.raw_data["catalogue_source_status_text"] = "Прием заявок"
            return ConnectorPage(items=[item])

    service = NationwideIngestionService(
        sessions, connector_factory=lambda _source: OneNistp(),
    )
    run_id = service.create_run(triggered_by="test", trigger_type="manual", total_sources=1)
    output = asyncio.run(service.run(run_id, (
        SourceSyncSpec(
            "nistp.ru", {}, reconcile_missing=False, max_batches=5,
            max_detail_attempts_per_page=6,
        ),
    )))
    assert output["sources"][0]["status"] == "failed"
    with sessions() as session:
        assert session.scalars(select(SourceLot)).all() == []


def test_quarantined_source_record_finishes_partial_and_skips_archival(sessions) -> None:
    with sessions() as session:
        persist_lot(session, lot("existing-not-seen"), isolate_source=True)
        session.commit()

    class ConnectorWithQuarantine(FakeConnector):
        source_id = "test-source"

        async def search(self, filters, cursor: str | None = None) -> ConnectorPage:
            return ConnectorPage(
                items=[lot("valid-new")],
                next_cursor=None,
                metadata={
                    "quarantined_records": 1,
                    "quarantine_reasons": {"empty_title": 1},
                    "quarantine_samples": [{
                        "external_id": "broken-1",
                        "reason": "empty_title",
                        "record_sha256": "a" * 64,
                        "recovery_failure": "RuntimeError",
                    }],
                    "complete_source_inventory": False,
                    "safe_for_archival": False,
                },
            )

    service = NationwideIngestionService(
        sessions, connector_factory=lambda _source: ConnectorWithQuarantine(),
    )
    run_id = service.create_run(
        triggered_by="test", trigger_type="manual", total_sources=1,
    )
    output = asyncio.run(service.run(run_id, (
        SourceSyncSpec("test-source", {}, reconcile_missing=True, require_source_end=True),
    )))

    source = output["sources"][0]
    assert output["status"] == "partial"
    assert source["status"] == "partial"
    assert source["complete_source_run"] is False
    assert source["quarantined_records"] == 1
    assert source["items_rejected"] == 1
    assert source["items_archived"] == 0
    assert source["quarantine_reasons"] == {"empty_title": 1}
    with sessions() as session:
        rows = session.scalars(select(SourceLot)).all()
        assert {row.external_id for row in rows} == {"existing-not-seen", "valid-new"}


@pytest.mark.parametrize(
    "source_system",
    (
        "torgi.gov.ru",
        "lot-online.ru",
        "torgi-russia.ru",
        "bidexpert.ru",
        "m-ets.ru",
        "cdtrf.ru",
        "nistp.ru",
    ),
)
def test_all_seven_sources_quarantine_malformed_normalized_record_before_persistence(
    sessions, source_system: str,
) -> None:
    malformed = lot("broken")
    malformed.source_system = source_system
    malformed.source = source_system
    malformed.title = ""

    connector = FakeConnector([[malformed]])
    service = NationwideIngestionService(sessions, connector_factory=lambda _source: connector)
    run_id = service.create_run(
        triggered_by="test", trigger_type="manual", total_sources=1,
    )
    output = asyncio.run(service.run(
        run_id,
        (SourceSyncSpec(
            source_system, {}, reconcile_missing=False, require_source_end=True,
        ),),
    ))

    source = output["sources"][0]
    assert output["status"] == "partial"
    assert source["status"] == "partial"
    assert source["complete_source_run"] is False
    assert source["quarantined_records"] == 1
    assert source["quarantine_reasons"] == {"empty_title": 1}
    assert source["items_archived"] == 0
    with sessions() as session:
        assert session.scalars(
            select(SourceLot).where(SourceLot.source_system == source_system)
        ).all() == []


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    (
        ("external_id", "", "empty_external_id"),
        ("title", "   ", "empty_title"),
        ("source_system", "wrong-source", "source_system_mismatch"),
    ),
)
def test_normalized_quarantine_rejects_identity_contract_errors(
    sessions, field: str, value: str, reason: str,
) -> None:
    malformed = lot("broken")
    setattr(malformed, field, value)
    connector = FakeConnector([[malformed]])
    service = NationwideIngestionService(sessions, connector_factory=lambda _source: connector)
    run_id = service.create_run(
        triggered_by="test", trigger_type="manual", total_sources=1,
    )
    output = asyncio.run(service.run(
        run_id,
        (SourceSyncSpec(
            "test-source", {}, reconcile_missing=False, require_source_end=True,
        ),),
    ))

    source = output["sources"][0]
    assert source["status"] == "partial"
    assert source["quarantine_reasons"] == {reason: 1}
    with sessions() as session:
        assert session.scalars(select(SourceLot)).all() == []


def test_generic_quarantine_keeps_valid_peer_and_blocks_reconciliation(sessions) -> None:
    with sessions() as session:
        persist_lot(session, lot("existing-not-seen"), isolate_source=True)
        session.commit()

    valid = lot("valid-new")
    malformed = lot("broken")
    malformed.title = ""

    connector = FakeConnector([[valid, malformed]])
    service = NationwideIngestionService(sessions, connector_factory=lambda _source: connector)
    run_id = service.create_run(
        triggered_by="test", trigger_type="manual", total_sources=1,
    )
    output = asyncio.run(service.run(
        run_id,
        (SourceSyncSpec(
            "test-source", {}, reconcile_missing=True, require_source_end=True,
        ),),
    ))

    source = output["sources"][0]
    assert output["status"] == "partial"
    assert source["status"] == "partial"
    assert source["complete_source_run"] is False
    assert source["quarantined_records"] == 1
    assert source["quarantine_reasons"] == {"empty_title": 1}
    assert source["items_inserted"] == 1
    assert source["items_archived"] == 0
    with sessions() as session:
        rows = session.scalars(select(SourceLot)).all()
        assert {row.external_id for row in rows} == {"existing-not-seen", "valid-new"}


def test_four_malformed_normalized_records_fail_source_without_writes(sessions) -> None:
    broken = []
    for index in range(4):
        candidate = lot(f"broken-{index}")
        candidate.title = ""
        broken.append(candidate)

    connector = FakeConnector([broken])
    service = NationwideIngestionService(sessions, connector_factory=lambda _source: connector)
    run_id = service.create_run(
        triggered_by="test", trigger_type="manual", total_sources=1,
    )
    output = asyncio.run(service.run(
        run_id,
        (SourceSyncSpec(
            "test-source", {}, reconcile_missing=False, require_source_end=True,
        ),),
    ))

    source = output["sources"][0]
    assert output["status"] == "failed"
    assert source["status"] == "failed"
    assert "systemic malformed normalized records" in str(source["error"])
    assert source["items_archived"] == 0
    with sessions() as session:
        assert session.scalars(select(SourceLot)).all() == []


def test_mixed_source_coverage_failure_is_isolated_and_never_archives(sessions) -> None:
    service = NationwideIngestionService(sessions, max_concurrent_sources=2)

    def source_lot(source_id: str, external_id: str) -> NormalizedLot:
        item = lot(external_id)
        item.source = source_id
        item.source_system = source_id
        return item

    def run_sources(specs, pages_by_source):
        service.connector_factory = lambda source_id: FakeConnector([pages_by_source[source_id]])
        run_id = service.create_run(
            triggered_by="test", trigger_type="manual", total_sources=len(specs)
        )
        return asyncio.run(service.run(run_id, tuple(specs)))

    baseline_a = [source_lot("source-a", f"a-{index}") for index in range(20)]
    baseline_b = [source_lot("source-b", "b-existing")]
    assert run_sources(
        [SourceSyncSpec("source-a", {})], {"source-a": baseline_a}
    )["status"] == "success"
    assert run_sources(
        [SourceSyncSpec("source-b", {})], {"source-b": baseline_b}
    )["status"] == "success"

    mixed = run_sources(
        (
            SourceSyncSpec("source-a", {}, reconcile_missing=True),
            SourceSyncSpec("source-b", {}, reconcile_missing=False, max_batches=1),
        ),
        {"source-a": baseline_a[:1], "source-b": []},
    )

    by_source = {row["source_system"]: row for row in mixed["sources"]}
    assert mixed["status"] == "partial"
    assert by_source["source-a"]["status"] == "failed"
    assert by_source["source-a"]["complete_source_run"] is False
    assert "coverage guard" in by_source["source-a"]["error"]
    assert by_source["source-b"]["status"] == "success"
    assert by_source["source-b"]["complete_source_run"] is False

    with sessions() as session:
        rows_a = session.scalars(
            select(SourceLot).where(SourceLot.source_system == "source-a")
        ).all()
        row_b = session.scalar(
            select(SourceLot).where(SourceLot.source_system == "source-b")
        )
        assert rows_a and all(
            row.missing_successful_runs == 0 and row.is_archived is False
            for row in rows_a
        )
        assert row_b is not None
        assert row_b.missing_successful_runs == 0
        assert row_b.is_archived is False


def test_reconciliation_failure_rolls_back_all_missing_archive_changes(
    sessions, monkeypatch
) -> None:
    service = NationwideIngestionService(sessions)
    run_with(service, FakeConnector([[lot("first"), lot("second")]]))

    # First complete missing run only increments the two-run archival counter.
    _, first_missing = run_with(service, FakeConnector([[]]))
    assert first_missing["status"] == "success"
    with sessions() as session:
        before = session.scalars(select(SourceLot).order_by(SourceLot.external_id)).all()
        assert [row.missing_successful_runs for row in before] == [1, 1]
        assert all(row.is_archived is False for row in before)

    original = service._reconcile_processed_after_source_archive
    calls = 0

    def fail_during_archive(session, archived_source, observed_at):
        nonlocal calls
        calls += 1
        original(session, archived_source, observed_at)
        if calls == 1:
            raise RuntimeError("simulated reconciliation failure")

    monkeypatch.setattr(
        service, "_reconcile_processed_after_source_archive", fail_during_archive
    )
    _, failed = run_with(service, FakeConnector([[]]))

    source = failed["sources"][0]
    assert failed["status"] == "failed"
    assert source["status"] == "failed"
    assert source["complete_source_run"] is False
    assert "simulated reconciliation failure" in source["error"]

    with sessions() as session:
        after = session.scalars(select(SourceLot).order_by(SourceLot.external_id)).all()
        assert [row.missing_successful_runs for row in after] == [1, 1]
        assert all(row.is_active is True and row.is_archived is False for row in after)


def test_fedresurs_bulk_gate_blocks_only_source_and_preserves_peer(sessions, monkeypatch):
    from dataclasses import replace
    from bankrotai.services.fedresurs_access import APPROVAL_ENV

    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    incoming = replace(lot("fed-property"), source="fedresurs", source_system="fedresurs.ru")
    peer = lot("peer-property")
    calls = []

    class Fed(FakeConnector):
        async def search(self, filters, cursor=None):
            calls.append(cursor)
            return await super().search(filters, cursor)

    connectors = {"fedresurs.ru": Fed([[incoming]]), "test-source": FakeConnector([[peer]])}
    service = NationwideIngestionService(sessions, connector_factory=connectors.__getitem__)
    run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=2)
    output = asyncio.run(service.run(run_id, (
        SourceSyncSpec("fedresurs.ru", {}, reconcile_missing=False),
        SourceSyncSpec("test-source", {}, reconcile_missing=False),
    )))
    assert output["status"] == "partial"
    assert not calls
    assert "access_limited" in output["sources"][0]["error"]
    with sessions() as session:
        assert {row.external_id for row in session.scalars(select(SourceLot))} == {"peer-property"}


def test_fedresurs_approved_offline_ingestion_persists_property_and_rejects_vehicle(sessions, monkeypatch):
    from dataclasses import replace
    from bankrotai.services.fedresurs_access import APPROVAL_ENV

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    incoming = replace(lot("fed-property"), source="fedresurs", source_system="fedresurs.ru")
    vehicle = replace(incoming, external_id="fed-vehicle", title="Автомобиль", description="Автомобиль", category="car", cadastral_number=None, address=None)
    service = NationwideIngestionService(sessions, connector_factory=lambda _: FakeConnector([[incoming, vehicle]]))
    spec = (SourceSyncSpec("fedresurs.ru", {}, reconcile_missing=False),)
    for _ in range(2):
        run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
        output = asyncio.run(service.run(run_id, spec))
        assert output["status"] == "success"
        assert output["sources"][0]["items_rejected"] == 1
    with sessions() as session:
        source = session.scalars(select(SourceLot)).one()
        projected = session.scalars(select(ProcessedLot)).one()
        assert source.external_id == projected.external_id == "fed-property"
        assert projected.cadastral_number == incoming.cadastral_number
        assert projected.address == incoming.address
        assert source.is_archived is False


@pytest.mark.parametrize("http_status", [403, 451])
def test_fedresurs_provider_refusal_requires_renewed_approval(sessions, monkeypatch, http_status):
    from bankrotai.services.fedresurs_access import APPROVAL_ENV, automatic_access_error
    from bankrotai.services.source_resilience import record_source_outcome

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    with sessions.begin() as session:
        assert automatic_access_error(session) is None
        record_source_outcome(session, "fedresurs.ru", success=False, error=f"Fedresurs HTTP {http_status}")
        assert "renewed operator approval" in automatic_access_error(session)
    with sessions() as session:
        assert "renewed operator approval" in automatic_access_error(session)


def test_fedresurs_blocked_run_keeps_existing_rate_limit_cooldown(sessions, monkeypatch):
    from bankrotai.services.fedresurs_access import APPROVAL_ENV, automatic_access_error
    from bankrotai.services.source_resilience import record_source_outcome, source_resilience_status

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    with sessions.begin() as session:
        for _ in range(3):
            record_source_outcome(session, "fedresurs.ru", success=False, error="Fedresurs HTTP 429; retry-after: 7200")
        before = source_resilience_status(session, "fedresurs.ru")
        assert before["circuit_state"] == "open"
        blocked = automatic_access_error(session)
        assert blocked and "cooldown" in blocked
        record_source_outcome(session, "fedresurs.ru", success=False, error=blocked)
        after = source_resilience_status(session, "fedresurs.ru")
        assert after["circuit_state"] == "open"
        assert after["circuit_open_until"] == before["circuit_open_until"]


@pytest.mark.parametrize(("description", "code"), [
    ("Земельный участок, кадастровый номер 81:01:0000001:10", "59"),
    ("Квартира, Ярославская область, г. Ярославль, ул. Свободы, д. 1", "76"),
])
def test_fedresurs_public_asset_region_reaches_both_database_projections(sessions, monkeypatch, description, code):
    from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector
    from bankrotai.services.fedresurs_access import APPROVAL_ENV

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    incoming = FedresursBiddingsConnector._normalize(
        "0bfb1414-f35a-4333-90b1-4cc43f356eee", {}, {},
        {"number": 1, "tradeObject": description, "startPrice": 100,
         "status": {"code": "BiddingDeclared"}},
    )
    service = NationwideIngestionService(sessions, connector_factory=lambda _: FakeConnector([[incoming]]))
    run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
    output = asyncio.run(service.run(run_id, (SourceSyncSpec("fedresurs.ru", {}, reconcile_missing=False),)))
    assert output["status"] == "success"
    with sessions() as session:
        source = session.scalars(select(SourceLot)).one()
        projected = session.scalars(select(ProcessedLot)).one()
        assert source.region_code == projected.region_code == code
        assert projected.region_name == incoming.region_name



def test_fedresurs_excludes_property_shares_heritage_and_lease(sessions, monkeypatch):
    from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector
    from bankrotai.services.fedresurs_access import APPROVAL_ENV

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    incoming = [FedresursBiddingsConnector._normalize(
        "0bfb1414-f35a-4333-90b1-4cc43f356eee", {}, {},
        {"number": number, "tradeObject": title, "startPrice": 100, "status": {"code": "BiddingDeclared"}},
    ) for number, title in enumerate((
        "Доля 1/2 в квартире, Ярославская область",
        "Здание — объект культурного наследия, Ярославская область",
        "Право аренды земельного участка, Ярославская область",
        "Квартира целиком, Ярославская область",
    ), 1)]
    service = NationwideIngestionService(sessions, connector_factory=lambda _: FakeConnector([incoming]))
    run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
    result = asyncio.run(service.run(run_id, (SourceSyncSpec("fedresurs.ru", {}, reconcile_missing=False),)))
    assert result["status"] == "success"
    with sessions() as session:
        assert {row.external_id for row in session.scalars(select(SourceLot))} == {incoming[3].external_id}
        assert {row.external_id for row in session.scalars(select(ProcessedLot))} == {incoming[3].external_id}
@pytest.mark.parametrize('batch_writer', [True, False])
def test_failed_etp_detail_cannot_create_or_overwrite_lot_facts(sessions, batch_writer):
    sid = 'vertrades.ru'
    def sample(identity, price=45900):
        item = lot(identity, price=price)
        item.source_system = sid
        item.lot_url = item.source_url = 'https://arest.vertrades.ru/showTrades?id=101'
        return item
    class Verified(FakeConnector):
        source_id = sid
        capabilities = frozenset({'search', 'detail_enrichment'})
        async def enrich_lot(self, item):
            item.detail_level = 'detail'
            item.raw_data['detail_enrichment_status'] = 'success'
            return item
    service = NationwideIngestionService(sessions, connector_factory=lambda _: Verified([[sample('vertrades.ru:101:1')]]), use_gis_batch_persistence=batch_writer)
    spec = SourceSyncSpec(sid, {}, reconcile_missing=False, require_source_end=True)
    first = service.create_run(triggered_by='test', trigger_type='manual', total_sources=1)
    asyncio.run(service.run(first, (spec,)))
    with sessions() as session:
        p = session.scalar(select(ProcessedLot))
        p.review_status, p.rating = 'approved', 7.5
        session.commit()
    class Failed(Verified):
        detail_enrichment_version = 2
        async def enrich_lot(self, item):
            item.address = 'Unverified partial mutation'
            raise ValueError('listing and individual detail price differ')
    service.connector_factory = lambda _: Failed([[sample('vertrades.ru:101:1', 345900), sample('vertrades.ru:101:2', 345900)]])
    second = service.create_run(triggered_by='test', trigger_type='manual', total_sources=1)
    result = asyncio.run(service.run(second, (spec,)))
    assert result['sources'][0]['status'] == 'failed'
    assert result['sources'][0]['complete_source_run'] is False
    with sessions() as session:
        rows = list(session.scalars(select(SourceLot)))
        assert len(rows) == 1
        assert rows[0].external_id == 'vertrades.ru:101:1'
        assert rows[0].start_price == rows[0].current_price == 45900
        assert rows[0].last_sync_run_id == first
        assert rows[0].raw_data['detail_enrichment_status'] == 'success'
        p = session.scalar(select(ProcessedLot))
        assert (p.start_price, p.current_price, p.review_status, p.rating) == (45900, 45900, 'approved', 7.5)


@pytest.mark.parametrize("source_id_value, reason, expected", [
    ("aukcioncenter.ru", "aukcioncenter_inner_lot_payload_too_short", "partial"),
    ("aukcioncenter.ru", "aukcioncenter_detail_mixed_asset_class", "partial"),
    ("aukcioncenter.ru", "aukcioncenter_detail_identity_mismatch", "failed"),
    ("arbbitlot.ru", "arbbitlot_catalogue_detail_start_price_mismatch", "partial"),
    ("arbbitlot.ru", "arbbitlot_catalogue_detail_current_price_mismatch", "partial"),
    ("arbbitlot.ru", "arbbitlot_catalogue_detail_lot_number_mismatch", "failed"),
    ("etp-profit.ru", "Missing or incomplete Profit schedule", "partial"),
    ("etp-profit.ru", "Invalid Profit period boundaries", "partial"),
    ("rus-on.ru", "etp_detail_start_price_conflicts_with_listing", "partial"),
    ("rus-on.ru", "etp_detail_identity_or_source_mismatch", "failed"),
    ("vertrades.ru", "vertrades.ru: unrecognized explicit lot status", "partial"),
    ("vertrades.ru", "vertrades.ru: fetched individual lot identity mismatch", "failed"),
    ("roseltorg.ru", "Roseltorg price or acceptance state not verified", "partial"),
    ("roseltorg.ru", "Roseltorg lot identity mismatch", "failed"),
    ("etp-profit.ru", "Profit lot identity or time zone mismatch", "failed"),
])
def test_isolated_bad_detail_allows_next_page_only_for_content_errors(sessions, source_id_value, reason, expected):
    from bankrotai.connectors.etp_sources.common import SourceSchemaError

    class DetailConnector(FakeConnector):
        source_id = source_id_value
        capabilities = frozenset({"search", "detail_enrichment"})

        async def enrich_lot(self, candidate):
            if candidate.external_id.endswith(":1"):
                raise ValueError(reason) if self.source_id in {"aukcioncenter.ru", "rus-on.ru"} else SourceSchemaError(reason)
            candidate.raw_data = {"detail_enrichment_status": "success"}

    items = [lot(f"{source_id_value}:103550011:{n}") for n in (1, 2)]
    for item in items:
        item.source_system = DetailConnector.source_id
    connector = DetailConnector([[items[0]], [items[1]]])
    service = NationwideIngestionService(sessions, connector_factory=lambda _: connector)
    run_id = service.create_run(triggered_by="test", trigger_type="manual", total_sources=1)
    output = asyncio.run(service.run(run_id, (SourceSyncSpec(connector.source_id, {}),)))
    result = output["sources"][0]
    assert result["status"] == expected, result.get("error")
    assert not result["complete_source_run"]
    assert result["items_archived"] == 0
    if expected == "partial":
        assert result["quarantine_reasons"] == {reason: 1}
        assert result["items_failed"] == 0
    with sessions() as session:
        assert list(session.scalars(select(SourceLot.external_id))) == (
            [items[1].external_id] if expected == "partial" else []
        )


@pytest.mark.parametrize("batch", [False, True])
def test_journal_commit_exclusions_and_shadow_queue(sessions, batch, monkeypatch):
    monkeypatch.setattr("bankrotai.services.ingestion.trusted_utc_now", utc_now)
    from bankrotai.db import SalePage, SaleObjectWork
    from bankrotai.services.sale_audit import survey, snapshot_pairs, seed_history
    from bankrotai.services import sale_resolution
    from bankrotai.connectors.registry import connector_registry
    service = NationwideIngestionService(sessions, use_gis_batch_persistence=batch)
    a, b, c = lot("all"), lot("partial"), lot("heritage")
    b.title = "Доля 1/2 в квартире"
    c.title = "Здание — объект культурного наследия"
    a.source_system = b.source_system = c.source_system = "bidexpert.ru"
    a.raw_data = {"cadastral_numbers": ["76:23:010101:1", "76:23:010101:2"]}
    a.cadastral_number = None
    a.application_start_at = datetime(2027, 1, 2)
    a.application_deadline = datetime(2027, 1, 3)
    a.auction_at = datetime(2027, 1, 4)
    service.connector_factory = lambda _: FakeConnector([[a, b, c]])
    for _ in range(2):
        run_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
        result = asyncio.run(service.run(run_id, (SourceSyncSpec("bidexpert.ru", {}, reconcile_missing=False),)))
        assert result["status"] == "success", result
    with sessions() as session:
        pages = list(session.scalars(select(SalePage)))
        assert len(pages) == 2
        assert pages[0].evidence["counts"] == {"accepted": 1, "excluded_share_or_heritage": 2}
        assert len(list(session.scalars(select(SaleObjectWork)))) == 1
        assert len(list(snapshot_pairs(session, a.source_system))) == 2
        assert survey(session)["sources"][a.source_system]["counters"]["objects"] == 2
        session.delete(session.scalar(select(SaleObjectWork)))
        session.commit()
        assert seed_history(session, a.source_system, 1) == 1
        session.commit()
    monkeypatch.setattr(sale_resolution, "source_access_error", lambda *args: None)
    monkeypatch.setattr(sale_resolution, "is_geocoding_paused", lambda session: False)
    monkeypatch.setattr(connector_registry, "create", lambda source: object())
    monkeypatch.setattr(sale_resolution, "locate", lambda asset, facts:
                        {"state": "matched_number", "point": [57.65, 39.83]})
    assert asyncio.run(sale_resolution.run_shadow(sessions, a.source_system, 2)) == {"continue": 1}
    assert asyncio.run(sale_resolution.run_shadow(sessions, a.source_system, 2)) == {"matched": 1}
    with sessions() as session:
        assert session.scalar(select(ProcessedLot)).current_geo_lat is None
        assert session.scalar(select(SaleObjectWork)).state == "matched"


def test_exact_torgi_russia_refusal_does_not_persist_tentative_page_or_stop_other_source(sessions, monkeypatch):
    from dataclasses import replace
    import requests
    from bankrotai.services.source_resilience import source_circuit_blocks
    from bankrotai.services.torgi_russia_access import APPROVAL_ENV, SOURCE, TorgiRussiaAccessRefused

    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    original = replace(lot("torgi-russia:1"), source_system=SOURCE, source="torgi-russia")
    with sessions() as session:
        persist_lot(session, original)
        session.commit()
    calls = []

    class Refusing(FakeConnector):
        source_id = SOURCE
        capabilities = frozenset({"search", "detail_enrichment"})
        detail_enrichment_version = 1

        async def search(self, filters, cursor=None):
            calls.append("catalogue")
            return await super().search(filters, cursor)

        async def enrich_lot(self, item):
            calls.append("detail")
            answer = requests.Response()
            answer.status_code = 403
            raise TorgiRussiaAccessRefused(answer)

    refuser = Refusing([[replace(original, auction_status="closed", start_price=333_000)]])
    peer = FakeConnector([[lot("peer")]])
    service = NationwideIngestionService(sessions, connector_factory=lambda source: refuser if source == SOURCE else peer)
    russia = SourceSyncSpec(SOURCE, {}, reconcile_missing=False)
    other = SourceSyncSpec("test-source", {}, reconcile_missing=False)
    first_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=2)
    first = asyncio.run(service.run(first_id, (russia, other)))
    outcomes = {entry["source_system"]: entry for entry in first["sources"]}
    assert outcomes[SOURCE]["status"] == "failed" and outcomes["test-source"]["status"] == "success"
    with sessions() as session:
        still = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == original.external_id))
        assert still.auction_status == "active" and not still.is_archived
        assert still.start_price == original.start_price
        assert source_circuit_blocks(session, SOURCE)
    second_id = service.create_run(triggered_by=None, trigger_type="test", total_sources=1)
    asyncio.run(service.run(second_id, (russia,)))
    assert calls == ["catalogue", "detail"]
