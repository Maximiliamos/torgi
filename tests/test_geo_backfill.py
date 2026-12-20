from __future__ import annotations

from contextlib import contextmanager
import json
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from bankrotai.core import utc_now
from bankrotai.db import AppSetting, BackgroundTaskState, Base, GeoFailure, LotGeoSnapshot, ProcessedLot
from bankrotai.geo import CadastralObjectResult
from bankrotai.services import geo_backfill


def test_paused_geocoding_does_not_start_provider_work(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()

    with scope() as session:
        session.add(AppSetting(key="geocoding_paused", value="true"))

    def must_not_resolve(*_args, **_kwargs):
        raise AssertionError("provider must not run while geocoding is paused")

    monkeypatch.setattr(geo_backfill, "resolve_lot_geo", must_not_resolve)
    result = geo_backfill.geocode_pending_lots(scope, progress_task_id="geo-paused")

    assert result["status"] == "paused"
    assert result["queued"] == 0
    with scope() as session:
        state = session.scalar(select(BackgroundTaskState).where(BackgroundTaskState.task_id == "geo-paused"))
        assert state is not None
        assert state.status == "paused"


def test_geocode_pending_lots_persists_snapshot(monkeypatch) -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    with scope() as session:
        lot = ProcessedLot(
            external_id="geo-backfill-1",
            source="test",
            source_system="test",
            title="Земельный участок",
            description="",
            category="land",
            region_name="Ярославская область",
            address="Ярославль, улица Свободы, 1",
            auction_status="active",
        )
        session.add(lot)
        session.add(
            ProcessedLot(
                external_id="geo-backfill-archived",
                source="test",
                source_system="test",
                title="Архивный участок",
                description="",
                category="land",
                address="Ярославль, улица Свободы, 2",
                auction_status="expired",
                is_archived=True,
            )
        )
        retry_lot = ProcessedLot(
            external_id="geo-backfill-retry",
            source="test",
            source_system="test",
            title="Старый неуспешный адрес",
            description="",
            category="land",
            address="Ярославль, неизвестный адрес",
            auction_status="active",
        )
        session.add(retry_lot)
        session.flush()
        session.add(
            GeoFailure(
                lot_id=retry_lot.id,
                status="queued",
                attempt_count=2,
                error_message="previous failure",
                last_failed_at=utc_now(),
                next_retry_at=utc_now(),
            )
        )
        lot_id = lot.id

    monkeypatch.setattr(
        geo_backfill,
        "resolve_lot_geo",
        lambda *_args, **_kwargs: CadastralObjectResult(
            query="Ярославль, улица Свободы, 1",
            lat=57.6261,
            lon=39.8845,
            source="fixture",
            confidence="high",
        ),
    )

    result = geo_backfill.geocode_pending_lots(scope, limit=1)

    assert result["queued"] == result["processed"] == result["geocoded"] == 1
    assert result["failed"] == 0
    assert result["status"] == "completed"
    assert result["percent"] == 100.0
    with scope() as session:
        snapshot = session.scalar(select(LotGeoSnapshot).where(LotGeoSnapshot.lot_id == lot_id))
        assert snapshot is not None
        assert snapshot.centroid_lat == 57.6261
        lot = session.get(ProcessedLot, lot_id)
        assert lot is not None
        assert lot.current_geo_lat == 57.6261
        assert lot.current_geo_lon == 39.8845
        assert lot.current_geo_source == "fixture"
        assert lot.current_geo_confidence == "high"
        assert lot.current_geo_observed_at == snapshot.observed_at
        assert lot.geo_input_hash is not None
        assert len(lot.geo_input_hash) == 64


def test_low_confidence_result_is_not_retried_until_geo_input_changes(monkeypatch) -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    with scope() as session:
        lot = ProcessedLot(
            external_id="geo-backfill-low-confidence",
            source="test",
            source_system="test",
            title="Участок с неточным адресом",
            description="",
            category="land",
            address="Ярославская область",
            auction_status="active",
        )
        session.add(lot)
        session.flush()
        lot_id = lot.id

    calls = 0

    def resolve(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return CadastralObjectResult(
            query="Ярославская область",
            lat=57.6261,
            lon=39.8845,
            source="fixture",
            confidence="low",
        )

    monkeypatch.setattr(geo_backfill, "resolve_lot_geo", resolve)

    first = geo_backfill.geocode_pending_lots(scope, limit=1)
    second = geo_backfill.geocode_pending_lots(scope, limit=1)

    assert first["queued"] == first["processed"] == 1
    assert first["geocoded"] == 0
    assert first["failed"] == 1
    assert second["queued"] == second["processed"] == second["geocoded"] == 0
    assert second["failed"] == 0
    assert calls == 1
    with scope() as session:
        lot = session.get(ProcessedLot, lot_id)
        assert lot is not None
        assert lot.needs_geo_check is True
        assert lot.geo_input_hash is not None
        assert lot.current_geo_lat is None and lot.current_geo_lon is None
        assert not session.scalars(select(LotGeoSnapshot).where(LotGeoSnapshot.lot_id == lot_id)).all()


def test_identical_inputs_share_one_bulk_provider_call(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()

    with scope() as session:
        for external_id in ("same-1", "same-2", "same-3"):
            session.add(
                ProcessedLot(
                    external_id=external_id,
                    source="test",
                    source_system="test",
                    title="Склад",
                    description="",
                    category="commercial",
                    region_name="Москва",
                    address="Москва, улица Тверская, дом 1",
                    auction_status="active",
                )
            )

    calls = 0

    def resolve(*_args, **kwargs):
        nonlocal calls
        calls += 1
        assert kwargs["bulk"] is True
        return CadastralObjectResult(
            query="Москва, улица Тверская, дом 1",
            lat=55.7558,
            lon=37.6176,
            source="fixture",
            confidence="high",
            address="Москва, улица Тверская, дом 1",
        )

    monkeypatch.setattr(geo_backfill, "resolve_lot_geo", resolve)
    result = geo_backfill.geocode_pending_lots(scope, limit=2, progress_task_id="geo-test")
    cached_result = geo_backfill.geocode_pending_lots(scope, limit=1, progress_task_id="geo-test-cached")

    assert calls == 1
    assert result["queued"] == result["geocoded"] == 2
    assert result["unique_queries"] == 1
    assert result["deduplicated"] == 1
    assert cached_result["cache_hits"] == 1
    assert cached_result["geocoded"] == 1
    with scope() as session:
        task = session.scalar(
            select(geo_backfill.BackgroundTaskState).where(geo_backfill.BackgroundTaskState.task_id == "geo-test")
        )
        assert task is not None
        assert task.status == "completed"
        assert task.progress_json["percent"] == 100.0


def test_failed_batch_reports_aggregate_reason_without_address(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()

    secret_address = "Москва, секретная улица, дом 77"
    with scope() as session:
        session.add(
            ProcessedLot(
                external_id="failed-reason",
                source="test",
                source_system="test",
                title="Склад",
                description="",
                category="commercial",
                address=secret_address,
                auction_status="active",
            )
        )

    monkeypatch.setattr(
        geo_backfill,
        "resolve_lot_geo",
        lambda *_args, **_kwargs: CadastralObjectResult(
            query=secret_address,
            source="geocoding_chain",
            confidence="none",
            status="GEOCODING_FAILED",
            attempts=[{"source": "photon", "valid": False, "reason": "locality_name_mismatch"}],
            error="No validated geocoding result",
        ),
    )

    result = geo_backfill.geocode_pending_lots(scope, limit=1)

    assert result["failed"] == 1
    assert result["failure_reasons"] == {"photon:locality_name_mismatch": 1}
    assert secret_address not in str(result["failure_reasons"])


def test_geo_input_hash_changes_when_alternate_cadastral_numbers_change() -> None:
    lot = ProcessedLot(
        external_id="multi-cad-hash",
        source="test",
        source_system="test",
        title="Комплекс имущества",
        description="",
        category="commercial",
        cadastral_number="76:23:050309:1108",
        cadastral_numbers=["76:23:050309:1108", "76:23:050309:2209"],
        auction_status="active",
    )
    first = geo_backfill.geo_input_hash(lot)
    lot.cadastral_numbers = ["76:23:050309:1108", "76:23:050309:3310"]
    second = geo_backfill.geo_input_hash(lot)
    assert first != second


def test_bulk_pipeline_passes_alternate_cadastral_numbers_to_resolver(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()

    primary = "76:23:050309:1108"
    alternate = "76:23:050309:2209"
    with scope() as session:
        session.add(
            ProcessedLot(
                external_id="multi-cad-bulk",
                source="test",
                source_system="test",
                title="Комплекс имущества",
                description="",
                category="commercial",
                cadastral_number=primary,
                cadastral_numbers=[primary, alternate],
                address="г. Ярославль, ул. Свердлова, д. 5",
                auction_status="active",
            )
        )

    captured: list[list[str] | None] = []

    def resolve(_cad, _address, **kwargs):
        captured.append(kwargs.get("cadastral_numbers"))
        return CadastralObjectResult(
            query=alternate,
            cadastral_number=alternate,
            lat=57.6291139,
            lon=39.8828543,
            source="nspd",
            confidence="high",
        )

    monkeypatch.setattr(geo_backfill, "resolve_lot_geo", resolve)
    result = geo_backfill.geocode_pending_lots(scope, limit=1)

    assert result["geocoded"] == 0
    assert captured == [[primary, alternate]]


def test_distinct_bulk_queries_run_with_bounded_parallelism(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()

    with scope() as session:
        for index in range(4):
            session.add(
                ProcessedLot(
                    external_id=f"parallel-{index}",
                    source="test",
                    source_system="test",
                    title="Склад",
                    description="",
                    category="commercial",
                    region_name="Москва",
                    address=f"Москва, улица Тверская, дом {index + 1}",
                    auction_status="active",
                )
            )

    guard = threading.Lock()
    active = 0
    maximum = 0

    def resolve(_cad, address, **_kwargs):
        nonlocal active, maximum
        with guard:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.03)
        with guard:
            active -= 1
        return CadastralObjectResult(
            query=address,
            address=address,
            lat=55.7558,
            lon=37.6176,
            source="fixture",
            confidence="high",
        )

    monkeypatch.setattr(geo_backfill, "resolve_lot_geo", resolve)
    result = geo_backfill.geocode_pending_lots(scope, limit=4)

    assert result["geocoded"] == 4
    assert maximum >= 2


def test_quality_audit_uses_latest_snapshot_and_reports_suspicious_matches() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = ProcessedLot(
            external_id="quality-1",
            source="test",
            source_system="test",
            title="Участок",
            description="",
            category="land",
            address="Московская область, д. Боково",
            auction_status="active",
        )
        session.add(lot)
        session.flush()
        lot_id = lot.id
        session.add_all(
            [
                LotGeoSnapshot(
                    id=100,
                    lot_id=lot_id,
                    geo_source="photon",
                    geo_method="address",
                    geo_confidence="medium",
                    centroid_lat=55.98,
                    centroid_lon=38.26,
                    observed_at=datetime(2026, 9, 17, 10, 0, 0),
                    metadata_json={"address": "Боково, Московская область"},
                ),
                LotGeoSnapshot(
                    id=1,
                    lot_id=lot_id,
                    geo_source="photon",
                    geo_method="address",
                    geo_confidence="medium",
                    centroid_lat=57.7,
                    centroid_lon=39.8,
                    observed_at=datetime(2026, 9, 17, 11, 0, 0),
                    metadata_json={"address": "Ярославль"},
                ),
            ]
        )
        session.commit()

        audit = geo_backfill.geocoding_quality_audit(session)

    assert audit["audited_lots"] == 1
    assert audit["locality_mismatch_count"] == 1
    assert audit["locality_mismatch_sample_lot_ids"] == [lot_id]


def test_ik12_recovery_resolves_existing_nspd_miss_without_parallel_fallback(monkeypatch) -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    with scope() as session:
        lot = ProcessedLot(
            external_id="ik12-recovery-success",
            source="test",
            source_system="test",
            title="Участок",
            description="",
            category="land",
            region_code="76",
            region_name="Ярославская область",
            cadastral_number="76:23:050309:1108",
            address="Ярославская область, город Ярославль",
            auction_status="active",
        )
        session.add(lot)
        session.flush()
        lot_id = lot.id
        session.add(
            GeoFailure(
                lot_id=lot.id,
                status="queued",
                attempt_count=6,
                error_message=json.dumps({
                    "error": "No validated coordinates",
                    "attempts": [
                        {"source": "nspd_cadastral", "valid": False, "reason": "no_coordinates"},
                        {"source": "address_geocoder", "valid": False, "reason": "no_coordinates"},
                    ],
                }, separators=(",", ":")),
                last_failed_at=utc_now(),
                next_retry_at=utc_now(),
            )
        )

    monkeypatch.setattr(
        geo_backfill.IK12_GEOCODER,
        "search_by_cadastral_number",
        lambda _cad: CadastralObjectResult(
            query="76:23:050309:1108",
            cadastral_number="76:23:050309:1108",
            lat=57.6261,
            lon=39.8845,
            source="ik12_cadastral",
            confidence="high",
            address="Ярославль, Ярославская область",
        ),
    )

    result = geo_backfill.run_ik12_recovery_batch(
        scope,
        limit=5,
        progress_task_id="ik12-test-success",
    )

    assert result["status"] == "completed"
    assert result["queued"] == result["processed"] == result["recovered"] == 1
    assert result["failed"] == 0
    with scope() as session:
        lot = session.get(ProcessedLot, lot_id)
        failure = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == lot_id))
        assert lot is not None
        assert lot.current_geo_source == "ik12_cadastral"
        assert lot.current_geo_lat == 57.6261
        assert lot.geo_input_hash is not None
        assert failure is not None
        assert failure.status == "resolved"
        state = session.scalar(
            select(BackgroundTaskState).where(BackgroundTaskState.task_id == "ik12-test-success")
        )
        assert state is not None
        assert state.task_type == "geocoding_ik12_recovery"
        assert state.result_json["recovered"] == 1


def test_ik12_recovery_miss_does_not_consume_normal_retry_budget(monkeypatch) -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    with scope() as session:
        lot = ProcessedLot(
            external_id="ik12-recovery-miss",
            source="test",
            source_system="test",
            title="Участок",
            description="",
            category="land",
            region_code="76",
            region_name="Ярославская область",
            cadastral_number="76:23:050309:9999",
            auction_status="active",
        )
        session.add(lot)
        session.flush()
        lot_id = lot.id
        session.add(
            GeoFailure(
                lot_id=lot.id,
                status="queued",
                attempt_count=6,
                error_message=json.dumps({
                    "error": "No validated coordinates",
                    "attempts": [
                        {"source": "nspd_cadastral", "valid": False, "reason": "no_coordinates"},
                    ],
                }, separators=(",", ":")),
                last_failed_at=utc_now(),
                next_retry_at=utc_now(),
            )
        )

    monkeypatch.setattr(
        geo_backfill.IK12_GEOCODER,
        "search_by_cadastral_number",
        lambda _cad: None,
    )

    result = geo_backfill.run_ik12_recovery_batch(scope, limit=5)

    assert result["queued"] == result["processed"] == result["failed"] == 1
    assert result["recovered"] == 0
    assert result["failure_reasons"] == {"no_coordinates": 1}
    with scope() as session:
        failure = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == lot_id))
        lot = session.get(ProcessedLot, lot_id)
        assert failure is not None
        assert failure.status == "queued"
        assert failure.attempt_count == 6
        assert lot is not None
        assert lot.current_geo_lat is None


def test_strategy_refresh_requeues_only_eligible_resolver_failures_once() -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    retryable_error = json.dumps({
        "error": "No validated geocoding result",
        "attempts": [
            {"source": "address_geocoder", "valid": False, "reason": "no_coordinates"},
        ],
    }, separators=(",", ":"))
    mismatch_error = json.dumps({
        "error": "No validated geocoding result",
        "attempts": [
            {"source": "photon", "valid": False, "reason": "locality_name_mismatch"},
        ],
    }, separators=(",", ":"))
    untouched_error = "HTTPSConnectionPool timed out"
    with scope() as session:
        lot_ids: dict[str, int] = {}
        for name, overrides in (
            ("provider_miss", {}),
            ("validation_mismatch", {}),
            ("operational_error", {}),
            ("resolved", {}),
            ("snapshot", {}),
            ("archived", {"is_archived": True}),
            ("scheduled", {"auction_status": "scheduled"}),
            ("closed", {"auction_status": "closed"}),
            ("expired", {"auction_status": "expired"}),
        ):
            lot = ProcessedLot(
                external_id=f"strategy-{name}",
                source="test",
                source_system="test",
                title="Участок",
                description="",
                category="land",
                address="Тестовый адрес",
                **{"auction_status": "active", **overrides},
            )
            session.add(lot)
            session.flush()
            lot_ids[name] = lot.id
        primary = session.get(ProcessedLot, lot_ids["provider_miss"])
        assert primary is not None
        duplicate = ProcessedLot(
            external_id="strategy-duplicate",
            source="test",
            source_system="test",
            title="Дубликат",
            description="",
            category="land",
            address="Тестовый адрес",
            auction_status="active",
            duplicate_of_id=primary.id,
        )
        session.add(duplicate)
        session.flush()
        lot_ids["duplicate"] = duplicate.id

        errors = {
            "provider_miss": retryable_error,
            "validation_mismatch": mismatch_error,
            "operational_error": untouched_error,
            "resolved": retryable_error,
            "snapshot": retryable_error,
            "archived": retryable_error,
            "scheduled": retryable_error,
            "closed": retryable_error,
            "expired": retryable_error,
            "duplicate": retryable_error,
        }
        for name, lot_id in lot_ids.items():
            session.add(
                GeoFailure(
                    lot_id=lot_id,
                    status="resolved" if name == "resolved" else "terminal",
                    attempt_count=8,
                    error_message=errors[name],
                    last_failed_at=datetime(2026, 9, 1),
                    next_retry_at=None,
                )
            )
        session.add(
            LotGeoSnapshot(
                lot_id=lot_ids["snapshot"],
                geo_source="fixture",
                geo_method="address",
                geo_confidence="high",
                centroid_lat=57.6261,
                centroid_lon=39.8845,
            )
        )

    with scope() as session:
        assert geo_backfill._refresh_failures_for_current_strategy(session) == 3
        failures = {
            failure.lot_id: failure
            for failure in session.scalars(select(GeoFailure)).all()
        }
        for name in ("provider_miss", "validation_mismatch", "scheduled"):
            failure = failures[lot_ids[name]]
            assert failure.status == "queued"
            assert failure.attempt_count == 0
            assert failure.next_retry_at is not None
            assert failure.error_message == errors[name]
            assert failure.last_failed_at == datetime(2026, 9, 1)
        for name in ("operational_error", "resolved", "snapshot", "archived", "closed", "expired", "duplicate"):
            failure = failures[lot_ids[name]]
            assert failure.status == ("resolved" if name == "resolved" else "terminal")
            assert failure.attempt_count == 8
            assert failure.next_retry_at is None
            assert failure.error_message == errors[name]
        marker = session.scalar(
            select(AppSetting).where(AppSetting.key == geo_backfill._GEO_STRATEGY_SETTING_KEY)
        )
        assert marker is not None
        assert marker.value == "applied"

    with scope() as session:
        session.add(
            AppSetting(
                key=f"{geo_backfill._GEO_STRATEGY_SETTING_PREFIX}2026-10-01-next-v1",
                value="applied",
            )
        )
        assert geo_backfill._refresh_failures_for_current_strategy(session) == 0


def test_strategy_refresh_rejects_nonretryable_structured_attempts() -> None:
    for reason in ("low_confidence", "coordinates_out_of_range", "provider_timeout"):
        assert not geo_backfill._is_strategy_retryable_failure(json.dumps({
            "error": "No validated geocoding result",
            "attempts": [{"source": "photon", "valid": False, "reason": reason}],
        }))
    assert geo_backfill._is_strategy_retryable_failure(json.dumps({
        "error": "No validated geocoding result",
        "attempts": [],
    }))


def test_geocoding_batch_prioritizes_cfo_before_newer_non_cfo(monkeypatch) -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    with scope() as session:
        session.add(
            AppSetting(
                key=geo_backfill._GEO_STRATEGY_SETTING_KEY,
                value="applied",
            )
        )
        cfo = ProcessedLot(
            external_id="priority-cfo",
            source="test",
            source_system="test",
            title="ЦФО",
            description="",
            category="land",
            region_code="76",
            region_name="Ярославская область",
            address="Ярославль, улица Свободы, 1",
            auction_status="active",
            last_update=utc_now() - timedelta(days=1),
        )
        other = ProcessedLot(
            external_id="priority-other",
            source="test",
            source_system="test",
            title="Не ЦФО",
            description="",
            category="land",
            region_code="66",
            region_name="Свердловская область",
            address="Екатеринбург, улица Ленина, 1",
            auction_status="active",
            last_update=utc_now(),
        )
        session.add_all([cfo, other])
        session.flush()
        cfo_id = cfo.id
        other_id = other.id

    seen: list[str | None] = []

    def resolve(_cadastral_number, address, **_kwargs):
        seen.append(address)
        return CadastralObjectResult(
            query=str(address or ""),
            lat=57.6261,
            lon=39.8845,
            source="fixture",
            confidence="high",
        )

    monkeypatch.setattr(geo_backfill, "resolve_lot_geo", resolve)
    result = geo_backfill.geocode_pending_lots(scope, limit=1)

    assert result["strategy_version"] == geo_backfill._GEO_STRATEGY_VERSION
    assert result["strategy_requeued"] == 0
    assert result["queued"] == result["processed"] == result["geocoded"] == 1
    assert seen == ["Ярославль, улица Свободы, 1"]
    with scope() as session:
        assert session.get(ProcessedLot, cfo_id).current_geo_lat == 57.6261
        assert session.get(ProcessedLot, other_id).current_geo_lat is None

def test_p9_canary_plan_is_bounded_cfo_first_and_non_mutating() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lots = [
            ProcessedLot(
                external_id="p9-cfo-address",
                source="test",
                source_system="test",
                title="Помещение",
                description="",
                category="commercial",
                region_code="76",
                region_name="Ярославская область",
                address="г. Ярославль, ул. Свободы, д. 10, корп. 2, пом. 15",
                auction_status="active",
            ),
            ProcessedLot(
                external_id="p9-cfo-cad",
                source="test",
                source_system="test",
                title="Участок",
                description="",
                category="land",
                region_code="76",
                region_name="Ярославская область",
                cadastral_number="76:23:010101:77",
                address="Ярославская область",
                auction_status="active",
            ),
            ProcessedLot(
                external_id="p9-noncfo",
                source="test",
                source_system="test",
                title="Помещение",
                description="",
                category="commercial",
                region_code="16",
                region_name="Республика Татарстан",
                address="г. Казань, ул. Баумана, д. 1, корп. 2",
                auction_status="active",
            ),
        ]
        session.add_all(lots)
        session.flush()
        session.add_all(
            [
                GeoFailure(
                    lot_id=lots[0].id,
                    status="deferred_validation",
                    attempt_count=3,
                    error_message="No validated coordinates",
                    last_failed_at=utc_now(),
                ),
                GeoFailure(
                    lot_id=lots[1].id,
                    status="deferred_no_match",
                    attempt_count=3,
                    error_message=json.dumps(
                        {
                            "error": "No validated geocoding result",
                            "attempts": [
                                {
                                    "source": "nspd_cadastral",
                                    "valid": False,
                                    "reason": "no_coordinates",
                                }
                            ],
                        }
                    ),
                    last_failed_at=utc_now(),
                ),
                GeoFailure(
                    lot_id=lots[2].id,
                    status="deferred_no_match",
                    attempt_count=3,
                    error_message="No validated coordinates",
                    last_failed_at=utc_now(),
                ),
            ]
        )
        session.commit()

        plan = geo_backfill.geo_quality_canary_plan(session, limit=1, cfo_only=True)
        statuses = list(session.scalars(select(GeoFailure.status)).all())

    assert plan["eligible"] == 1
    assert plan["cfo_only"] is True
    assert len(plan["sample_lot_ids"]) == 1
    assert set(statuses) == {"deferred_no_match", "deferred_validation"}


def test_p9_canary_requeue_is_idempotent_and_preserves_other_deferred_rows() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        chosen = ProcessedLot(
            external_id="p9-chosen",
            source="test",
            source_system="test",
            title="Помещение",
            description="",
            category="commercial",
            region_code="76",
            region_name="Ярославская область",
            address="г. Ярославль, ул. Свободы, д. 10, стр. 2",
            auction_status="active",
        )
        untouched = ProcessedLot(
            external_id="p9-untouched",
            source="test",
            source_system="test",
            title="Неизвестный объект",
            description="",
            category="commercial",
            region_code="76",
            region_name="Ярославская область",
            address="Ярославская область",
            auction_status="active",
        )
        session.add_all([chosen, untouched])
        session.flush()
        session.add_all(
            [
                GeoFailure(
                    lot_id=chosen.id,
                    status="deferred_no_match",
                    attempt_count=8,
                    error_message="No validated coordinates",
                    last_failed_at=utc_now(),
                ),
                GeoFailure(
                    lot_id=untouched.id,
                    status="deferred_no_match",
                    attempt_count=8,
                    error_message="No validated coordinates",
                    last_failed_at=utc_now(),
                ),
            ]
        )
        session.commit()

        first = geo_backfill.requeue_geo_quality_canary(session, limit=50, cfo_only=True)
        second = geo_backfill.requeue_geo_quality_canary(session, limit=50, cfo_only=True)
        chosen_failure = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == chosen.id))
        untouched_failure = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == untouched.id))

    assert first["requeued"] == 1
    assert second["requeued"] == 0
    assert chosen_failure is not None
    assert chosen_failure.status == "queued"
    assert chosen_failure.attempt_count == 0
    assert chosen_failure.next_retry_at is not None
    assert untouched_failure is not None
    assert untouched_failure.status == "deferred_no_match"



