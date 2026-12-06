from __future__ import annotations

from datetime import datetime, timedelta, timezone
from time import perf_counter

import pytest

from sqlalchemy import create_engine, event, func, select, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from bankrotai.db import Base, CanonicalLot, LotPriceEvent, LotStatusHistory, LotSyncRun, ProcessedLot, SourceLot
from bankrotai.domain import NormalizedLot
from bankrotai.logic import persist_lot
from bankrotai.services.batch_persistence import persist_changed_lots_batch


def make_lot(external_id: str, source_system: str = "torgi.gov.ru") -> NormalizedLot:
    return NormalizedLot(
        external_id=external_id,
        source="torgi_gov" if source_system == "torgi.gov.ru" else "other",
        source_system=source_system,
        title="Земельный участок со зданием",
        description="Ярославская область",
        category="commercial_building_with_land",
        region_slug="76",
        region_name="Ярославская область",
        address="Ярославская область, г. Ярославль",
        cadastral_number="76:23:010101:1",
        vin=None,
        area=100,
        start_price=500_000,
        current_price=500_000,
        auction_status="active",
        lot_url=f"https://example.test/{external_id}",
        source_url=f"https://example.test/{external_id}",
        detail_level="search",
        raw_data={"region_code": "76", "category_code": "903"},
    )


def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def add_run(session, run_id: str) -> None:
    session.execute(update(LotSyncRun).where(LotSyncRun.status.in_(("queued", "running"))).values(status="success"))
    session.add(LotSyncRun(id=run_id, status="running", trigger_type="benchmark", total_sources=1))
    session.flush()


def test_batch_persistence_is_idempotent_and_keeps_processed_link() -> None:
    factory = sessions()
    with factory() as session:
        add_run(session, "run-1")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-1")
        session.commit()
        add_run(session, "run-2")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-2")
        session.commit()

        source = session.scalar(select(SourceLot))
        assert source is not None
        assert source.processed_lot_id is not None
        assert source.last_sync_run_id == "run-2"
        assert source.missing_successful_runs == 0
        assert session.scalar(select(func.count()).select_from(SourceLot)) == 1
        assert session.scalar(select(func.count()).select_from(ProcessedLot)) == 1
        assert session.scalar(select(func.count()).select_from(CanonicalLot)) == 1


def test_source_refresh_preserves_verification_and_tracks_real_ingestion_observation():
    factory = sessions()
    with factory() as session:
        add_run(session, "proof-1")
        persist_changed_lots_batch(session, [make_lot("proof-gis")], "proof-1")
        session.commit()
        source = session.scalar(select(SourceLot))
        proof = {"start_price": {"sha256": "a" * 64, "checked_at_utc": "2026-11-18T00:00:00+00:00"}}
        source.raw_data = {**source.raw_data, "verified_source_fields": proof}
        session.commit()
        changed = make_lot("proof-gis")
        changed.start_price = 600000
        add_run(session, "proof-2")
        persist_changed_lots_batch(session, [changed], "proof-2")
        session.commit()
        session.expire_all()
        source = session.scalar(select(SourceLot))
        assert source.raw_data["verified_source_fields"] == proof
        assert source.raw_data["ingestion_run_id"] == "proof-2"
        assert datetime.fromisoformat(source.raw_data["ingestion_observed_at"]).tzinfo is not None
        assert float(source.start_price) == 600000
        add_run(session, "proof-3")
        unchanged = make_lot("proof-gis")
        unchanged.start_price = 600000
        stats = persist_changed_lots_batch(session, [unchanged], "proof-3")
        session.commit()
        assert stats.semantic_skipped == 1


def test_legacy_writer_preserves_verification_on_changed_source_fields():
    factory = sessions()
    with factory() as session:
        persist_lot(session, make_lot("legacy-proof"))
        session.commit()
        source = session.scalar(select(SourceLot))
        source.raw_data = {**source.raw_data, "verified_source_fields": {"title": {"sha256": "b" * 64}}}
        session.commit()
        changed = make_lot("legacy-proof")
        changed.start_price = 700000
        persist_lot(session, changed)
        session.commit()
        session.expire_all()
        source = session.scalar(select(SourceLot))
        assert source.raw_data["verified_source_fields"] == {"title": {"sha256": "b" * 64}}
        assert float(source.start_price) == 700000


