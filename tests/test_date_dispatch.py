from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import select

from bankrotai import tasks
from bankrotai.connectors.registry.torgi_gov import TorgiGovConnector
from bankrotai.db import LotSyncRun, SourceLot, utc_now
from bankrotai.logic import persist_lot
from bankrotai.services import date_dispatch as dispatch
from bankrotai.services.map_auction_dates import RECEIPT
from test_gis_batch_persistence import sessions


@pytest.mark.parametrize("trigger", ["scheduled_incr", "scheduled_full", "manual_full"])
def test_long_catalogue_does_not_lose_date_job_and_duplicate_ticks_are_ignored(trigger):
    now = utc_now()
    with sessions()() as session:
        session.add(LotSyncRun(id="previous", trigger_type="auction_dates", triggered_by=dispatch.AUTO,
                               status="success", created_at=now-timedelta(hours=9),
                               finished_at=now-timedelta(hours=8)))
        catalogue = LotSyncRun(id="nation", trigger_type=trigger, status="running",
                               created_at=now-timedelta(hours=7))
        session.add(catalogue)
        session.flush()
        assert dispatch.scheduled_plan(session, now=now) == (False, None)
        catalogue.status = "partial"
        catalogue.finished_at = now
        session.flush()
        assert dispatch.scheduled_plan(session, now=now) == (True, None)
        session.add(LotSyncRun(id="first", trigger_type="auction_dates", triggered_by=dispatch.AUTO,
                               status="partial", created_at=now, finished_at=now,
                               result_json={"more_sources": ["torgi.gov.ru"]}))
        session.flush()
        assert dispatch.scheduled_plan(session, now=now) == (False, None)
        assert dispatch.scheduled_plan(session, now=now, parent_run_id="previous") == (False, None)
        assert dispatch.scheduled_plan(session, now=now, parent_run_id="first") == (True, ["torgi.gov.ru"])
        assert dispatch.scheduled_plan(session, now=now+timedelta(minutes=16)) == (True, ["torgi.gov.ru"])


def test_automatic_gis_detail_repair_survives_next_shallow_catalogue(monkeypatch):
    factory = sessions()
    connector = TorgiGovConnector(concurrency=1)
    listing = dict(id="21000012550000001036_1", noticeNumber="21000012550000001036", lotNumber="1",
                   lotName="Продажа недвижимого имущества", lotDescription="Земельный участок",
                   lotStatus="APPLICATIONS_SUBMISSION", categoryCode="10", typeTransaction="sale",
                   biddEndTime="2026-11-16T12:00:00Z", priceMin=100000)
    with factory() as session:
        persist_lot(session, connector.client._normalize_api_lot(listing))
        session.commit()
        assert session.scalar(select(SourceLot)).application_start_at is None
    response = Mock()
    response.json.return_value = dict(listing, biddStartTime="2026-11-01T06:00:00Z",
                                       auctionStartDate="2026-11-19T07:00:00Z")
    get = Mock(return_value=response)
    monkeypatch.setattr(connector.client.session, "get", get)
    original = dispatch.MapAuctionDateRefresh
    monkeypatch.setattr(dispatch, "MapAuctionDateRefresh",
                        lambda *a, **kw: original(*a, connector_factory=lambda _: connector, **kw))
    monkeypatch.setattr("redis.Redis.from_url", Mock(return_value=MagicMock()))
    dirty = Mock()
    settings = SimpleNamespace(api_read_only=False, redis_url="redis://localhost")
    tick = tasks.celery_app.conf.beat_schedule["refresh-published-map-auction-dates"]
    assert tick["schedule"] == 900
    result = dispatch.run_date_refresh(Mock(), factory, settings, dirty, **tick["kwargs"])
    assert result["date_fields_updated"] == {"application_start_at": 1, "auction_at": 1}
    dirty.assert_called_once()
    assert get.call_args.args[0].endswith("/lotcards/21000012550000001036_1")
    with factory() as session:
        persist_lot(session, connector.client._normalize_api_lot(listing))
        session.commit()
        row = session.scalar(select(SourceLot))
        assert row.application_start_at == datetime(2026, 11, 1, 9)
        assert row.auction_at == datetime(2026, 11, 19, 10)
        assert row.raw_data[RECEIPT]["external_id"] == row.external_id
    assert dispatch.run_date_refresh(Mock(), factory, settings, dirty, **tick["kwargs"])["status"] == "skipped"
    get.assert_called_once()


