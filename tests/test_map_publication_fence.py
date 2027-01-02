"""Publication-fence regression tests; disposable SQLite only, no production writes."""
from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from bankrotai.db import Base, BackgroundTaskState, LotSyncRun, MapDataset, ProcessedLot
from bankrotai.services import map_builder


def _db():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as s:
        s.add_all([
            MapDataset(version="old", is_current=True, status="ready",
                       point_count=0, tile_count=0),
            MapDataset(version="new", is_current=False, status="building",
                       point_count=0, tile_count=0),
        ])
        s.commit()
    return factory


def _ids(factory):
    with factory() as s:
        return (
            s.scalar(select(MapDataset.id).where(MapDataset.version == "old")),
            s.scalar(select(MapDataset.id).where(MapDataset.version == "new")),
        )


def _assert_old_preserved(factory):
    with factory() as s:
        assert s.scalar(select(MapDataset.version).where(MapDataset.is_current.is_(True))) == "old"


def test_concurrent_write_rejects_candidate_and_preserves_old(monkeypatch):
    factory = _db()
    old, new = _ids(factory)
    monkeypatch.setattr(map_builder, "map_source_fingerprint", lambda s: "changed")
    result = map_builder._promote_map_dataset(
        factory, dataset_id=new, expected_current_id=old,
        expected_source_fingerprint="original",
    )
    assert result["reason"] == "source_changed_during_build"
    _assert_old_preserved(factory)


def test_geo_queue_blocks_promotion_then_rerun_succeeds(monkeypatch):
    factory = _db()
    old, new = _ids(factory)
    monkeypatch.setattr(map_builder, "map_source_fingerprint", lambda s: "stable")
    with factory() as s:
        s.add(BackgroundTaskState(
            task_id="geo-test", task_type="geocoding", status="running"
        ))
        s.commit()
    blocked = map_builder._promote_map_dataset(
        factory, dataset_id=new, expected_current_id=old,
        expected_source_fingerprint="stable",
    )
    assert blocked["reason"] == "upstream_work_in_progress"
    assert "geo_in_progress" in blocked["blockers"]
    _assert_old_preserved(factory)
    # A rejected candidate is immutable: retry with a freshly staged dataset.
    with factory() as s:
        s.scalar(select(BackgroundTaskState).where(
            BackgroundTaskState.task_id == "geo-test")).status = "completed"
        s.add(MapDataset(version="retry", status="building", is_current=False))
        s.commit()
        retry_id = s.scalar(select(MapDataset.id).where(MapDataset.version == "retry"))
    result = map_builder._promote_map_dataset(
        factory, dataset_id=retry_id, expected_current_id=old,
        expected_source_fingerprint="stable",
    )
    assert result["status"] == "published"
    with factory() as s:
        assert s.scalar(select(MapDataset.version).where(MapDataset.is_current.is_(True))) == "retry"


def test_failed_geo_job_is_not_mistaken_for_running_job():
    factory = _db()
    with factory() as s:
        s.add(BackgroundTaskState(
            task_id="geo-failed", task_type="geocoding", status="failed"
        ))
        s.commit()
        # Prior failures need operational review but are not active writes.
        assert map_builder.map_publication_blockers(s) == []


def test_active_ingestion_blocks_publication():
    factory = _db()
    with factory() as s:
        s.add(LotSyncRun(id="active", trigger_type="manual", status="running"))
        s.commit()
        assert "ingestion_in_progress" in map_builder.map_publication_blockers(s)


def test_exact_fingerprint_detects_non_timestamp_price_and_status_edits():
    """A live change to a non-max timestamp row cannot silently publish old tiles."""
    factory = _db()
    with factory() as session:
        session.add(ProcessedLot(
            source_system="fixture", external_id="one", title="Plot",
            category="land", region_code="76", auction_status="active",
            current_geo_lat=57.62, current_geo_lon=39.89,
            start_price=100, current_price=90,
        ))
        session.commit()
        before = map_builder.map_source_fingerprint(session)
        lot = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "one"))
        lot.current_price = 80
        session.commit()
        after_price = map_builder.map_source_fingerprint(session)
        assert before != after_price
        lot.auction_status = "closed"
        session.commit()
        after_status = map_builder.map_source_fingerprint(session)
        assert after_price != after_status
        lot.current_geo_lat = 57.61
        session.commit()
        assert after_status != map_builder.map_source_fingerprint(session)