@pytest.mark.parametrize("batch", [False, True])
def test_sparse_refresh_keeps_dates_and_real_date_changes_still_replace_them(batch):
    factory = sessions()
    with factory() as session:
        def write(lot, run):
            if batch:
                add_run(session, run)
                persist_changed_lots_batch(session, [lot], run)
            else:
                persist_lot(session, lot)
            session.commit()
            session.expire_all()

        lot = make_lot("date-refresh")
        lot.application_start_at = datetime(2026, 12, 1, 10)
        lot.application_deadline = datetime(2026, 12, 15, 15)
        lot.auction_at = datetime(2026, 12, 24, 10)
        write(lot, "dates-1")
        source = session.scalar(select(SourceLot))
        receipt = {"version": 1, "checked_at_utc": "2026-12-01T10:00:00+00:00"}
        source.raw_data = {**source.raw_data, "map_auction_dates_refresh": receipt}
        session.commit()
        sparse = make_lot("date-refresh")
        sparse.start_price = 600000  # Ensure an actual update, not a no-op.
        write(sparse, "dates-2")
        source = session.scalar(select(SourceLot))
        assert source.application_start_at == lot.application_start_at
        assert source.application_deadline == lot.application_deadline
        assert source.auction_at == lot.auction_at
        assert source.raw_data["map_auction_dates_refresh"] == receipt
        changed = make_lot("date-refresh")
        changed.application_deadline = datetime(2026, 12, 16, 15)
        changed.auction_at = datetime(2026, 12, 25, 10)
        write(changed, "dates-3")
        source = session.scalar(select(SourceLot))
        assert source.application_start_at == lot.application_start_at
        assert source.application_deadline == changed.application_deadline
        assert source.auction_at == changed.auction_at


@pytest.mark.parametrize("batch", [False, True])
def test_dates_are_never_inherited_by_another_publication_of_same_property(batch):
    factory = sessions()
    with factory() as session:
        original = make_lot("dated-publication")
        original.application_deadline = datetime(2026, 12, 15, 15)
        original.auction_at = datetime(2026, 12, 24, 10)
        persist_lot(session, original)
        other = make_lot("another-publication")
        if batch:
            add_run(session, "separate-dates")
            persist_changed_lots_batch(session, [other], "separate-dates")
        else:
            persist_lot(session, other)
        session.commit()
        source = session.scalar(select(SourceLot).where(SourceLot.external_id == other.external_id))
        assert source.application_deadline is None and source.auction_at is None


def test_cached_detail_does_not_override_a_new_catalogue_deadline():
    from bankrotai.services.detail_freshness import reuse_detail_evidence
    lot = make_lot("cached-dates")
    lot.application_deadline = datetime(2026, 12, 16, 15)
    old = SourceLot(application_deadline=datetime(2026, 12, 15, 15),
                    auction_at=datetime(2026, 12, 24, 10))
    reuse_detail_evidence(lot, old, {}, {})
    assert lot.application_deadline == datetime(2026, 12, 16, 15)
    assert lot.auction_at == datetime(2026, 12, 24, 10)


def test_batch_shared_cadastre_without_same_publication_keeps_sales_separate() -> None:
    factory = sessions()
    with factory() as session:
        persist_lot(session, make_lot("other-1", source_system="other.test"))
        add_run(session, "run-1")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-1")
        session.commit()

        sources = session.scalars(select(SourceLot).order_by(SourceLot.source_system)).all()
        assert len(sources) == 2
        assert sources[0].canonical_lot_id != sources[1].canonical_lot_id
        assert all(source.processed_lot_id is not None for source in sources)
        assert session.scalar(select(func.count()).select_from(CanonicalLot)) == 2


