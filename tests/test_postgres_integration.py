from __future__ import annotations

import os
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from contextlib import contextmanager

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError, TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from bankrotai import api, core
from bankrotai.db import (
    SCHEMA_REVISION,
    CanonicalLot,
    LotGeoSnapshot,
    LotPriceEvent,
    LotStatusHistory,
    LotSyncRun,
    MapDataset,
    MapTile,
    ProcessedLot,
    SourceLot,
)
from bankrotai.domain import NormalizedLot
from bankrotai.logic import apply_lot_status, build_lots_response, cleanup_closed_lots
from bankrotai.services.batch_persistence import persist_changed_lots_batch
from bankrotai.services.map_view import build_map_lots_response
from bankrotai.services.map_builder import _promote_map_dataset


pytestmark = pytest.mark.postgres
DATABASE_URL = os.getenv("TEST_DATABASE_URL")
ROOT = Path(__file__).resolve().parents[1]


def test_full_official_property_type_survives_postgres_storage(engine):
    label = "Здания (помещения) жилые, не входящие в жилищный фонд"
    assert len(label) > 50
    with Session(engine) as session:
        row = _lot("long-official-property-classifier", property_type=label)
        session.add(row)
        session.flush()
        session.expire(row)
        assert row.property_type == label
        session.rollback()


