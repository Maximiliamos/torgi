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