def test_batch_update_refreshes_source_facts_and_preserves_manual_review() -> None:
    factory = sessions()
    with factory() as session:
        add_run(session, "run-1")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-1")
        processed = session.scalar(select(ProcessedLot))
        assert processed is not None
        processed.review_status = "approved"
        processed.title = "Проверенное название"
        session.commit()

        changed = make_lot("gis-1")
        changed.title = "Новое название источника"
        changed.current_price = 450_000
        changed.auction_status = "closed"
        add_run(session, "run-2")
        persist_changed_lots_batch(session, [changed], "run-2")
        session.commit()

        session.refresh(processed)
        source = session.scalar(select(SourceLot))
        assert processed.title == "Новое название источника"
        assert processed.review_status == "approved"
        status_events = session.scalars(select(LotStatusHistory).where(LotStatusHistory.lot_id == processed.id)).all()
        assert status_events[-1].new_status == "closed"
        assert float(processed.current_price or 0) == 450_000
        assert processed.auction_status == "closed"
        assert processed.is_archived is True
        assert processed.archived_at is not None
        assert processed.closed_at is not None
        assert source is not None and source.title == "Новое название источника"
        price_events = session.scalars(select(LotPriceEvent).order_by(LotPriceEvent.id)).all()
        assert [(event.price_kind, float(event.amount)) for event in price_events] == [
            ("current", 500_000),
            ("current", 450_000),
        ]


def test_fresh_active_source_revives_archived_reviewed_projection_without_status_change() -> None:
    factory = sessions()
    with factory() as session:
        add_run(session, "run-1")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-1")
        processed = session.scalar(select(ProcessedLot))
        assert processed is not None
        processed.is_archived = True
        processed.archived_at = datetime(2026, 1, 1)
        processed.review_status = "approved"
        processed.rating = 0.75
        processed.needs_geo_check = False
        session.commit()
        add_run(session, "run-2")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-2")
        session.commit()
        session.refresh(processed)
        assert processed.auction_status == "active" and not processed.is_archived
        assert processed.archived_at is None
        assert processed.needs_geo_check
        assert processed.review_status == "approved" and processed.rating == 0.75


def test_unknown_update_revokes_stale_active_source_state() -> None:
    factory = sessions()
    with factory() as session:
        add_run(session, "run-1")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-1")
        session.commit()
        existing = session.scalar(select(SourceLot))
        assert existing is not None

        unknown = make_lot("gis-1")
        unknown.auction_status = "unknown"
        add_run(session, "run-2")
        persist_changed_lots_batch(
            session,
            [unknown],
            "run-2",
            existing_sources={"gis-1": existing},
        )
        session.commit()
        # Set-based upsert does not refresh already-loaded ORM objects when
        # expire_on_commit=False; assert persisted DB state, not identity cache.
        session.expire_all()
        source = session.scalar(select(SourceLot))
        processed = session.scalar(select(ProcessedLot))
        assert source is not None and source.is_active is False and source.is_archived is False
        assert source.source_status == "unknown"
        assert processed is not None and processed.auction_status == "unknown"
        assert session.scalar(select(func.count()).select_from(LotStatusHistory)) == 2


def test_status_history_records_only_real_status_changes() -> None:
    factory = sessions()
    with factory() as session:
        add_run(session, "run-1")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-1")
        session.commit()
        existing = session.scalar(select(SourceLot))
        assert existing is not None

        closed = make_lot("gis-1")
        closed.auction_status = "closed"
        add_run(session, "run-2")
        persist_changed_lots_batch(
            session,
            [closed],
            "run-2",
            existing_sources={"gis-1": existing},
        )
        session.commit()

        histories = session.scalars(select(LotStatusHistory).order_by(LotStatusHistory.id)).all()
        assert [(row.old_status, row.new_status) for row in histories] == [
            (None, "active"),
            ("active", "closed"),
        ]
        source = session.scalar(select(SourceLot))
        session.refresh(source)
        assert source is not None and source.is_active is False and source.is_archived is True


def test_batch_update_requeues_geocoding_when_geo_input_changes() -> None:
    factory = sessions()
    with factory() as session:
        add_run(session, "run-1")
        persist_changed_lots_batch(session, [make_lot("gis-1")], "run-1")
        processed = session.scalar(select(ProcessedLot))
        assert processed is not None
        processed.geo_input_hash = "a" * 64
        processed.needs_geo_check = False
        processed.current_geo_lat = 57.6261
        processed.current_geo_lon = 39.8845
        processed.current_geo_source = "nspd"
        processed.current_geo_confidence = "high"
        session.commit()

        changed = make_lot("gis-1")
        changed.address = "Ярославль, улица Свободы, 1"
        add_run(session, "run-2")
        persist_changed_lots_batch(session, [changed], "run-2")
        session.commit()

        session.refresh(processed)
        assert processed.needs_geo_check is True
        assert processed.geo_input_hash is None
        assert processed.current_geo_lat is None
        assert processed.current_geo_lon is None
        assert processed.current_geo_source is None
        assert processed.current_geo_confidence is None