@pytest.fixture(scope="module")
def engine():
    if not DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not configured")
    admin_engine = create_engine(DATABASE_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin_engine.connect() as connection:
        connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    admin_engine.dispose()
    engine = create_engine(DATABASE_URL)
    core._settings_cache = core.AppSettings(database_url=DATABASE_URL)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    command.upgrade(config, "head")
    yield engine
    engine.dispose()
    core._settings_cache = None


def _lot(external_id: str, **overrides) -> ProcessedLot:
    values = dict(
        external_id=external_id,
        source="test",
        source_system="test",
        title="Склад",
        description="Площадка",
        object_name="Объект",
        address="Ярославль",
        cadastral_numbers=["76:23:010101:1"],
        category="land",
        region_slug="76",
        current_price=100,
        auction_status="active",
    )
    values.update(overrides)
    return ProcessedLot(**values)


def test_postgres_migrations_json_archive_history_and_search(engine) -> None:
    schema = inspect(engine)
    assert "lot_status_history" in schema.get_table_names()
    assert "cadastral_numbers" in {item["name"] for item in schema.get_columns("processed_lots")}
    with Session(engine) as session:
        lot = _lot("pg-lot")
        session.add(lot)
        session.flush()
        assert build_lots_response(session, "yaroslavl", search="010101:1")["total"] == 1
        assert apply_lot_status(session, lot, "closed", "sync")
        assert cleanup_closed_lots(session) == 0  # status transition already archived it
        session.commit()
        assert build_lots_response(session, "yaroslavl", search="010101:1")["total"] == 0
        assert session.scalar(select(LotStatusHistory).where(LotStatusHistory.lot_id == lot.id)) is not None
        assert lot.is_archived is True


def test_postgres_external_id_is_unique_per_source(engine) -> None:
    with Session(engine) as session:
        session.add(_lot("stable-external-id", source="first", source_system="first"))
        session.add(_lot("stable-external-id", source="second", source_system="second"))
        session.commit()
    with Session(engine) as session:
        assert session.query(ProcessedLot).filter_by(external_id="stable-external-id").count() == 2


def test_postgres_schema_head_indexes_and_constraints(engine) -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    migration_head = ScriptDirectory.from_config(config).get_current_head()
    with engine.connect() as connection:
        deployed_revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
    assert migration_head == SCHEMA_REVISION == deployed_revision

    schema = inspect(engine)
    processed_indexes = {item["name"] for item in schema.get_indexes("processed_lots")}
    geo_indexes = {item["name"] for item in schema.get_indexes("lot_geo_snapshots")}
    cache_indexes = {item["name"] for item in schema.get_indexes("geo_query_cache")}
    processed_unique = {item["name"] for item in schema.get_unique_constraints("processed_lots")}
    assert {
        "ix_processed_lots_region_slug",
        "ix_processed_lots_source_system",
        "ix_processed_lots_is_archived",
        "ix_processed_lots_map_feed",
    } <= processed_indexes
    assert "ix_lot_geo_snapshots_viewport" in geo_indexes
    assert {"ix_geo_query_cache_provider", "ix_geo_query_cache_expires_at"} <= cache_indexes
    assert "uq_processed_lots_source_system_external_id" in processed_unique
    with engine.connect() as connection:
        current_index = connection.scalar(
            text("""
            SELECT indexdef FROM pg_indexes
            WHERE schemaname = 'public' AND tablename = 'map_datasets'
              AND indexname = 'uq_map_datasets_single_current'
        """)
        )
    assert current_index is not None
    assert "UNIQUE INDEX" in current_index
    assert "WHERE is_current" in current_index


def test_postgres_rejects_a_second_current_map_dataset(engine) -> None:
    with Session(engine) as session:
        session.add(MapDataset(version="pg-current-a", status="ready", is_current=True))
        session.commit()
        session.add(MapDataset(version="pg-current-b", status="ready", is_current=True))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        assert session.query(MapDataset).filter_by(is_current=True).count() == 1
        session.query(MapDataset).filter(MapDataset.version.in_(("pg-current-a", "pg-current-b"))).delete()
        session.commit()


def test_postgres_serializes_concurrent_map_promotions(engine) -> None:
    with Session(engine) as session:
        old = MapDataset(
            version="pg-concurrent-old",
            status="ready",
            is_current=True,
            point_count=10,
            tile_count=1,
        )
        first = MapDataset(
            version="pg-concurrent-first",
            status="building",
            is_current=False,
            point_count=10,
            tile_count=1,
        )
        second = MapDataset(
            version="pg-concurrent-second",
            status="building",
            is_current=False,
            point_count=10,
            tile_count=1,
        )
        session.add_all((old, first, second))
        session.flush()
        for dataset in (old, first, second):
            session.add(
                MapTile(
                    dataset_id=dataset.id,
                    z=0,
                    x=0,
                    y=0,
                    feature_count=1,
                    etag=f"etag-{dataset.id}",
                    payload_json={"features": [{"id": dataset.id}]},
                )
            )
        session.commit()
        old_id, first_id, second_id = old.id, first.id, second.id

    barrier = threading.Barrier(2)

    def promote(dataset_id: int) -> dict:
        barrier.wait(timeout=5)
        return _promote_map_dataset(
            lambda: Session(engine),
            dataset_id=dataset_id,
            expected_current_id=old_id,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(promote, (first_id, second_id)))

    statuses = sorted(result["status"] for result in results)
    assert statuses in (["published", "rejected"], ["deferred", "published"])
    with Session(engine) as session:
        current = session.scalars(select(MapDataset).where(MapDataset.is_current.is_(True))).all()
        assert len(current) == 1
        assert current[0].id in {first_id, second_id}
        assert session.get(MapDataset, old_id) is not None
        session.query(MapDataset).filter(
            MapDataset.version.in_(("pg-concurrent-old", "pg-concurrent-first", "pg-concurrent-second"))
        ).delete()
        session.commit()


def test_postgres_ready_map_and_explain_analyze(engine, monkeypatch) -> None:
    with Session(engine) as session:
        lot = _lot("pg-map-lot", title="Mapped PostgreSQL lot", region_slug="76")
        lot.current_geo_lat = 57.6261
        lot.current_geo_lon = 39.8845
        lot.current_geo_source = "ci"
        lot.current_geo_confidence = "high"
        session.add(lot)
        session.flush()
        session.add(
            LotGeoSnapshot(
                lot_id=lot.id,
                geo_source="ci",
                geo_method="fixture",
                geo_confidence="high",
                centroid_lat=57.6261,
                centroid_lon=39.8845,
            )
        )
        session.commit()

        response = build_map_lots_response(
            session,
            city_slug="76",
            include_archived=False,
            limit=25,
            west=39,
            south=57,
            east=40,
            north=58,
        )
        assert any(item["id"] == lot.id for item in response["items"])
        plan = session.execute(
            text("""
            EXPLAIN (ANALYZE, FORMAT JSON)
            SELECT p.id
            FROM processed_lots AS p
            WHERE p.is_archived = false
              AND p.current_geo_lat BETWEEN 57 AND 58
              AND p.current_geo_lon BETWEEN 39 AND 40
            ORDER BY p.last_update DESC
            LIMIT 25
        """)
        ).scalar_one()
        assert plan[0]["Plan"]["Actual Total Time"] >= 0

    @contextmanager
    def postgres_scope():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr(api, "session_scope", postgres_scope)
    monkeypatch.setattr(api, "read_session_scope", postgres_scope)
    monkeypatch.setattr(api.settings, "api_read_only", True)
    monkeypatch.setattr(type(api.settings), "production_configuration_errors", lambda _self: [])
    ready = api.readiness_check()
    assert ready["status"] == "ready"
    assert ready["checks"]["schema"] == SCHEMA_REVISION


def test_postgres_pool_reconnect_and_exhaustion_are_bounded(engine) -> None:
    reconnect_engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_size=1,
        max_overflow=0,
        pool_timeout=1,
    )
    admin_engine = create_engine(DATABASE_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with reconnect_engine.connect() as connection:
            backend_pid = connection.scalar(text("SELECT pg_backend_pid()"))
        with admin_engine.connect() as connection:
            assert connection.scalar(text("SELECT pg_terminate_backend(:pid)"), {"pid": backend_pid}) is True
        with reconnect_engine.connect() as connection:
            assert connection.scalar(text("SELECT 1")) == 1
    finally:
        reconnect_engine.dispose()
        admin_engine.dispose()

    exhausted_engine = create_engine(
        DATABASE_URL,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.2,
    )
    try:
        with exhausted_engine.connect():
            with pytest.raises(SQLAlchemyTimeoutError):
                exhausted_engine.connect()
    finally:
        exhausted_engine.dispose()


def test_postgres_batch_semantic_skip_preserves_audit_and_business_history(engine) -> None:
    def source_lot(current_price: float = 500_000, fingerprint: str = "transport-1") -> NormalizedLot:
        return NormalizedLot(
            external_id="pg-semantic-skip",
            source="postgres-test",
            source_system="pg-batch",
            title="Тестовый объект",
            description="Стабильное описание",
            category="land",
            region_slug="76",
            region_name="Ярославская область",
            address="Ярославль",
            cadastral_number="76:23:010101:98765",
            vin=None,
            area=100.0,
            start_price=500_000,
            current_price=current_price,
            auction_status="active",
            lot_url="https://example.test/pg-semantic-skip",
            source_url="https://example.test/pg-semantic-skip",
            detail_level="detail",
            raw_data={
                "region_code": "76",
                "listing_fingerprint": fingerprint,
                "detail_enrichment_status": "success",
                "detail_enrichment_version": 4,
            },
        )

    with Session(engine) as session:
        session.add(LotSyncRun(id="pg-batch-run-1", status="running", trigger_type="test", total_sources=1))
        session.flush()
        first_stats = persist_changed_lots_batch(session, [source_lot()], "pg-batch-run-1")
        session.commit()
        assert first_stats.persisted == 1

        first_run = session.get(LotSyncRun, "pg-batch-run-1")
        assert first_run is not None
        first_run.status = "success"
        session.add(LotSyncRun(id="pg-batch-run-2", status="running", trigger_type="test", total_sources=1))
        session.flush()
        second = source_lot(fingerprint="transport-2")
        second.raw_data.pop("detail_enrichment_status")
        second.raw_data.pop("detail_enrichment_version")
        second_stats = persist_changed_lots_batch(session, [second], "pg-batch-run-2")
        session.commit()
        session.expire_all()

        source = session.scalar(
            select(SourceLot).where(
                SourceLot.source_system == "pg-batch",
                SourceLot.external_id == "pg-semantic-skip",
            )
        )
        assert source is not None
        assert second_stats.semantic_skipped == 1
        assert second_stats.persisted == 0
        assert source.last_sync_run_id == "pg-batch-run-2"
        assert source.raw_data["listing_fingerprint"] == "transport-2"
        assert source.raw_data["detail_enrichment_status"] == "success"
        assert source.raw_data["detail_enrichment_version"] == 4

        second_run = session.get(LotSyncRun, "pg-batch-run-2")
        assert second_run is not None
        second_run.status = "success"
        session.add(LotSyncRun(id="pg-batch-run-3", status="running", trigger_type="test", total_sources=1))
        session.flush()
        third_stats = persist_changed_lots_batch(
            session, [source_lot(current_price=450_000, fingerprint="transport-3")], "pg-batch-run-3"
        )
        session.commit()
        session.expire_all()

        source = session.scalar(
            select(SourceLot).where(
                SourceLot.source_system == "pg-batch",
                SourceLot.external_id == "pg-semantic-skip",
            )
        )
        assert source is not None and float(source.current_price or 0) == 450_000
        assert third_stats.semantic_skipped == 0
        assert third_stats.persisted == 1
        processed_id = source.processed_lot_id
        assert processed_id is not None
        price_events = session.scalars(
            select(LotPriceEvent).where(LotPriceEvent.lot_id == processed_id).order_by(LotPriceEvent.id)
        ).all()
        assert [float(row.amount) for row in price_events] == [500_000, 450_000]
        third_run = session.get(LotSyncRun, "pg-batch-run-3")
        assert third_run is not None
        third_run.status = "success"
        session.commit()


def test_postgres_canonical_source_consistency_duplicates_and_orphans(engine) -> None:
    with Session(engine) as session:
        processed = _lot("pg-consistency", source="ci", source_system="ci")
        session.add(processed)
        session.flush()
        canonical = CanonicalLot(
            canonical_key="ci:pg-consistency",
            legacy_processed_lot_id=processed.id,
            title=processed.title,
            category=processed.category,
        )
        session.add(canonical)
        session.flush()
        source = SourceLot(
            canonical_lot_id=canonical.id,
            processed_lot_id=processed.id,
            source_system=processed.source_system,
            external_id=processed.external_id,
        )
        session.add(source)
        session.commit()

        assert (
            session.scalar(
                select(SourceLot)
                .join(CanonicalLot, CanonicalLot.id == SourceLot.canonical_lot_id)
                .join(ProcessedLot, ProcessedLot.id == SourceLot.processed_lot_id)
                .where(SourceLot.id == source.id)
            )
            is not None
        )
        duplicate_groups = session.execute(
            text("""
            SELECT source_system, external_id
            FROM processed_lots
            GROUP BY source_system, external_id
            HAVING count(*) > 1
        """)
        ).all()
        orphan_sources = session.scalar(
            text("""
            SELECT count(*)
            FROM source_lots AS s
            LEFT JOIN canonical_lots AS c ON c.id = s.canonical_lot_id
            WHERE c.id IS NULL
        """)
        )
        orphan_geo = session.scalar(
            text("""
            SELECT count(*)
            FROM lot_geo_snapshots AS g
            LEFT JOIN processed_lots AS p ON p.id = g.lot_id
            WHERE p.id IS NULL
        """)
        )
        assert duplicate_groups == []
        assert orphan_sources == 0
        assert orphan_geo == 0

def test_map_publication_source_lock_blocks_concurrent_pg_write(engine) -> None:
    """Use a disposable CI PostgreSQL schema; no production connection."""
    from sqlalchemy.exc import OperationalError
    from bankrotai.services.map_builder import map_source_fingerprint

    with Session(engine) as session:
        session.add(_lot(
            "map-publication-lock", current_geo_lat=57.6261,
            current_geo_lon=39.8845, current_price=100,
        ))
        session.commit()
        lot_id = session.scalar(
            select(ProcessedLot.id).where(ProcessedLot.external_id == "map-publication-lock")
        )
    with Session(engine) as publisher:
        publisher.execute(text("LOCK TABLE processed_lots IN SHARE MODE"))
        expected = map_source_fingerprint(publisher)
        # Independent connection must not write while promotion holds the lock.
        with Session(engine) as writer:
            writer.execute(text("SET LOCAL lock_timeout = '150ms'"))
            with pytest.raises(OperationalError):
                writer.execute(
                    text("UPDATE processed_lots SET current_price = 90 WHERE id = :id"),
                    {"id": lot_id},
                )
            writer.rollback()
        assert map_source_fingerprint(publisher) == expected
        publisher.commit()
    with Session(engine) as writer:
        writer.execute(
            text("UPDATE processed_lots SET current_price = 90 WHERE id = :id"),
            {"id": lot_id},
        )
        writer.commit()
    with Session(engine) as session:
        assert map_source_fingerprint(session) != expected




def test_postgres_data_integrity_audit_batches_geo_snapshots_and_detects_cycles(engine) -> None:
    from bankrotai.services.data_integrity_audit import audit_data_integrity

    with Session(engine) as session:
        first = _lot(
            "pg-data-integrity-cycle-a",
            source="integrity-test",
            source_system="integrity-test",
            current_geo_lat=57.6,
            current_geo_lon=39.8,
            current_geo_source="nspd",
            current_geo_confidence="high",
            current_geo_observed_at=datetime(2026, 12, 10, 10, 0),
        )
        second = _lot(
            "pg-data-integrity-cycle-b",
            source="integrity-test",
            source_system="integrity-test",
        )
        session.add_all((first, second))
        session.flush()
        first.duplicate_of_id = second.id
        second.duplicate_of_id = first.id
        session.add(LotGeoSnapshot(
            lot_id=first.id,
            geo_source="nspd",
            geo_method="cadastral",
            geo_confidence="high",
            centroid_lat=57.6,
            centroid_lon=39.8,
            observed_at=first.current_geo_observed_at,
            metadata_json={"source": "nspd", "query": "test", "attempts": []},
        ))
        session.commit()
        first_id, second_id = first.id, second.id

        report = audit_data_integrity(session, batch_size=1)
        assert report["issue_counts"]["duplicate_cycle"] >= 2
        assert report["issue_counts"]["processed_without_source"] >= 2
        assert report["issue_counts"]["geo_provenance_unconfirmed"] >= 1
        assert report["database_writes"] == 0

        session.query(LotGeoSnapshot).filter(LotGeoSnapshot.lot_id.in_((first_id, second_id))).delete(
            synchronize_session=False,
        )
        first.duplicate_of_id = None
        second.duplicate_of_id = None
        session.flush()
        session.delete(first)
        session.delete(second)
        session.commit()


def test_geo_network_release_uses_exact_failure_generation_on_postgres(engine, monkeypatch) -> None:
    from datetime import timedelta, timezone

    from bankrotai.db import GeoFailure
    from bankrotai.services import geo_wait_release

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    old_failure, next_retry = now - timedelta(minutes=3), now + timedelta(minutes=5)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()

    with scope() as session:
        lots = [_lot("pg-geo-wait-unchanged"), _lot("pg-geo-wait-updated")]
        session.add_all(lots)
        session.flush()
        unchanged, updated = (lot.id for lot in lots)
        for lot in lots:
            session.add(GeoFailure(
                lot_id=lot.id, status="network_wait", last_failed_at=old_failure, next_retry_at=next_retry,
                error_message='{"attempts":[{"source":"nspd","reason":"read_timeout"}]}',
            ))

    def health(provider):
        assert provider == "nspd"
        with scope() as session:
            row = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == updated))
            row.last_failed_at = now - timedelta(minutes=1)
        return (now - timedelta(minutes=2)).replace(tzinfo=timezone.utc).timestamp()

    monkeypatch.setattr(geo_wait_release, "last_available_success", health)
    assert geo_wait_release.release_waits(scope, now) == 1
    with scope() as session:
        observed = {
            row.lot_id: row.next_retry_at.replace(tzinfo=None)
            for row in session.scalars(select(GeoFailure).where(GeoFailure.lot_id.in_([unchanged, updated])))
        }
        assert observed == {unchanged: now, updated: next_retry}


