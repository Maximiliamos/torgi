from __future__ import annotations

from bankrotai import tasks
from bankrotai.services import geo_backfill, map_builder


class FakeRedis:
    values: dict[str, str] = {}

    @classmethod
    def from_url(cls, *_args, **_kwargs):
        return cls()

    def set(self, key: str, value: str, **_kwargs) -> None:
        self.values[key] = str(value)

    def setnx(self, key: str, value: str) -> bool:
        if key in self.values:
            return False
        self.values[key] = str(value)
        return True

    def get(self, key: str):
        return self.values.get(key)

    def getdel(self, key: str):
        return self.values.pop(key, None)

    def pipeline(self, transaction: bool = True):
        del transaction
        return self

    def execute(self):
        return []

    def eval(self, _script: str, _numkeys: int, *keys: str):
        values = [self.values.get(key) for key in keys]
        for key in keys:
            self.values.pop(key, None)
        return values

    def close(self) -> None:
        return None


def test_scheduled_geocoding_uses_visible_progress_and_defers_map_build(monkeypatch) -> None:
    import redis

    captured: dict = {}

    def geocode(_factory, **kwargs):
        captured.update(kwargs)
        return {
            "queued": tasks._GEO_BATCH_LIMIT,
            "processed": tasks._GEO_BATCH_LIMIT,
            "geocoded": 100,
        }

    FakeRedis.values = {}
    monkeypatch.setattr(geo_backfill, "geocode_pending_lots", geocode)
    monkeypatch.setattr(redis, "Redis", FakeRedis)
    monkeypatch.setattr(
        tasks,
        "_schedule_geocode_continuation",
        lambda depth: {
            "status": "queued",
            "task_id": "geo-next",
            "countdown_seconds": 2,
            "continuation_depth": depth,
        },
    )

    result = tasks.geocode_pending_lots_task.run()

    assert captured["limit"] == tasks._GEO_BATCH_LIMIT == 500
    assert captured["progress_task_id"].startswith("celery-")
    assert result["map_dataset_build"]["status"] == "dirty"
    assert result["map_dataset_build"]["quiet_seconds"] == tasks._MAP_PUBLICATION_QUIET_SECONDS
    assert result["map_dataset_build"]["maximum_delay_seconds"] == tasks._MAP_PUBLICATION_MAX_DELAY_SECONDS
    assert result["continuation"]["status"] == "queued"
    assert FakeRedis.values[tasks._MAP_DIRTY_KEY] == "1"


def test_geocoding_continuation_is_bounded(monkeypatch) -> None:
    import redis

    monkeypatch.setattr(
        geo_backfill,
        "geocode_pending_lots",
        lambda *_args, **_kwargs: {
            "queued": tasks._GEO_BATCH_LIMIT,
            "processed": tasks._GEO_BATCH_LIMIT,
            "geocoded": 0,
        },
    )
    monkeypatch.setattr(redis, "Redis", FakeRedis)

    result = tasks.geocode_pending_lots_task.run(
        continuation_depth=tasks._GEO_CONTINUATION_MAX_BATCHES - 1
    )

    assert result["continuation"] == {
        "status": "bounded_stop",
        "completed_batches": tasks._GEO_CONTINUATION_MAX_BATCHES,
        "max_batches": tasks._GEO_CONTINUATION_MAX_BATCHES,
        "resume": "celery-beat",
    }


def test_partial_geocoding_batch_does_not_schedule_continuation(monkeypatch) -> None:
    import redis

    monkeypatch.setattr(
        geo_backfill,
        "geocode_pending_lots",
        lambda *_args, **_kwargs: {"queued": 37, "processed": 37, "geocoded": 0},
    )
    monkeypatch.setattr(redis, "Redis", FakeRedis)
    result = tasks.geocode_pending_lots_task.run()
    assert "continuation" not in result