def test_bounded_date_batches_cover_all_pages_without_including_archived_rows(monkeypatch):
    from bankrotai.services import map_auction_dates as dates
    from test_gis_batch_persistence import make_lot
    monkeypatch.setattr(dates, "_DATE_BATCH", 2)
    factory = sessions()
    with factory() as session:
        for index in range(7):
            persist_lot(session, make_lot(f"bidexpert:{index}", "bidexpert.ru"))
        session.flush()
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        rows[1].is_archived = True
        rows[4].source_status = "closed"
        session.commit()
        assert dates.candidates(session, None, "bidexpert.ru") == [
            rows[i].id for i in (0, 2, 3, 5, 6)
        ]


def test_closures_allow_publication_before_next_wave(monkeypatch):
    from unittest.mock import AsyncMock

    factory = sessions()
    settings = SimpleNamespace(api_read_only=False, redis_url="redis://localhost")
    monkeypatch.setattr(dispatch, "date_refresh_specs", lambda *a, **kw: ["source"])
    service = Mock()
    service.create_run.return_value = "wave"
    monkeypatch.setattr(dispatch, "MapAuctionDateRefresh", Mock(return_value=service))
    for closed, more, delay in [(1, ["source"], 720), (0, ["source"], 30), (1, [], None)]:
        client, task, dirty = MagicMock(), Mock(), Mock()
        task.apply_async.return_value.id = "next-wave"
        monkeypatch.setattr("redis.Redis.from_url", Mock(return_value=client))
        service.run = AsyncMock(return_value={"closed_publications": closed,
            "more_sources": more, "date_fields_updated": {"auction_at": 1}})
        result = dispatch.run_date_refresh(task, factory, settings, dirty, scheduled=True)
        conn = client.__enter__.return_value
        dirty.assert_called_once_with(conn)
        if closed and more:
            conn.set.assert_called_once_with(dispatch.GEO_YIELD_KEY, "1", ex=600)
        else:
            conn.set.assert_not_called()
        if more:
            task.apply_async.assert_called_once_with(kwargs={"sources": more,
                "include_unmapped": True, "scheduled": True, "parent_run_id": "wave"}, countdown=delay)
            assert result["continuation_task_id"] == task.apply_async.return_value.id
        else:
            task.apply_async.assert_not_called()


def test_catalogue_pause_blocks_scheduled_date_requests_including_continuations():
    from bankrotai.db import AppSetting
    factory = sessions()
    service = dispatch.MapAuctionDateRefresh(factory, scheduled=True)
    with factory() as session:
        assert dispatch.scheduled_plan(session, now=utc_now()) == (True, None)
        session.add(AppSetting(key="catalogue_paused", value="true"))
        session.commit()
        assert dispatch.scheduled_plan(session, now=utc_now()) == (False, None)
        assert dispatch.scheduled_plan(session, now=utc_now(), parent_run_id="prior") == (False, None)
        assert "paused" in service._access_error(session, "torgi-russia.ru")


def test_deferred_marketplace_survives_other_source_continuations(monkeypatch):
    from bankrotai.db import LotSyncSourceRun

    factory = sessions()
    now = utc_now()
    blocked = {"torgi-russia.ru"}
    inspected = []

    def gate(session, source):
        inspected.append(source)
        return "still blocked" if source in blocked else None

    monkeypatch.setattr(dispatch, "source_access_error", gate)
    with factory() as session:
        earlier = LotSyncRun(id="early", trigger_type="auction_dates", triggered_by=dispatch.AUTO,
                             status="partial", created_at=now - timedelta(hours=2),
                             finished_at=now - timedelta(hours=1))
        latest = LotSyncRun(id="latest", trigger_type="auction_dates", triggered_by=dispatch.AUTO,
                            status="partial", created_at=now - timedelta(minutes=31),
                            finished_at=now - timedelta(minutes=30),
                            result_json={"more_sources": ["lot-online.ru"]})
        session.add_all([earlier, latest])
        session.flush()
        for source in ("bidexpert.ru", "torgi-russia.ru", "tbankrot.ru", "centerr.ru"):
            session.add(LotSyncSourceRun(sync_run_id=earlier.id, source_system=source, status="failed",
                                         finished_at=earlier.finished_at, checkpoint_json={"phase": "access_deferred"}))
        session.add(LotSyncSourceRun(sync_run_id=latest.id, source_system="centerr.ru", status="success",
                                     finished_at=latest.finished_at, checkpoint_json={"phase": "complete"}))
        session.flush()
        assert dispatch.scheduled_plan(session, now=now) == (True, ["lot-online.ru", "bidexpert.ru"])
        assert "tbankrot.ru" not in inspected and "centerr.ru" not in inspected
        latest.result_json = {"more_sources": []}
        session.flush()
        assert dispatch.scheduled_plan(session, now=now) == (True, ["bidexpert.ru"])
        blocked.add("bidexpert.ru")
        assert dispatch.scheduled_plan(session, now=now) == (False, None)
        assert dispatch.scheduled_plan(session, now=now, parent_run_id="early") == (False, None)
