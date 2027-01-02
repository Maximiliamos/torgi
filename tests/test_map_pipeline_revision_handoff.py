"""Deployment handoff regressions: disposable DB and stubbed normal notification only."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bankrotai import tasks
from bankrotai.db import LotSyncRun, MapDataset, utc_now
from bankrotai.services import map_builder
from bankrotai.services.map_publication_integrity import exact_map_input_fingerprint
from bankrotai.services.map_publication_job import (
    MAP_BUILD_LOCK, current_map_pipeline_state, request_current_pipeline_publication,
    publish_current_map_dataset,
)
from test_geocoding_tasks import FakeRedis
from test_gis_batch_persistence import sessions


@pytest.mark.parametrize("enabled,layout,suffix", [(False,"tiles",""), (True,"tiles","-s3"),
                                                  (True,"regional-bundles-v1","-bundle-s3")])
@pytest.mark.parametrize("stale_revision", ["r19", "r20"])
def test_revision_handoff_marks_once_and_polls_read_only_even_when_ingestion_running(monkeypatch, enabled, layout, suffix, stale_revision):
    import redis
    FakeRedis.values = {}
    monkeypatch.setattr(redis, "Redis", FakeRedis)
    monkeypatch.setattr(tasks.time, "time", lambda: 10_000)
    factory = sessions()
    settings = SimpleNamespace(map_object_store_enabled=enabled, map_object_store_layout=layout, redis_url="stub")
    with factory() as session:
        old = MapDataset(version=f"old-{stale_revision}" + suffix, is_current=True, status="ready", published_at=utc_now())
        session.add_all([old, LotSyncRun(id="normal-scheduled", trigger_type="auction_dates", status="running")])
        session.commit()
    state = current_map_pipeline_state(factory, settings=settings)
    assert not state["matches"] and state["current_version"] == f"old-{stale_revision}" + suffix
    assert state["expected_revision"] == "r21"
    marked = request_current_pipeline_publication(factory, settings=settings,
        mark_dirty=tasks._mark_map_dirty, dirty_key=tasks._MAP_DIRTY_KEY)
    assert marked["notification"] == "marked_dirty"
    original = dict(FakeRedis.values)
    monkeypatch.setattr(tasks.time, "time", lambda: 10_100)
    repeat = request_current_pipeline_publication(factory, settings=settings,
        mark_dirty=tasks._mark_map_dirty, dirty_key=tasks._MAP_DIRTY_KEY)
    assert repeat["notification"] == "already_pending" and FakeRedis.values == original
    assert not current_map_pipeline_state(factory, settings=settings)["matches"]
    assert FakeRedis.values == original
    with factory() as session:
        assert map_builder.map_publication_blockers(session) == ["ingestion_in_progress"]
        current = session.scalar(select(MapDataset).where(MapDataset.is_current.is_(True)))
        assert current.version == f"old-{stale_revision}" + suffix and current.status == "ready"
        run = session.scalar(select(LotSyncRun))
        assert run.status == "running"  # notification neither kills nor changes the scheduled task
        current.is_current = False
        session.add(MapDataset(version="new-r21" + suffix, is_current=True, status="ready", published_at=utc_now()))
        session.commit()
    assert current_map_pipeline_state(factory, settings=settings)["matches"]
    assert request_current_pipeline_publication(factory, settings=settings,
        mark_dirty=tasks._mark_map_dirty, dirty_key=tasks._MAP_DIRTY_KEY)["notification"] == "not_needed"
    assert FakeRedis.values == original


def test_existing_build_lock_does_not_enqueue_or_consume_dirty(monkeypatch):
    import redis
    FakeRedis.values = {MAP_BUILD_LOCK: "existing-owner"}
    monkeypatch.setattr(redis, "Redis", FakeRedis)
    settings = SimpleNamespace(map_object_store_enabled=False, map_object_store_layout="tiles", redis_url="stub")
    state = request_current_pipeline_publication(sessions(), settings=settings,
        mark_dirty=lambda _: pytest.fail("already-running build must not be duplicated"), dirty_key=tasks._MAP_DIRTY_KEY)
    assert not state["matches"] and state["notification"] == "build_in_progress"
    assert FakeRedis.values == {MAP_BUILD_LOCK: "existing-owner"}


@pytest.mark.parametrize("enabled,layout,suffix", [(False,"tiles",""), (True,"regional-bundles-v1","-bundle-s3")])
def test_stock_fingerprint_skip_requires_current_revision(monkeypatch, enabled, layout, suffix):
    import redis
    class Lock:
        def acquire(self, **_kwargs): return True
        def release(self): pass
    class Redis(FakeRedis):
        def lock(self, *_args, **_kwargs): return Lock()
    FakeRedis.values = {tasks._MAP_SOURCE_FINGERPRINT_KEY: "same-fingerprint"}
    monkeypatch.setattr(redis, "Redis", Redis)
    factory = sessions()
    settings = SimpleNamespace(map_object_store_enabled=enabled, map_object_store_layout=layout,
        redis_url="stub", min_map_coverage_ratio=0.9, min_map_points=1)
    with factory() as session:
        session.add(MapDataset(version="old-r19"+suffix, is_current=True, status="ready", published_at=utc_now()))
        session.commit()
        old = exact_map_input_fingerprint(session, revision="r19", layout=layout, object_store_enabled=enabled)
        new = exact_map_input_fingerprint(session, revision="r21", layout=layout, object_store_enabled=enabled)
        assert old != new  # same DB data cannot have the same fingerprint across a revision bump
    monkeypatch.setattr(map_builder,"map_source_fingerprint",lambda _: "same-fingerprint")
    calls = []
    monkeypatch.setattr(map_builder,"build_map_dataset",lambda _: calls.append(1) or {
        "status":"rejected", "promotion_status":"rejected", "stage":"coverage_preflight"})
    result = publish_current_map_dataset(factory, settings=settings, mark_dirty=tasks._mark_map_dirty,
        cleanup=lambda: None, fingerprint_key=tasks._MAP_SOURCE_FINGERPRINT_KEY)
    assert calls == [1] and result["promotion_status"] == "rejected"
    assert FakeRedis.values[tasks._MAP_DIRTY_KEY] == "1"  # rejected normal build keeps retry; no override
    with factory() as session:
        assert session.scalar(select(MapDataset.version).where(MapDataset.is_current.is_(True))) == "old-r19"+suffix
    again = publish_current_map_dataset(factory, settings=settings, mark_dirty=tasks._mark_map_dirty,
        cleanup=lambda: None, fingerprint_key=tasks._MAP_SOURCE_FINGERPRINT_KEY)
    assert again["reason"] == "unchanged-coverage-rejection" and calls == [1]


@pytest.mark.parametrize("version,status,published", [
    ("new-r21-s3", "ready", True),  # wrong layout for configured DB API
    ("new-r21", "building", True),
    ("new-r21", "ready", False),
])
def test_stale_layout_or_unpublished_candidate_is_not_current_pipeline(version, status, published):
    settings = SimpleNamespace(map_object_store_enabled=False, map_object_store_layout="tiles", redis_url="stub")
    factory = sessions()
    with factory() as session:
        session.add(MapDataset(version=version, is_current=True, status=status,
                               published_at=utc_now() if published else None))
        session.commit()
    state = current_map_pipeline_state(factory, settings=settings)
    assert state["current_dataset_count"] == 1 and not state["matches"]