def test_exact_parking_json_identity_tokens_are_safe_in_postgres(engine):
    from bankrotai.services.geo_parking_precision import parking_map_point_rejection
    from bankrotai.services.map_property_eligibility import map_property_evidence_columns, map_source_join_condition
    from test_geo_parking_precision import fixture

    with Session(engine) as session:
        row, source = fixture(session)
        row.current_geo_lat, row.current_geo_lon = 57.62, 39.89
        row.current_geo_source = "photon"
        for token in (True, "true", "bad-boolean", 1, {}, [], None):
            source.raw_data = {**source.raw_data, "detail_identity_verified": token}
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(source, "raw_data")
            session.flush()
            values = session.execute(select(*map_property_evidence_columns()).select_from(
                ProcessedLot).outerjoin(SourceLot, map_source_join_condition()).where(
                    ProcessedLot.id == row.id)).one()._mapping
            assert bool(parking_map_point_rejection(values)) is (token is True)
        session.rollback()


def test_postgres_building_projection_exact_json_proof_and_tamper(engine):
    from datetime import timezone
    from test_geo_building_precision import CASES, seed
    from bankrotai.services.geo_backfill import _save_geo_item
    from bankrotai.services.geo_building_projection import public_geo_projection_condition

    with Session(engine) as session:
        lot, _source, result = seed(session, CASES[0], commit=False)
        assert _save_geo_item(session, lot, result) == (True, "photon_building")
        session.flush()
        query = select(ProcessedLot.id).where(ProcessedLot.id == lot.id, public_geo_projection_condition())
        assert session.scalar(query) == lot.id
        _source.raw_data = {**_source.raw_data, "detail_identity_verified": "garbage"}
        session.flush()
        assert session.scalar(query) is None
        _source.raw_data = {**_source.raw_data, "detail_identity_verified": True}
        session.flush()
        assert session.scalar(query) == lot.id
        from sqlalchemy.orm.attributes import flag_modified
        _source.raw_data = {**_source.raw_data, "detail_identity_verified": 1}
        flag_modified(_source, "raw_data")
        session.flush()
        assert session.scalar(query) is None
        _source.raw_data = {**_source.raw_data, "detail_identity_verified": True}
        flag_modified(_source, "raw_data")
        session.flush()
        assert session.scalar(query) == lot.id
        original_raw = dict(_source.raw_data)
        for value in ("Квартира; автомобиль", "Квартира и 2 квартиры"):
            _source.raw_data = {**original_raw, "raw": {"lotDescription": value}}
            session.flush()
            assert session.scalar(query) is None
        # Restoring identical source evidence, even with its JSON keys reordered,
        # restores proof without a new snapshot or raw data duplication.
        _source.raw_data = dict(reversed(list(original_raw.items())))
        flag_modified(_source, "raw_data")
        session.flush()
        assert session.scalar(query) == lot.id
        from bankrotai.services.source_verification_metadata import ingestion_metadata
        refreshed = ingestion_metadata(original_raw, original_raw,
            run_id="12345678-1234-4234-8234-123456789abc", observed_at=datetime(2027, 1, 2, 12, 31, 45, 123456, tzinfo=timezone.utc))
        _source.raw_data = refreshed
        session.flush()
        assert session.scalar(query) == lot.id
        for invalid in ({"ingestion_run_id": "Квартира; автомобиль"},
                        {"ingestion_observed_at": {"lotDescription": "Квартира и 2 квартиры"}},
                        {"ingestion_run_id": None}, {"ingestion_observed_at": 20270101},
                        {"ingestion_observed_at": "2027-99-01T00:00:00+00:00"},
                        {"raw": {"ingestion_run_id": "Квартира; автомобиль"}}):
            _source.raw_data = {**refreshed, **invalid}
            session.flush()
            assert session.scalar(query) is None
        _source.raw_data = refreshed
        session.flush()
        assert session.scalar(query) == lot.id
        snapshot = session.scalar(select(LotGeoSnapshot).where(LotGeoSnapshot.lot_id == lot.id))
        snapshot.metadata_json = {**snapshot.metadata_json, "source_identity": {
            "source_system": lot.source_system, "external_id": "unrelated-publication"}}
        session.flush()
        assert session.scalar(query) is None
        session.rollback()