def test_beat_keeps_geo_watchdogs_and_minute_map_publication_watchdog() -> None:
    schedule = tasks.celery_app.conf.beat_schedule
    assert schedule["geocode-pending-lots"]["schedule"] == 300.0
    assert schedule["recover-ik12-cadastral-misses"]["schedule"] == 300.0
    map_schedule = schedule["publish-dirty-map-dataset"]["schedule"]
    assert map_schedule.minute == set(range(60))
    assert tasks._MAP_PUBLICATION_QUIET_SECONDS == 180
    assert tasks._MAP_PUBLICATION_MIN_INTERVAL_SECONDS == 600
    assert tasks._MAP_PUBLICATION_MAX_DELAY_SECONDS == 900
    assert tasks._GEO_CONTINUATION_MAX_BATCHES == 8
    assert "refresh-nationwide-sources-fast" not in schedule
    full_schedule = schedule["refresh-nationwide-sources-full"]["schedule"]
    assert full_schedule.hour == {6, 18}
    assert full_schedule.minute == {0}
    # Scheduled mode still discovers every catalogue page; only unchanged
    # independently verified details may be reused.
    assert schedule["refresh-nationwide-sources-full"]["args"] == ("incremental",)
    source_probe = schedule["probe-source-network-health"]["schedule"]
    assert source_probe.hour == {5, 17}
    assert source_probe.minute == {55}


def test_heavy_tasks_use_isolated_queues() -> None:
    routes = tasks.celery_app.conf.task_routes
    assert routes["bankrotai.tasks.nationwide_lot_sync_task"]["queue"] == "ingestion"
    assert routes["bankrotai.tasks.geocode_pending_lots_task"]["queue"] == "geocoding"
    assert routes["bankrotai.tasks.recover_ik12_geo_task"]["queue"] == "geocoding"
    assert routes["bankrotai.tasks.build_map_dataset_task"]["queue"] == "map"
    assert tasks.celery_app.conf.task_default_queue == "maintenance"


def test_dirty_map_publication_is_coalesced(monkeypatch) -> None:
    import redis

    class EmptySession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def scalar(self, *_args, **_kwargs):
            return None

    FakeRedis.values = {
        tasks._MAP_DIRTY_KEY: "1",
        tasks._MAP_DIRTY_SINCE_KEY: "1",
        tasks._MAP_DIRTY_LAST_CHANGE_KEY: "1",
    }
    monkeypatch.setattr(redis, "Redis", FakeRedis)
    monkeypatch.setattr(tasks, "SessionLocal", lambda: EmptySession())
    monkeypatch.setattr(tasks.time, "time", lambda: 10_000)
    monkeypatch.setattr(tasks, "_schedule_map_dataset_build", lambda: {"status": "queued", "task_id": "map-1"})

    assert tasks.publish_dirty_map_dataset_task.run()["status"] == "queued"
    assert tasks.publish_dirty_map_dataset_task.run() == {"status": "skipped", "reason": "map-not-dirty"}


def test_automatic_cleanup_keeps_safe_retention_arguments(monkeypatch) -> None:
    calls: list[dict] = []

    def cleanup(_factory, **kwargs):
        calls.append(dict(kwargs))
        return {
            "candidate_dataset_count": 1,
            "candidate_versions": ["old-r6-bundle-s3"],
            "deleted_versions": ["old-r6-bundle-s3"] if kwargs["apply"] else [],
        }

    deleted: list[list[str]] = []
    monkeypatch.setattr(map_builder, "cleanup_map_datasets", cleanup)
    monkeypatch.setattr(
        "bankrotai.services.map_object_store.delete_retired_dataset_manifests",
        lambda versions: deleted.append(list(versions)) or {"status": "deleted", "deleted": len(versions)},
    )

    result = tasks.cleanup_old_map_datasets_task.run()

    assert calls == [
        {
            "retain_previous_ready": 2,
            "min_age_hours": 1,
            "building_min_age_hours": 6,
            "apply": False,
        },
        {
            "retain_previous_ready": 2,
            "min_age_hours": 1,
            "building_min_age_hours": 6,
            "apply": True,
        },
    ]
    assert deleted == [["old-r6-bundle-s3"]]
    assert result["manifest_retention"]["status"] == "deleted"