def test_batch_refresh_keeps_existing_canonical_even_if_legacy_key_is_cadastral() -> None:
    factory = sessions()
    with factory() as session:
        persist_lot(session, make_lot("gis-old"))
        existing = session.scalar(select(SourceLot))
        assert existing is not None
        canonical = session.get(CanonicalLot, existing.canonical_lot_id)
        assert canonical is not None
        canonical.canonical_key = "cadastral:76:23:010101:1"
        old_canonical_id = canonical.id
        processed = session.scalar(select(ProcessedLot))
        processed.current_geo_lat, processed.current_geo_lon = 57.6261, 39.8845
        processed.current_geo_source, processed.current_geo_confidence = "nspd", "high"
        session.commit()

        add_run(session, "run-legacy-1")
        changed = make_lot("gis-old")
        changed.current_price = 400_000
        persist_changed_lots_batch(session, [changed], "run-legacy-1")
        session.commit()
        session.expire_all()

        again = session.scalar(select(SourceLot))
        assert again is not None
        assert again.canonical_lot_id == old_canonical_id
        assert session.scalar(select(func.count()).select_from(CanonicalLot)) == 1
        assert float(again.current_price or 0) == 400_000
        assert processed.current_geo_lat == 57.6261
        assert processed.current_geo_lon == 39.8845


def test_batch_alternate_cadastre_change_clears_old_coordinates() -> None:
    factory = sessions()
    with factory() as session:
        first = make_lot("cad-list")
        first.raw_data["cadastral_numbers"] = [first.cadastral_number, "76:23:010101:2"]
        add_run(session, "cad-run-1")
        persist_changed_lots_batch(session, [first], "cad-run-1")
        row = session.scalar(select(ProcessedLot))
        row.current_geo_lat, row.current_geo_lon = 57.6261, 39.8845
        session.commit()
        changed = make_lot("cad-list")
        changed.raw_data["cadastral_numbers"] = [changed.cadastral_number, "76:23:010101:3"]
        add_run(session, "cad-run-2")
        persist_changed_lots_batch(session, [changed], "cad-run-2")
        session.commit()
        session.refresh(row)
        assert row.current_geo_lat is None and row.current_geo_lon is None
        assert row.needs_geo_check is True


def test_cdtrf_equivalent_timezone_deadline_skips_but_real_deadline_change_persists() -> None:
    factory = sessions()
    moscow = timezone(timedelta(hours=3))
    with factory() as session:
        add_run(session, "run-deadline-1")
        first = make_lot("cdtrf-deadline", source_system="cdtrf.ru")
        first.application_deadline = datetime(2026, 12, 20, 18, 0, tzinfo=moscow)
        persist_changed_lots_batch(session, [first], "run-deadline-1")
        session.commit()

        add_run(session, "run-deadline-2")
        equivalent = make_lot("cdtrf-deadline", source_system="cdtrf.ru")
        equivalent.application_deadline = datetime(2026, 12, 20, 18, 0, tzinfo=moscow)
        same_stats = persist_changed_lots_batch(session, [equivalent], "run-deadline-2")
        session.commit()
        assert same_stats.semantic_skipped == 1
        assert same_stats.persisted == 0

        add_run(session, "run-deadline-3")
        changed = make_lot("cdtrf-deadline", source_system="cdtrf.ru")
        changed.application_deadline = datetime(2026, 12, 20, 18, 1, tzinfo=moscow)
        changed_stats = persist_changed_lots_batch(session, [changed], "run-deadline-3")
        session.commit()
        session.expire_all()

        source = session.scalar(
            select(SourceLot).where(
                SourceLot.source_system == "cdtrf.ru",
                SourceLot.external_id == "cdtrf-deadline",
            )
        )
        assert changed_stats.semantic_skipped == 0
        assert changed_stats.persisted == 1
        assert source is not None
        assert source.application_deadline == datetime(2026, 12, 20, 18, 1)
        assert source.auction_timezone == "Europe/Moscow"