def test_postgres_combined_building_and_parking_precision_counts_once(engine):
    from test_geo_precision_integration import assert_composed_precision

    for confidence, parking in (("high", True), ("building", True), ("building", False)):
        with Session(engine) as session:
            from sqlalchemy import update
            session.execute(update(ProcessedLot).values(is_archived=True))
            session.execute(update(MapDataset).values(is_current=False))
            assert_composed_precision(session, confidence, parking=parking)
            session.rollback()


def test_ik12_final_recheck_locks_projection_and_failure_against_concurrent_writer(engine):
    from sqlalchemy import update
    from sqlalchemy.exc import DBAPIError
    from bankrotai.db import GeoFailure
    from bankrotai.services.ik12_recovery import _locked_current

    # Runs only in CI's disposable PostgreSQL fixture. No GEO provider calls.
    with Session(engine) as s:
        lot = _lot("synthetic-ik12-final-lock", cadastral_number="76:23:010101:1")
        s.add(lot)
        s.flush()
        lot_id = lot.id
        failure = GeoFailure(lot_id=lot_id, status="deferred_no_match", attempt_count=7,
            error_message='{"attempts":[{"source":"nspd_cadastral","reason":"no_coordinates"}]}')
        s.add(failure)
        s.flush()
        failure_id = failure.id
        s.commit()
    try:
        with Session(engine) as locked:
            assert locked.execute(_locked_current(lot_id)).first() is not None
            for statement in (
                update(ProcessedLot).where(ProcessedLot.id == lot_id).values(cadastral_number="76:23:010101:999"),
                update(GeoFailure).where(GeoFailure.id == failure_id).values(status="resolved"),
            ):
                with Session(engine) as writer:
                    writer.execute(text("SET LOCAL lock_timeout = '200ms'"))
                    with pytest.raises(DBAPIError) as raised:
                        writer.execute(statement)
                    assert getattr(raised.value.orig, "sqlstate", None) == "55P03"
                    writer.rollback()
            locked.rollback()
        # After the final transaction releases the locks, the ordinary writer
        # proceeds. The next eligibility read observes the changed failure.
        with Session(engine) as writer:
            writer.execute(update(GeoFailure).where(GeoFailure.id == failure_id).values(status="resolved"))
            writer.commit()
        with Session(engine) as fresh:
            assert fresh.execute(_locked_current(lot_id)).first() is None
    finally:
        with Session(engine) as cleanup:
            cleanup.delete(cleanup.get(GeoFailure, failure_id))
            cleanup.delete(cleanup.get(ProcessedLot, lot_id))
            cleanup.commit()