def test_ik12_recovery_marks_map_dirty_only_when_it_recovers(monkeypatch) -> None:
    import redis

    FakeRedis.values = {}
    monkeypatch.setattr(
        geo_backfill,
        "run_ik12_recovery_batch",
        lambda *_args, **_kwargs: {
            "status": "completed",
            "queued": 5,
            "processed": 5,
            "recovered": 2,
            "failed": 3,
        },
    )
    monkeypatch.setattr(redis, "Redis", FakeRedis)
    result = tasks.recover_ik12_geo_task.run()

    assert result["recovered"] == 2
    assert result["map_dataset_build"]["status"] == "dirty"
    assert result["map_dataset_build"]["quiet_seconds"] == tasks._MAP_PUBLICATION_QUIET_SECONDS
    assert result["map_dataset_build"]["maximum_delay_seconds"] == tasks._MAP_PUBLICATION_MAX_DELAY_SECONDS
    assert FakeRedis.values[tasks._MAP_DIRTY_KEY] == "1"



def test_map_build_failure_retains_retry_generation_until_success(monkeypatch):
    import pytest
    import redis

    class Session:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def scalar(self, *_args): return None

    class Lock:
        def acquire(self, **_kwargs): return True
        def release(self): pass

    class Redis(FakeRedis):
        def lock(self, *_args, **_kwargs): return Lock()

    FakeRedis.values = {}
    monkeypatch.setattr(redis, "Redis", Redis)
    monkeypatch.setattr(tasks, "SessionLocal", Session)
    monkeypatch.setattr(tasks.time, "time", lambda: 10_000)
    monkeypatch.setattr(map_builder, "map_source_fingerprint", lambda _session: "fresh-fingerprint")
    monkeypatch.setattr(map_builder, "map_publication_blockers", lambda _session: [])
    builds = []
    def build(_factory):
        builds.append(1)
        if len(builds) == 1:
            raise RuntimeError("Map source changed during tile build")
        return {"promotion_status": "published", "version": "fresh-version"}
    monkeypatch.setattr(map_builder, "build_map_dataset", build)
    monkeypatch.setattr(tasks.cleanup_old_map_datasets_task, "delay", lambda: None)
    with pytest.raises(RuntimeError, match="source changed"):
        tasks.build_map_dataset_task.run()
    assert FakeRedis.values[tasks._MAP_DIRTY_KEY] == "1"
    monkeypatch.setattr(tasks.time, "time", lambda: 10_200)
    monkeypatch.setattr(tasks, "_schedule_map_dataset_build", lambda: {"status": "queued"})
    assert tasks.publish_dirty_map_dataset_task.run()["status"] == "queued"
    assert tasks._MAP_DIRTY_KEY not in FakeRedis.values
    assert tasks.build_map_dataset_task.run()["promotion_status"] == "published"
    assert len(builds) == 2
    assert FakeRedis.values[tasks._MAP_SOURCE_FINGERPRINT_KEY] == "fresh-fingerprint"
    def reject(_factory):
        builds.append(1)
        return {"stage": "coverage_preflight", "promotion_status": "rejected", "status": "rejected"}
    monkeypatch.setattr(map_builder, "build_map_dataset", reject)
    assert tasks.build_map_dataset_task.run()["status"] == "rejected"
    assert tasks.build_map_dataset_task.run()["reason"] == "unchanged-coverage-rejection"
    assert len(builds) == 3
    monkeypatch.setattr(map_builder, "map_source_fingerprint", lambda _session: "changed")
    assert tasks.build_map_dataset_task.run()["status"] == "rejected"
    assert len(builds) == 4



def test_map_build_defers_before_heavy_work_while_ingestion_is_running(monkeypatch):
    import redis

    class Session:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
    class Lock:
        def acquire(self, **_kwargs): return True
        def release(self): pass
    class Redis(FakeRedis):
        def lock(self, *_args, **_kwargs): return Lock()

    FakeRedis.values = {}
    monkeypatch.setattr(redis, "Redis", Redis)
    monkeypatch.setattr(tasks, "SessionLocal", Session)
    monkeypatch.setattr(map_builder, "map_publication_blockers", lambda _session: ["ingestion_in_progress"])
    monkeypatch.setattr(map_builder, "build_map_dataset", lambda _: (_ for _ in ()).throw(AssertionError("must not build")))
    result = tasks.build_map_dataset_task.run()
    assert result["status"] == "deferred"
    assert result["blockers"] == ["ingestion_in_progress"]
    assert FakeRedis.values[tasks._MAP_DIRTY_KEY] == "1"