def test_batch_persistence_converts_aware_utc_business_time_to_moscow_wall_clock() -> None:
    factory = sessions()
    with factory() as session:
        add_run(session, "run-moscow-business-clock")
        item = make_lot("utc-to-moscow", source_system="test.example")
        item.application_start_at = datetime(2026, 11, 12, 9, 0, tzinfo=timezone.utc)
        item.application_deadline = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)
        item.auction_at = datetime(2026, 11, 13, 7, 30, tzinfo=timezone.utc)
        persist_changed_lots_batch(session, [item], "run-moscow-business-clock")
        session.commit()
        session.expire_all()

        source = session.scalar(select(SourceLot).where(SourceLot.external_id == "utc-to-moscow"))
        assert source is not None
        assert source.application_start_at == datetime(2026, 11, 12, 12, 0)
        assert source.application_deadline == datetime(2026, 11, 12, 18, 0)
        assert source.auction_at == datetime(2026, 11, 13, 10, 30)
        assert source.auction_timezone == "Europe/Moscow"


def test_semantic_skip_preserves_detail_metadata_and_advances_transport_fingerprint() -> None:
    factory = sessions()
    with factory() as session:
        add_run(session, "run-skip-1")
        first = make_lot("gis-skip")
        first.raw_data["listing_fingerprint"] = "transport-old"
        first.raw_data["detail_enrichment_status"] = "success"
        first.raw_data["detail_enrichment_version"] = 4
        persist_changed_lots_batch(session, [first], "run-skip-1")
        session.commit()

        source = session.scalar(select(SourceLot).where(SourceLot.external_id == "gis-skip"))
        assert source is not None
        source.source_updated_at = datetime(2026, 11, 8, 10, 0)
        session.commit()

        second = make_lot("gis-skip")
        second.raw_data["listing_fingerprint"] = "transport-new"
        second.raw_data["updated_at"] = "2026-11-08T09:00:00"
        add_run(session, "run-skip-2")
        stats = persist_changed_lots_batch(session, [second], "run-skip-2")
        session.commit()
        session.expire_all()

        source = session.scalar(select(SourceLot).where(SourceLot.external_id == "gis-skip"))
        assert source is not None
        assert stats.received == 1
        assert stats.semantic_skipped == 1
        assert stats.persisted == 0
        assert stats.chunks == 1
        assert source.last_sync_run_id == "run-skip-2"
        assert source.raw_data["listing_fingerprint"] == "transport-new"
        assert source.raw_data["detail_enrichment_status"] == "success"
        assert source.raw_data["detail_enrichment_version"] == 4
        assert source.source_updated_at == datetime(2026, 11, 8, 10, 0)
        assert session.scalar(select(func.count()).select_from(LotPriceEvent)) == 1
        assert session.scalar(select(func.count()).select_from(LotStatusHistory)) == 1


def test_batch_semantic_skip_sql_benchmark(capsys) -> None:
    factory = sessions()
    engine = factory.kw["bind"]
    lots = [make_lot(f"bench-{index}") for index in range(1585)]
    with factory() as session:
        add_run(session, "run-bench-1")
        persist_changed_lots_batch(session, lots, "run-bench-1")
        session.commit()

        unchanged = [make_lot(f"bench-{index}") for index in range(1585)]
        for lot in unchanged:
            lot.raw_data["listing_fingerprint"] = "transport-revision-2"
        add_run(session, "run-bench-2")

        skip_sql = 0

        def count_skip(*_args, **_kwargs) -> None:
            nonlocal skip_sql
            skip_sql += 1

        event.listen(engine, "before_cursor_execute", count_skip)
        started = perf_counter()
        skip_stats = persist_changed_lots_batch(session, unchanged, "run-bench-2")
        session.commit()
        skip_ms = (perf_counter() - started) * 1000
        event.remove(engine, "before_cursor_execute", count_skip)

        changed = [make_lot(f"bench-{index}") for index in range(1585)]
        for lot in changed:
            lot.current_price = 499_999
            lot.raw_data["listing_fingerprint"] = "transport-revision-3"
        add_run(session, "run-bench-3")

        changed_sql = 0

        def count_changed(*_args, **_kwargs) -> None:
            nonlocal changed_sql
            changed_sql += 1

        event.listen(engine, "before_cursor_execute", count_changed)
        started = perf_counter()
        changed_stats = persist_changed_lots_batch(session, changed, "run-bench-3")
        session.commit()
        changed_ms = (perf_counter() - started) * 1000
        event.remove(engine, "before_cursor_execute", count_changed)

    with capsys.disabled():
        print(
            "BATCH_PERSISTENCE_BENCHMARK "
            f"rows=1585 batch_size=500 "
            f"semantic_skip_sql={skip_sql} semantic_skip_commits=1 "
            f"semantic_skip_ms={skip_ms:.3f} "
            f"full_change_sql={changed_sql} full_change_commits=1 "
            f"full_change_ms={changed_ms:.3f}"
        )

    assert skip_stats.semantic_skipped == 1585
    assert skip_stats.persisted == 0
    assert skip_stats.chunks == 4
    assert changed_stats.semantic_skipped == 0
    assert changed_stats.persisted == 1585
    assert changed_stats.chunks == 4
    # Four bounded exclusion lookups protect explicitly user-deleted identities,
    # in addition to the twelve set-based semantic-skip statements.
    assert skip_sql == 16
    assert changed_sql == 28