def test_postgres_terminal_finalizer_retries_real_lock_timeout(engine):
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy import event
    from bankrotai.services.ingestion import NationwideIngestionService
    from bankrotai.services.database_contention import is_database_lock_contention

    def configure(session):
        session.execute(text("SET LOCAL lock_timeout = '100ms'"))
        return session

    factory = sessionmaker(bind=engine)
    service = NationwideIngestionService(lambda: configure(factory()))
    run_id = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    service._mark_run_running(run_id)
    observed = threading.Event()

    @event.listens_for(engine, "handle_error")
    def observe(context):
        if is_database_lock_contention(context.original_exception):
            observed.set()

    payload = {"status": "partial", "sources": [{"status": "failed"}]}
    try:
        with engine.begin() as blocker:
            blocker.execute(text("LOCK TABLE lot_sync_runs IN SHARE MODE"))
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(service._finalize_run, run_id, payload)
                try:
                    assert observed.wait(5), "Expected genuine SQLSTATE 55P03"
                finally:
                    blocker.commit()
                future.result(timeout=10)
    finally:
        event.remove(engine, "handle_error", observe)
    with factory() as s:
        run = s.get(LotSyncRun, run_id)
        assert run.status == "partial" and run.result_json == payload
        assert run.lease_expires_at is None