def test_explicit_replay_is_bounded_and_keeps_historical_holds(monkeypatch):
    import pytest

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()

    with scope() as session:
        for i, status in enumerate(["deferred_validation", "p7_queued", "terminal"], start=1):
            session.add(ProcessedLot(id=i, external_id=f"retry-{i}", source="test", source_system="test",
                                     title="Дом", category="house", address=f"Ярославль, ул. Свободы, {i}",
                                     auction_status="active", geo_input_hash="unchanged"))
            session.flush()
            session.add(GeoFailure(lot_id=i, status=status, attempt_count=1, last_failed_at=utc_now(),
                                   next_retry_at=utc_now() + timedelta(days=1), error_message="old"))
    with pytest.raises(ValueError):
        geo_backfill.geocode_pending_lots(scope, retry_selected_failures=True)
    monkeypatch.setattr(geo_backfill, "resolve_lot_geo", lambda *a, **k: None)
    result = geo_backfill.geocode_pending_lots(scope, lot_ids=[1, 2], retry_selected_failures=True)
    assert result["queued"] == 1
    with scope() as session:
        assert session.scalar(select(GeoFailure.status).where(GeoFailure.lot_id == 2)) == "p7_queued"
        assert session.scalar(select(GeoFailure.status).where(GeoFailure.lot_id == 3)) == "terminal"