def test_periodic_geo_respects_map_lock_and_publication_retry(monkeypatch):
    import redis
    from bankrotai.services.map_publication_job import MAP_BUILD_LOCK, GEO_YIELD_KEY
    monkeypatch.setattr(redis, "Redis", FakeRedis)
    for key in (MAP_BUILD_LOCK, GEO_YIELD_KEY):
        monkeypatch.setattr(FakeRedis, "values", {key: "1"})
        for task in (tasks.geocode_pending_lots_task, tasks.recover_ik12_geo_task):
            assert task.run()["reason"] == "map_publication"


def test_bulk_circuit_does_not_consume_more_batches(monkeypatch):
    import redis
    monkeypatch.setattr(redis, "Redis", FakeRedis)
    monkeypatch.setattr(FakeRedis, "values", {})
    monkeypatch.setattr(geo_backfill, "geocode_pending_lots", lambda *a, **kw: {
        "queued": 500, "processed": 500, "geocoded": 0,
        "failure_reasons": {"nspd_cadastral:circuit_open": 249, "nspd_cadastral_alt:circuit_open": 250},
    })
    assert tasks.geocode_pending_lots_task.run()["continuation"]["reason"] == "provider_cooldown"


def test_blocked_map_yields_one_bounded_window_without_forcing_publication(monkeypatch):
    import redis
    from bankrotai.services.map_publication_job import GEO_YIELD_KEY

    class Session:
        def __enter__(self): return self
        def __exit__(self, *_args): return False

    class Lock:
        def acquire(self, **_kwargs): return True
        def release(self): pass

    windows = []

    class Redis(FakeRedis):
        def lock(self, *_args, **_kwargs): return Lock()
        def set(self, key, value, **kwargs):
            if key == GEO_YIELD_KEY:
                windows.append(kwargs["ex"])
            super().set(key, value)

    monkeypatch.setattr(FakeRedis, "values", {})
    monkeypatch.setattr(redis, "Redis", Redis)
    monkeypatch.setattr(tasks, "SessionLocal", Session)
    monkeypatch.setattr(map_builder, "map_publication_blockers", lambda _: ["geo_in_progress"])
    assert tasks.build_map_dataset_task.run()["status"] == "deferred"
    assert windows == [300]
    assert FakeRedis.values[tasks._MAP_DIRTY_KEY] == "1"
    assert tasks.geocode_pending_lots_task.run()["reason"] == "map_publication"

def test_map_promotion_deferred_preserves_concurrent_dirty_generation(monkeypatch):
    import redis

    class Session:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def scalar(self, *_args): return None

    class Lock:
        def acquire(self, **_kwargs): return True
        def release(self): pass

    class Redis(FakeRedis):
        def lock(self, *_args, **_kwargs): return Lock()

    FakeRedis.values = {tasks._MAP_SOURCE_FINGERPRINT_KEY: "old-fingerprint"}
    monkeypatch.setattr(redis, "Redis", Redis)
    monkeypatch.setattr(tasks, "SessionLocal", Session)
    monkeypatch.setattr(tasks.time, "time", lambda: 10100)
    monkeypatch.setattr(map_builder, "map_source_fingerprint", lambda _session: "new-fingerprint")
    monkeypatch.setattr(map_builder, "map_publication_blockers", lambda _session: [])

    def deferred(_factory):
        # A writer changed data while the build was in flight.
        FakeRedis.values[tasks._MAP_DIRTY_KEY] = "1"
        FakeRedis.values[tasks._MAP_DIRTY_SINCE_KEY] = "10000"
        FakeRedis.values[tasks._MAP_DIRTY_LAST_CHANGE_KEY] = "10000"
        return {"promotion_status": "deferred", "status": "deferred",
                "reason": "map_promotion_relation_busy"}

    monkeypatch.setattr(map_builder, "build_map_dataset", deferred)
    result = tasks.build_map_dataset_task.run()
    assert result["status"] == "deferred"
    assert FakeRedis.values[tasks._MAP_DIRTY_KEY] == "1"
    assert FakeRedis.values[tasks._MAP_DIRTY_SINCE_KEY] == "10000"
    assert FakeRedis.values[tasks._MAP_SOURCE_FINGERPRINT_KEY] == "old-fingerprint"