def test_exact_fingerprint_ignores_non_map_fields():
    factory = _db()
    with factory() as session:
        session.add(ProcessedLot(
            source_system="fixture", external_id="two", title="Plot",
            category="land", current_geo_lat=57.62, current_geo_lon=39.89,
        ))
        session.commit()
        before = map_builder.map_source_fingerprint(session)
        lot = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == "two"))
        lot.ai_recommendation = "Non-public analysis update"
        session.commit()
        assert map_builder.map_source_fingerprint(session) == before


def test_fingerprint_tracks_sale_membership_evidence():
    factory = _db()
    with factory() as session:
        lot = ProcessedLot(source_system="fixture", external_id="membership", title="Premises",
                           category="commercial_room", current_geo_lat=57.62, current_geo_lon=39.89)
        session.add(lot)
        session.commit()
        before = map_builder.map_source_fingerprint(session)
        lot.description = "Предмет аукциона: передача в аренду"
        session.commit()
        after_description = map_builder.map_source_fingerprint(session)
        assert before != after_description
        lot.address = "A corrected source address"
        session.commit()
        assert after_description != map_builder.map_source_fingerprint(session)


def test_source_only_exclusion_invalidates_map_even_without_processed_link():
    from bankrotai.db import CanonicalLot, SourceLot
    factory = _db()
    with factory() as session:
        lot = ProcessedLot(source_system="fixture", external_id="negative", title="Квартира",
                           category="apartment", current_geo_lat=57.62, current_geo_lon=39.89)
        canonical = CanonicalLot(canonical_key="negative", title=lot.title)
        session.add_all([lot, canonical])
        session.flush()
        source = SourceLot(source_system=lot.source_system, external_id=lot.external_id,
                           canonical_lot_id=canonical.id, processed_lot_id=None, raw_data={})
        session.add(source)
        session.commit()
        before = map_builder.map_source_fingerprint(session)
        source.raw_data = {"source_sale_eligibility": False}
        session.commit()
        assert before != map_builder.map_source_fingerprint(session)


def test_signed_manifest_is_create_only():
    from datetime import datetime, timezone
    from bankrotai.services.map_object_store import _signed_headers

    args = dict(
        method="PUT", endpoint="https://s3.example.test",
        bucket="maps", key="datasets/v1/manifest.json",
        body=b"{}", content_type="application/json; charset=utf-8",
        cache_control="public, max-age=60",
        access_key="ACCESS", secret_key="SECRET", region="ru-1",
        now=datetime(2026, 11, 8, tzinfo=timezone.utc),
    )
    _, normal = _signed_headers(**args)
    _, guarded = _signed_headers(**args, create_only=True)
    assert "If-None-Match" not in normal
    assert guarded["If-None-Match"] == "*"
    assert "if-none-match" in guarded["Authorization"]
    assert guarded["Authorization"] != normal["Authorization"]


def test_manifest_precondition_failure_is_not_silently_overwritten():
    from unittest.mock import Mock
    from bankrotai.core import AppSettings
    from bankrotai.services.map_object_store import _put_object

    settings = AppSettings(
        map_object_store_enabled=True,
        map_object_store_endpoint="https://s3.example.test",
        map_object_store_bucket="maps",
        map_object_store_access_key="ACCESS",
        map_object_store_secret_key="SECRET",
    )
    reject = Mock(return_value=Mock(status_code=412, text="already exists"))
    import pytest
    with pytest.raises(RuntimeError, match="412"):
        _put_object(
            settings, "datasets/v1/manifest.json", b"{}",
            cache_control="public, max-age=60", put=reject, create_only=True,
        )
    assert reject.call_count == 1
    assert reject.call_args.kwargs["headers"]["If-None-Match"] == "*"