def test_pg_promotion_admission_does_not_block_live_writers(engine):
    from bankrotai.services.ingestion import NationwideIngestionService
    from bankrotai.services.map_builder import _PROMOTION_ADVISORY_LOCK_KEY
    from bankrotai.services.map_page_write import MapPromotionBusy, require_map_write_admission

    factory = lambda: Session(engine)
    # Shared admission first: publisher refuses without taking any relation lock.
    with factory() as admit:
        require_map_write_admission(admit)
        result = _promote_map_dataset(factory, dataset_id=-1, expected_current_id=None)
        assert result == {"status": "deferred", "reason": "map_promotion_write_window"}
        admit.rollback()

    # Exclusive first: admission must fail before creating or updating a run.
    with factory() as promoter:
        promoter.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _PROMOTION_ADVISORY_LOCK_KEY})
        with pytest.raises(MapPromotionBusy):
            NationwideIngestionService(factory).create_run(
                triggered_by="ci", trigger_type="auction_dates", total_sources=1,
            )
        promoter.rollback()

    # Uncoordinated prior relation writer: publisher NOWAIT releases every lock.
    with factory() as writer:
        writer.execute(text("LOCK TABLE source_lots IN ROW EXCLUSIVE MODE"))
        result = _promote_map_dataset(factory, dataset_id=-1, expected_current_id=None)
        assert result == {"status": "deferred", "reason": "map_promotion_relation_busy"}
        with factory() as another:
            another.execute(text("LOCK TABLE processed_lots IN ROW EXCLUSIVE MODE NOWAIT"))
            another.rollback()
        writer.rollback()

    # Active date owner: early defer before any SHARE locks; heartbeat/finalize work.
    with factory() as session:
        active = LotSyncRun(id="pg-map-fence-active", trigger_type="auction_dates", status="running")
        session.add(active)
        session.commit()
    try:
        result = _promote_map_dataset(factory, dataset_id=-1, expected_current_id=None)
        assert result["status"] == "deferred" and result["blockers"] == ["ingestion_in_progress"]
        with factory() as heartbeat:
            heartbeat.execute(text("SET LOCAL lock_timeout = '150ms'"))
            heartbeat.execute(text("UPDATE lot_sync_runs SET heartbeat_at = now() WHERE id = :id"),
                              {"id": "pg-map-fence-active"})
            heartbeat.commit()
    finally:
        with factory() as session:
            session.query(LotSyncRun).filter_by(id="pg-map-fence-active").delete()
            session.commit()


def test_pg_maintenance_defers_before_writes_during_promotion(engine):
    from bankrotai.services.ingestion import NationwideIngestionService
    from bankrotai.services.auction_expiry import AuctionExpiryDeferred
    from bankrotai.services.map_builder import _PROMOTION_ADVISORY_LOCK_KEY
    from bankrotai.services.map_page_write import MapPromotionBusy
    from bankrotai.services.price_schedule import recalculate_public_offer_prices

    factory = lambda: Session(engine)
    with factory() as promoter:
        promoter.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _PROMOTION_ADVISORY_LOCK_KEY})
        with pytest.raises(AuctionExpiryDeferred) as exc:
            NationwideIngestionService(factory)._expire_elapsed_auctions()
        assert exc.value.archived == 0
        with pytest.raises(MapPromotionBusy):
            recalculate_public_offer_prices(factory)
        promoter.rollback()