def test_scheduled_geo_reserves_a_bounded_lane_for_old_due_network_waits(monkeypatch) -> None:
    import redis

    from bankrotai import tasks
    from bankrotai.services import map_publication_job

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()

    now = utc_now()
    with scope() as session:
        # The existing ranking would always prefer these new CFO lots to the old wait.
        lots = [
            ProcessedLot(external_id=f"wait-fairness-{i}", source="test", source_system="test",
                         title="Земельный участок", description="", category="land",
                         region_name="Ярославская область", region_code="76",
                         address=f"Ярославль, улица Свободы, {i}", auction_status="active")
            for i in range(1, 16)
        ]
        session.add_all(lots)
        session.flush()
        older, newer, future = (lot.id for lot in lots[-3:])
        for index, lot_id in enumerate((older, newer, future)):
            session.add(GeoFailure(
                lot_id=lot_id, status="network_wait", error_message="network failure fixture",
                last_failed_at=now - timedelta(minutes=3 - index),
                next_retry_at=now + timedelta(minutes=10) if index == 2 else now - timedelta(seconds=1),
            ))

    class NoRedis:
        @classmethod
        def from_url(cls, *_args, **_kwargs):
            return cls()

        def close(self):
            pass

    monkeypatch.setattr(map_publication_job, "map_needs_geo_pause", lambda _: False)
    monkeypatch.setattr(tasks, "SessionLocal", scope)
    monkeypatch.setattr(tasks, "_GEO_BATCH_LIMIT", 10)
    monkeypatch.setattr(tasks, "_schedule_geocode_continuation", lambda _: {"status": "queued"})
    monkeypatch.setattr(tasks, "_mark_map_dirty", lambda _: None)
    monkeypatch.setattr(redis, "Redis", NoRedis)
    monkeypatch.setattr(geo_backfill, "network_health_snapshot", lambda: {})
    monkeypatch.setattr(geo_backfill, "_refresh_failures_for_current_strategy", lambda _: 0)
    monkeypatch.setattr(geo_backfill, "requeue_localities_once", lambda _: 0)
    monkeypatch.setattr(geo_backfill, "requeue_locality_repairs", lambda _: 0)
    monkeypatch.setattr(geo_backfill, "resolve_lot_geo", lambda *args, **kwargs: CadastralObjectResult(
        query=kwargs.get("address") or "", lat=57.6261, lon=39.8845, source="fixture", confidence="high",
    ))

    with scope() as session:
        before = geo_backfill.geocoding_progress(session)
    result = tasks.geocode_pending_lots_task.run()
    assert result["queued"] == result["processed"] == result["geocoded"] == 10
    assert older in result["geocoded_lot_ids"]["fixture"]
    assert result["network_retry_selected"] == result["network_retry_geocoded"] == 1
    assert newer not in result["geocoded_lot_ids"]["fixture"]
    assert future not in result["geocoded_lot_ids"]["fixture"]
    with scope() as session:
        after = geo_backfill.geocoding_progress(session)
    assert (before["network_wait"], before["network_wait_due"], before["network_wait_cooling_down"]) == (3, 2, 1)
    assert (after["network_wait"], after["network_wait_due"], after["network_wait_cooling_down"]) == (2, 1, 1)
