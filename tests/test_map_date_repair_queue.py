from types import SimpleNamespace

from sqlalchemy import select

from bankrotai.db import AppSetting
from bankrotai.services.map_date_repair_queue import REPAIR_KEY, queue_postdeploy_date_repair
from test_gis_batch_persistence import sessions
from test_map_auction_dates import mapped


def test_postdeploy_queue_only_unblocked_exact_repair_sources_once():
    factory = sessions()
    mapped(factory, count=2, source="m-ets.ru")
    with factory() as session:
        session.add(AppSetting(key="source_paused:lot-online.ru", value="true"))
        session.commit()
    calls = []

    def enqueue(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(id="test-task")

    result = queue_postdeploy_date_repair(factory, enqueue=enqueue)
    assert result["status"] == "queued"
    assert result["candidate_counts"] == {"m-ets.ru": 2}
    assert "lot-online.ru" in result["blocked"]
    assert calls == [{"kwargs": {"sources": ["m-ets.ru"]}, "countdown": 30}]
    assert queue_postdeploy_date_repair(factory, enqueue=enqueue)["status"] == "already_submitted"
    with factory() as session:
        assert session.scalar(select(AppSetting).where(AppSetting.key == REPAIR_KEY)) is not None
    assert len(calls) == 1


def test_postdeploy_queue_leaves_blocked_source_untouched():
    factory = sessions()
    mapped(factory, count=1, source="m-ets.ru")
    with factory() as session:
        session.add(AppSetting(key="source_paused:m-ets.ru", value="true"))
        session.commit()

    def enqueue(**kwargs):
        raise AssertionError("blocked source must not be queued")

    result = queue_postdeploy_date_repair(factory, enqueue=enqueue)
    assert result["status"] == "no_eligible_candidates"
    with factory() as session:
        assert session.scalar(select(AppSetting).where(AppSetting.key == REPAIR_KEY)) is None


def test_postdeploy_queue_does_not_duplicate_an_active_date_run():
    from bankrotai.db import LotSyncRun

    factory = sessions()
    mapped(factory, count=2, source="m-ets.ru")
    with factory() as session:
        session.add(LotSyncRun(
            id="active-date-run", triggered_by="existing", trigger_type="auction_dates",
            status="running", total_sources=1,
        ))
        session.commit()

    def enqueue(**kwargs):
        raise AssertionError("an active auction_dates run must not be duplicated")

    result = queue_postdeploy_date_repair(factory, enqueue=enqueue)
    assert result == {"status": "existing_date_run", "run_id": "active-date-run"}
    with factory() as session:
        assert session.scalar(select(AppSetting).where(AppSetting.key == REPAIR_KEY)) is None


def test_new_repair_key_allows_one_postdeploy_run_after_previous_release_marker():
    factory = sessions()
    mapped(factory, count=2, source="m-ets.ru")
    with factory() as session:
        session.add(AppSetting(
            key="map_dates_repair_20261207_v2", value='{"status":"queued","task_id":"old-task"}'
        ))
        session.commit()
    calls = []

    def enqueue(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(id="new-task")

    result = queue_postdeploy_date_repair(factory, enqueue=enqueue)
    assert result["status"] == "queued"
    assert calls == [{"kwargs": {"sources": ["m-ets.ru"]}, "countdown": 30}]
    assert queue_postdeploy_date_repair(factory, enqueue=enqueue)["status"] == "already_submitted"
    assert len(calls) == 1