def test_geo_failure_during_build_rejects_candidate_and_preserves_old():
    from datetime import timedelta
    factory = _db()
    old, new = _ids(factory)
    with factory() as session:
        candidate = session.get(MapDataset, new)
        session.add(BackgroundTaskState(
            task_id="geo-failed-this-build", task_type="geocoding",
            status="failed", finished_at=candidate.created_at + timedelta(seconds=1),
        ))
        session.commit()
    result = map_builder._promote_map_dataset(
        factory, dataset_id=new, expected_current_id=old,
    )
    assert result["reason"] == "upstream_work_in_progress"
    assert "geo_failed_during_build" in result["blockers"]
    _assert_old_preserved(factory)


def test_historical_geo_failure_does_not_poison_new_build():
    from datetime import timedelta

    factory = _db()
    _, new = _ids(factory)
    with factory() as session:
        candidate = session.get(MapDataset, new)
        session.add(BackgroundTaskState(
            task_id="old-geo-failure", task_type="geocoding", status="failed",
            finished_at=candidate.created_at - timedelta(days=3),
        ))
        session.commit()
        assert map_builder.map_publication_blockers(
            session, since=candidate.created_at
        ) == []


def test_scheduled_ingestion_blocks_and_terminal_run_still_checks_fingerprint():
    factory = _db()
    old, new = _ids(factory)
    with factory() as s:
        active = LotSyncRun(id="active", trigger_type="scheduled_incr", status="running")
        s.add(active)
        s.commit()
        assert map_builder.map_publication_blockers(s) == ["ingestion_in_progress"]
        active.status = "success"
        s.commit()
        assert not map_builder.map_publication_blockers(s)
    result = map_builder._promote_map_dataset(factory, dataset_id=new, expected_current_id=old,
                                               expected_source_fingerprint="stale")
    assert result["reason"] == "source_changed_during_build"
    _assert_old_preserved(factory)


def test_all_active_durable_runs_block_even_when_fingerprint_is_consistent():
    for trigger in ("scheduled_incr", "auction_dates", "scheduled_full", "manual_full", "scheduled_retry"):
        factory = _db()
        old, new = _ids(factory)
        with factory() as s:
            s.add(LotSyncRun(id="active", trigger_type=trigger, status="running"))
            s.commit()
            fingerprint = map_builder.map_source_fingerprint(s)
            assert map_builder.map_publication_blockers(s) == ["ingestion_in_progress"]
        result = map_builder._promote_map_dataset(factory, dataset_id=new, expected_current_id=old,
                                                   expected_source_fingerprint=fingerprint)
        assert result["reason"] == "upstream_work_in_progress"
        _assert_old_preserved(factory)


def test_shared_write_admission_is_nonblocking():
    from unittest.mock import Mock
    import pytest
    from bankrotai.services.map_page_write import MapPromotionBusy, require_map_write_admission

    session = Mock()
    session.get_bind.return_value.dialect.name = "postgresql"
    session.scalar.return_value = False
    with pytest.raises(MapPromotionBusy):
        require_map_write_admission(session)
    assert session.scalar.call_count == 1
    assert "pg_try_advisory_xact_lock_shared" in str(session.scalar.call_args.args[0])
    assert session.scalar.call_args.args[1]["key"] == map_builder._PROMOTION_ADVISORY_LOCK_KEY


def test_page_write_waits_for_exclusive_map_lock_and_times_out(monkeypatch):
    import asyncio
    from unittest.mock import Mock, AsyncMock
    import pytest
    from bankrotai.services.map_page_write import wait_for_map_promotion

    session = Mock()
    session.get_bind.return_value.dialect.name = "postgresql"
    session.scalar.side_effect = [False, True, False]
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    asyncio.run(wait_for_map_promotion(session))
    sleep.assert_awaited_once()
    assert "pg_try_advisory_xact_lock_shared" in str(session.scalar.call_args.args[0])
    assert session.scalar.call_args.args[1]["key"] == map_builder._PROMOTION_ADVISORY_LOCK_KEY
    with pytest.raises(TimeoutError):
        asyncio.run(wait_for_map_promotion(session, deadline_seconds=0))