def test_shallow_batch_refresh_does_not_erase_existing_detailed_address():
    factory = sessions()
    with factory() as session:
        add_run(session, "run-geo-address-1")
        detailed = make_lot("gis-geo-address")
        detailed.address = "Ярославская область, г. Ярославль, ул. Свободы, д. 52"
        persist_changed_lots_batch(session, [detailed], "run-geo-address-1")
        session.commit()
        processed = session.scalar(select(ProcessedLot).where(
            ProcessedLot.external_id == detailed.external_id,
        ))
        assert processed is not None
        processed.geo_input_hash = "validated-address-fingerprint"
        processed.needs_geo_check = False
        session.commit()

        shallow = make_lot("gis-geo-address")
        shallow.address = None
        add_run(session, "run-geo-address-2")
        persist_changed_lots_batch(session, [shallow], "run-geo-address-2")
        session.commit()
        session.refresh(processed)

        assert processed.address == detailed.address
        assert processed.geo_input_hash == "validated-address-fingerprint"
        assert processed.needs_geo_check is False



@pytest.mark.parametrize("batch", [False, True])
def test_reviewed_facts_refresh_without_losing_grade_sparse_details_or_financial_inputs(batch):
    factory = sessions()
    with factory() as session:
        add_run(session, "initial")
        original = make_lot("reviewed-refresh")
        persist_lot(session, original)
        row = session.scalar(select(ProcessedLot))
        row.review_status, row.rating = "maybe", 8.25
        row.monthly_fixed_rent, row.monthly_opex = 12345, 567
        row.current_geo_lat, row.current_geo_lon = 57.6, 39.8
        row.current_geo_source, row.current_geo_confidence = "nspd", 0.99
        row.current_geo_observed_at = datetime(2026, 1, 1)
        row.geo_input_hash, row.needs_geo_check = "old-hash", False
        session.commit()
        changed = make_lot("reviewed-refresh")
        changed.title = "Обновленное название первичного источника"
        changed.address = "Новый адрес источника, дом 15"
        changed.cadastral_number = None
        changed.raw_data.pop("cadastral_numbers", None)
        changed.area = None
        changed.monthly_fixed_rent, changed.monthly_opex = 999999, 888888
        add_run(session, "refresh")
        if batch:
            persist_changed_lots_batch(session, [changed], "refresh")
        else:
            persist_lot(session, changed)
        session.commit()
        session.refresh(row)
        assert row.title == changed.title and row.address == changed.address
        assert row.cadastral_number == original.cadastral_number and row.area == original.area
        source = session.scalar(select(SourceLot))
        assert source.cadastral_number == original.cadastral_number
        assert row.review_status == "maybe" and row.rating == 8.25
        assert float(row.monthly_fixed_rent) == 12345 and float(row.monthly_opex) == 567
        assert row.needs_geo_check and row.geo_input_hash is None
        assert row.current_geo_lat is None and row.current_geo_lon is None
        assert row.current_geo_source is None and row.current_geo_observed_at is None
