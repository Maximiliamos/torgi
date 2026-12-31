import asyncio
from datetime import datetime, timedelta, timezone

import pytest
import requests
from sqlalchemy import select

from bankrotai.db import MapDataset, MapTile, ProcessedLot, SourceHealthState, SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services.map_auction_dates import (
    MapAuctionDateRefresh, RECEIPT, apply_dates, candidates, date_refresh_specs, published_map_lot_ids,
)
from bankrotai.services.source_auction_facts import source_auction_date
from test_gis_batch_persistence import make_lot, sessions


def mapped(factory, count=3, source="bidexpert.ru"):
    with factory() as s:
        for n in range(count):
            lot=make_lot(f"{source}:{n}",source)
            persist_lot(s,lot)
        s.flush()
        ids=list(s.scalars(select(ProcessedLot.id)))
        dataset=MapDataset(version="dates-audit",is_current=True,status="ready",point_count=len(ids))
        s.add(dataset);s.flush()
        s.add(MapTile(dataset_id=dataset.id,z=12,x=0,y=0,feature_count=len(ids),etag="test",
            payload_json={"features":[{"kind":"lot","id":id} for id in ids]}))
        s.commit()
    return ids


class FreshDetails:
    capabilities=frozenset({"fetch_lot"})
    def __init__(self, source="bidexpert.ru", refuse=False):
        self.source=source;self.calls=[];self.refuse=refuse
    async def fetch_lot(self, external):
        self.calls.append(external)
        if self.refuse:raise RuntimeError("HTTP 403 provider refused access")
        lot=make_lot(external,self.source)
        if self.source == "m-ets.ru":
            lot.lot_url = f"https://m-ets.ru/{external.removeprefix('m-ets.ru:')}"
            lot.source_url = lot.lot_url
        lot.application_start_at=datetime(2026,12,1,10)
        lot.application_deadline=datetime(2026,12,15,18)
        lot.auction_at=datetime(2026,12,16,12)
        lot.start_price=99999999  # Date-only refresh must not copy this.
        lot.auction_status="closed"
        return lot


def test_unmapped_active_publications_get_dates_without_a_published_dataset():
    factory = sessions()
    with factory() as session:
        persist_lot(session, make_lot("bidexpert.ru:unmapped", "bidexpert.ru"))
        session.commit()
    assert date_refresh_specs(factory) == ()
    specs = date_refresh_specs(factory, include_unmapped=True)
    assert [spec.source_id for spec in specs] == ["bidexpert.ru"]
    connector = FreshDetails()
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector,
                                    interval=0, include_unmapped=True)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, specs))
    assert connector.calls == ["bidexpert.ru:unmapped"]
    assert result["scope"] == "active_publication_auction_dates"
    with factory() as session:
        row = session.scalar(select(SourceLot))
        assert row.application_start_at == datetime(2026, 12, 1, 10)
        assert row.auction_at == datetime(2026, 12, 16, 12)
        assert session.scalar(select(ProcessedLot.current_geo_lat)) is None
        assert not list(session.scalars(select(MapDataset)))


def test_date_refresh_ignores_terminal_exact_source_even_if_projection_is_active():
    factory = sessions()
    ids = mapped(factory)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        rows[0].source_status = "closed"
        session.commit()
        expected = [row.id for row in rows[1:]]
        assert candidates(session, ids, "bidexpert.ru") == expected
        assert candidates(session, None, "bidexpert.ru") == expected


def test_partial_date_refresh_cannot_invert_the_persisted_application_interval():
    factory = sessions()
    mapped(factory, count=1)
    with factory() as session:
        row = session.scalar(select(SourceLot))
        row.application_deadline = datetime(2026, 12, 10, 18)
        session.commit()
        detail = make_lot(row.external_id, row.source_system)
        detail.application_start_at = datetime(2026, 12, 15, 10)
        detail.application_deadline = None
        detail.auction_at = None
        with pytest.raises(ValueError, match="interval is inverted"):
            apply_dates(session, source_id=row.id, detail=detail, fetched_at=datetime.now(timezone.utc))
        assert row.application_start_at is None
        assert row.application_deadline == datetime(2026, 12, 10, 18)


def test_exact_public_offer_observation_keeps_its_timing_semantics_without_a_fake_auction_time():
    from bankrotai.services.map_auction_dates import has_public_offer_period
    factory = sessions()
    mapped(factory, count=1)
    with factory() as session:
        row = session.scalar(select(SourceLot))
        row.auction_type = None
        row.auction_at = datetime(2026, 12, 1, 10)  # Legacy first price interval, not an auction clock.
        detail = make_lot(row.external_id, row.source_system)
        detail.auction_type = "Публичное предложение"
        detail.application_start_at = datetime(2026, 12, 1, 10)
        detail.application_deadline = datetime(2026, 12, 15, 18)
        detail.auction_at = None
        apply_dates(session, source_id=row.id, detail=detail, fetched_at=datetime.now(timezone.utc))
        assert has_public_offer_period(row)
        assert row.auction_at == datetime(2026, 12, 1, 10)  # Preserve historical storage.
        assert source_auction_date(row, "auction_at") is None
        assert row.auction_type is None


def test_bulk_waves_resume_without_repeating_processed_publications():
    factory=sessions();ids=mapped(factory)
    connector=FreshDetails()
    with factory() as s:
        assert published_map_lot_ids(s)==ids
    for remaining in [True,True,False]:
        service=MapAuctionDateRefresh(factory,connector_factory=lambda _:connector,limit_per_source=1,interval=0)
        specs=date_refresh_specs(factory)
        run=service.create_run(triggered_by="test",trigger_type="auction_dates",total_sources=len(specs))
        result=asyncio.run(service.run(run,specs))
        assert bool(result["more_sources"]) is remaining
        assert result["sources"][0]["complete_source_run"] is False
        assert result["scope"]=="published_map_auction_dates"
    assert len(connector.calls)==len(set(connector.calls))==3
    with factory() as s:
        for row in s.scalars(select(SourceLot)):
            assert row.application_deadline==datetime(2026,12,15,18)
            assert source_auction_date(row,"auction_at")==datetime(2026,12,16,12)
            assert float(row.start_price)==500000 and row.source_status=="active"
        assert not list(s.scalars(select(SourceHealthState)))  # Never certify catalogue health.


def test_provider_denial_stops_source_after_one_request_and_survives_next_wave():
    factory=sessions();mapped(factory)
    connector=FreshDetails(refuse=True)
    service=MapAuctionDateRefresh(factory,connector_factory=lambda _:connector,interval=0)
    specs=date_refresh_specs(factory)
    run=service.create_run(triggered_by="test",trigger_type="auction_dates",total_sources=1)
    result=asyncio.run(service.run(run,specs))
    assert len(connector.calls)==1
    source = result["sources"][0]
    assert source["outcomes"]["submitted"] == 1
    assert source["outcomes"]["accepted"] == 0
    assert source["outcomes"]["source_access_error"] == 1
    assert result["failed_sources"]==["bidexpert.ru"] and not result["more_sources"]
    service=MapAuctionDateRefresh(factory,connector_factory=lambda _:connector,interval=0)
    run=service.create_run(triggered_by="test",trigger_type="auction_dates",total_sources=1)
    asyncio.run(service.run(run,specs))
    assert len(connector.calls)==1


def test_rate_limit_http_date_survives_into_persisted_hold():
    from email.utils import format_datetime
    factory=sessions();mapped(factory)
    before=datetime.now(timezone.utc)
    class Limited(FreshDetails):
        async def fetch_lot(self, external):
            self.calls.append(external)
            response=requests.Response();response.status_code=429
            response.headers['Date']=format_datetime(before,usegmt=True)
            response.headers['Retry-After']=format_datetime(before+timedelta(days=14),usegmt=True)
            raise requests.HTTPError('HTTP 429',response=response)
    connector=Limited()
    service=MapAuctionDateRefresh(factory,connector_factory=lambda _:connector,interval=0)
    specs=date_refresh_specs(factory)
    run=service.create_run(triggered_by='test',trigger_type='auction_dates',total_sources=1)
    asyncio.run(service.run(run,specs))
    assert len(connector.calls)==1
    with factory() as s:
        state=s.scalar(select(SourceHealthState))
        until=datetime.fromisoformat(state.metadata_json['next_retry_at'])
        assert until>=before+timedelta(days=14)-timedelta(seconds=1)


def test_cdtrf_dates_require_both_exact_ids_and_use_normal_parser(monkeypatch):
    from types import SimpleNamespace
    from bankrotai.services import etp_cdtrf_canary
    from bankrotai.services.map_auction_dates import fetch_dates
    row=SourceLot(source_system='cdtrf.ru',external_id='cdtrf:123',raw_data={'trade_id':'456','trade_lot_id':'123'})
    calls=[]
    def fetched(trade,lot,*,session):
        calls.append((trade,lot))
        return make_lot('cdtrf:'+lot,'cdtrf.ru')
    monkeypatch.setattr(etp_cdtrf_canary,'fetch_verified_cdtrf_lot',fetched)
    connector=SimpleNamespace(session=object())
    assert asyncio.run(fetch_dates(connector,row)).external_id==row.external_id
    assert calls==[('456','123')]
    row.raw_data={'trade_id':'456','trade_lot_id':'999'}
    with pytest.raises(ValueError,match='binding'):asyncio.run(fetch_dates(connector,row))


def test_apply_dates_keeps_prices_geo_source_freshness_and_missing_old_dates():
    factory=sessions();mapped(factory,1)
    now=datetime.now(timezone.utc)
    with factory() as s:
        row=s.scalar(select(SourceLot));p=s.get(ProcessedLot,row.processed_lot_id)
        p.current_geo_lat,p.current_geo_lon=55.5,37.5
        row.auction_at=datetime(2026,12,16,12)
        row.auction_type = "Аукцион"
        row.raw_data={**row.raw_data,"ingestion_observed_at":"2026-12-01T00:00:00+00:00"}
        before=row.last_seen_at;s.commit()
        detail=make_lot(row.external_id,row.source_system)
        detail.application_deadline=datetime(2026,12,15,15)
        detail.auction_type = "Публичное предложение"
        detail.raw_data = {"detail_schema_fingerprint": "a" * 64}
        detail.start_price=1;detail.address="Different address"
        changes=apply_dates(s,source_id=row.id,detail=detail,fetched_at=now)
        s.commit();s.expire_all();row=s.get(SourceLot,row.id);p=s.get(ProcessedLot,p.id)
        assert set(changes)=={"application_deadline"}
        assert row.auction_at==datetime(2026,12,16,12)
        assert row.last_seen_at==before
        assert row.auction_type == "Аукцион"
        assert row.raw_data[RECEIPT]["schema_fingerprint"] == "a" * 64
        assert row.raw_data["ingestion_observed_at"]=="2026-12-01T00:00:00+00:00"
        assert float(row.start_price)==500000
        assert (p.current_geo_lat,p.current_geo_lon)==(55.5,37.5)


def test_history_is_not_a_source_for_missing_current_dates_and_empty_observation_is_cached():
    factory=sessions();ids=mapped(factory,1)
    now=datetime.now(timezone.utc)
    with factory() as s:
        row=s.scalar(select(SourceLot));row.raw_data={"verified_source_fields":{
            "auction_at":{"value":"2026-12-16T12:00:00","sha256":"a"*64}}}
        detail=make_lot(row.external_id,row.source_system)
        assert apply_dates(s,source_id=row.id,detail=detail,fetched_at=now)=={}
        s.commit();assert row.auction_at is None
        assert candidates(s,ids,row.source_system,now=now)==[]
        assert candidates(s,ids,row.source_system,now=now+timedelta(hours=13))==[row.id]
        assert row.raw_data[RECEIPT]["observed_fields"]==[]


def test_exact_date_observation_unhides_lotonline_without_disabling_identity_guards():
    factory=sessions();mapped(factory,1,source="lot-online.ru")
    with factory() as s:
        row=s.scalar(select(SourceLot));row.auction_at=datetime(2026,12,16,12)
        assert source_auction_date(row,"auction_at") is None
        detail=make_lot(row.external_id,row.source_system);detail.auction_at=row.auction_at
        apply_dates(s,source_id=row.id,detail=detail,fetched_at=datetime.now(timezone.utc))
        assert source_auction_date(row,"auction_at")==row.auction_at
        other=make_lot("different",row.source_system)
        with pytest.raises(ValueError,match="identity"):
            apply_dates(s,source_id=row.id,detail=other,fetched_at=datetime.now(timezone.utc))



def test_mets_prefixed_publication_fetches_exact_native_id():
    from bankrotai.services.map_auction_dates import fetch_dates

    connector = FreshDetails(source="m-ets.ru")
    row = SourceLot(
        source_system="m-ets.ru",
        external_id="m-ets.ru:215033-93",
        lot_url="https://m-ets.ru/215033-93",
        source_url="https://m-ets.ru/215033-93",
    )
    detail = asyncio.run(fetch_dates(connector, row))
    assert connector.calls == ["215033-93"]
    assert detail.external_id == row.external_id


def test_mets_legacy_binding_rejects_different_lot():
    from bankrotai.services.map_auction_dates import fetch_dates

    connector = FreshDetails(source="m-ets.ru")
    row = SourceLot(source_system="m-ets.ru", external_id="m-ets.ru:215033-093",
        raw_data={"primary_provider_external_id": "215033-94", "stored_id_spelling_verified": True})
    with pytest.raises(ValueError, match="conflicts"):
        asyncio.run(fetch_dates(connector, row))
    assert connector.calls == []


def test_enrichment_returned_lot_is_used():
    from bankrotai.services.map_auction_dates import fetch_dates

    class Enricher:
        capabilities = frozenset({"detail_enrichment"})

        async def enrich_lot(self, lot):
            detail = make_lot(lot.external_id, lot.source_system)
            detail.auction_at = datetime(2026, 12, 16, 12)
            return detail

    row = SourceLot(source_system="bidexpert.ru", external_id="bidexpert.ru:1")
    assert asyncio.run(fetch_dates(Enricher(), row)).auction_at == datetime(2026, 12, 16, 12)


def test_date_refresh_respects_source_pause():
    from bankrotai.db import AppSetting

    factory = sessions()
    mapped(factory)
    with factory() as s:
        s.add(AppSetting(key="source_paused:bidexpert.ru", value="true"))
        s.commit()
    connector = FreshDetails()
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector, interval=0)
    specs = date_refresh_specs(factory)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, specs))
    assert not connector.calls
    source = result["sources"][0]
    assert source["outcomes"]["submitted"] == 0
    assert source["outcomes"]["accepted"] == 0
    assert source["outcomes"]["source_access_error"] == 1
    assert source["outcomes"]["not_attempted"] == 3
    assert result["failed_sources"] == ["bidexpert.ru"]



def test_fedresurs_date_refresh_requires_automatic_access_approval(monkeypatch):
    from bankrotai.services.fedresurs_access import APPROVAL_ENV
    from bankrotai.services.map_auction_dates import source_access_error

    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    factory = sessions()
    with factory() as session:
        assert "automatic bulk access not approved" in source_access_error(session, "fedresurs.ru")



def test_public_offer_with_valid_period_is_not_a_missing_auction_candidate():
    factory = sessions()
    ids = mapped(factory, count=3)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row in rows:
            row.auction_type = "Публичное предложение"
            row.application_start_at = datetime(2026, 12, 1, 12)
            row.application_deadline = datetime(2026, 12, 20, 18)
        rows[1].application_start_at = None
        rows[2].application_start_at = datetime(2026, 12, 21, 12)
        session.commit()
        assert candidates(session, ids, rows[0].source_system) == [rows[1].id, rows[2].id]


def test_receipt_for_another_publication_does_not_hide_missing_dates():
    factory = sessions()
    ids = mapped(factory, count=1)
    now = datetime.now(timezone.utc)
    with factory() as session:
        row = session.scalar(select(SourceLot))
        row.raw_data = {RECEIPT: {
            "version": 1, "source_system": row.source_system,
            "external_id": "another-publication", "checked_at_utc": now.isoformat(),
        }}
        session.commit()
        assert candidates(session, ids, row.source_system, now=now) == [row.id]



def test_date_refresh_prioritizes_never_checked_then_oldest_receipts():
    factory = sessions()
    ids = mapped(factory, count=3)
    now = datetime.now(timezone.utc)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row, age in ((rows[0], 13), (rows[1], 24)):
            row.raw_data = {RECEIPT: {
                "version": 1, "source_system": row.source_system,
                "external_id": row.external_id,
                "checked_at_utc": (now - timedelta(hours=age)).isoformat(),
            }}
        session.commit()
        assert candidates(session, ids, rows[0].source_system, now=now) == [
            rows[2].id, rows[1].id, rows[0].id,
        ]

def test_missing_application_start_is_repairable_after_core_gaps():
    factory = sessions()
    ids = mapped(factory, count=2)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        rows[0].application_deadline = datetime(2026, 12, 15, 18)
        rows[0].auction_at = datetime(2026, 12, 16, 12)
        rows[0].application_start_at = None
        session.commit()
        assert candidates(session, ids, rows[0].source_system) == [rows[1].id, rows[0].id]


def test_never_checked_start_is_not_starved_by_old_unrepairable_core_gap():
    factory = sessions()
    ids = mapped(factory, count=2)
    now = datetime.now(timezone.utc)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        rows[0].application_deadline = datetime(2026, 12, 15, 18)
        rows[0].auction_at = datetime(2026, 12, 16, 12)
        rows[0].application_start_at = None
        rows[1].raw_data = {RECEIPT: {"version": 1, "source_system": rows[1].source_system,
            "external_id": rows[1].external_id, "checked_at_utc": (now-timedelta(hours=13)).isoformat()}}
        session.commit()
        assert candidates(session, ids, rows[0].source_system, now=now) == [rows[0].id, rows[1].id]


def test_legacy_procedure_ids_do_not_block_refresh_of_exact_numbered_lots():
    factory = sessions()
    ids = mapped(factory, count=2, source="aukcioncenter.ru")
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row, identity in zip(rows, ("aukcioncenter.ru:103551652", "aukcioncenter.ru:103551652:4")):
            row.external_id = identity
            session.get(ProcessedLot, row.processed_lot_id).external_id = identity
        session.commit()
        assert candidates(session, ids, "aukcioncenter.ru") == [rows[1].id]
        assert session.get(SourceLot, rows[0].id).external_id == "aukcioncenter.ru:103551652"


def test_pause_activated_during_wave_stops_before_next_request():
    from bankrotai.db import AppSetting

    factory = sessions()
    mapped(factory, count=3)

    class PausingDetails(FreshDetails):
        async def fetch_lot(self, external):
            lot = await super().fetch_lot(external)
            with factory() as session:
                session.add(AppSetting(key="source_paused:bidexpert.ru", value="true"))
                session.commit()
            return lot

    connector = PausingDetails()
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector, interval=0)
    specs = date_refresh_specs(factory)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, specs))
    assert len(connector.calls) == 1
    assert result["status"] == "partial"
    assert result["sources"][0]["items_seen"] == 1
    assert result["sources"][0]["outcomes"]["submitted"] == 1
    assert result["sources"][0]["outcomes"]["accepted"] == 1
    assert result["sources"][0]["outcomes"]["completed"] == 1
    assert result["sources"][0]["outcomes"]["source_access_error"] == 1
    assert result["sources"][0]["outcomes"]["not_attempted"] == 2
    assert not result["more_sources"]


def test_date_refresh_reports_all_nine_machine_readable_outcomes():
    from bankrotai.services.map_auction_dates import DATE_REFRESH_OUTCOMES, _date_refresh_error_outcome
    from bankrotai.services.source_resilience import classify_source_error

    assert DATE_REFRESH_OUTCOMES == (
        "submitted", "accepted", "completed", "no_date_found", "source_access_error",
        "parser_error", "schema_mismatch", "detail_empty", "publication_unavailable", "not_attempted",
    )
    assert _date_refresh_error_outcome(
        RuntimeError("HTTP 403 provider refused access"),
        classify_source_error("HTTP 403 provider refused access"),
    ) == "source_access_error"
    denied_response = requests.Response()
    denied_response.status_code = 403
    denied = requests.HTTPError("provider refused access", response=denied_response)
    assert _date_refresh_error_outcome(denied, classify_source_error(denied)) == "source_access_error"
    empty_failure = classify_source_error("M-ETS detail placeholder/interstitial")
    assert empty_failure.operational is True  # Empty provider HTML is not a network outage.
    assert _date_refresh_error_outcome(
        RuntimeError("M-ETS detail placeholder/interstitial"),
        empty_failure,
    ) == "detail_empty"
    from bankrotai.connectors.lot_online import LotOnlineClientError
    empty_lot_online = LotOnlineClientError("ЛОТ-ОНЛАЙН: detail page is empty or script-only")
    assert _date_refresh_error_outcome(
        empty_lot_online, classify_source_error(empty_lot_online),
    ) == "detail_empty"
    assert _date_refresh_error_outcome(
        ValueError("requested detail identity mismatch"),
        classify_source_error("requested detail identity mismatch"),
    ) == "schema_mismatch"
    assert _date_refresh_error_outcome(
        ValueError("unrecognised date token"),
        classify_source_error("unrecognised date token"),
    ) == "parser_error"


def test_date_refresh_partial_wave_is_not_reported_as_success():
    factory = sessions()
    mapped(factory, count=2)
    connector = FreshDetails()
    service = MapAuctionDateRefresh(
        factory, connector_factory=lambda _: connector, limit_per_source=1, interval=0,
    )
    specs = date_refresh_specs(factory)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, specs))

    assert result["status"] == "partial"
    assert result["more_sources"] == ["bidexpert.ru"]
    source = result["sources"][0]
    assert source["status"] == "partial"
    assert source["outcomes"]["submitted"] == 1
    assert source["outcomes"]["accepted"] == 1
    assert source["outcomes"]["completed"] == 1
    assert source["outcomes"]["not_attempted"] == 1


def test_empty_date_observation_is_explicitly_not_a_parser_success():
    factory = sessions()
    mapped(factory, count=1)

    class NoDates(FreshDetails):
        async def fetch_lot(self, external):
            self.calls.append(external)
            return make_lot(external, self.source)

    connector = NoDates()
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector, interval=0)
    specs = date_refresh_specs(factory)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, specs))

    assert result["sources"][0]["outcomes"]["submitted"] == 1
    assert result["sources"][0]["outcomes"]["accepted"] == 1
    assert result["sources"][0]["outcomes"]["no_date_found"] == 1
    with factory() as session:
        row = session.scalar(select(SourceLot))
        assert row.raw_data[RECEIPT]["status"] == "no_date_found"
        assert row.raw_data[RECEIPT]["observed_fields"] == []


def test_fetch_dates_marks_exactly_one_submission_after_identity_preflight():
    from bankrotai.services.map_auction_dates import fetch_dates

    connector = FreshDetails(source="m-ets.ru")
    row = SourceLot(
        source_system="m-ets.ru",
        external_id="m-ets.ru:215033-93",
        lot_url="https://m-ets.ru/215033-93",
        source_url="https://m-ets.ru/215033-93",
    )
    submitted = []
    detail = asyncio.run(fetch_dates(connector, row, on_submit=lambda: submitted.append(row.external_id)))

    assert submitted == [row.external_id]
    assert connector.calls == ["215033-93"]
    assert detail.external_id == row.external_id

    bad = SourceLot(
        source_system="m-ets.ru",
        external_id="m-ets.ru:215033-093",
        raw_data={"primary_provider_external_id": "215033-94", "stored_id_spelling_verified": True},
    )
    submitted.clear()
    with pytest.raises(ValueError, match="conflicts"):
        asyncio.run(fetch_dates(connector, bad, on_submit=lambda: submitted.append(bad.external_id)))
    assert submitted == []
    assert connector.calls == ["215033-93"]

    wrong_url = SourceLot(
        source_system="m-ets.ru",
        external_id="m-ets.ru:215033-93",
        lot_url="https://m-ets.ru/215033-94",
        source_url="https://m-ets.ru/215033-94",
    )
    with pytest.raises(ValueError, match="stored publication URL"):
        asyncio.run(fetch_dates(connector, wrong_url, on_submit=lambda: submitted.append(wrong_url.external_id)))
    assert submitted == []


@pytest.mark.parametrize(
    ("raw_update", "error"),
    [
        ({"detail_identity_verified": False}, "identity evidence mismatch"),
        ({"requested_url": "https://catalog.lot-online.ru/lot/222"}, "identity evidence mismatch"),
        ({"detail_schema_fingerprint": None}, "schema fingerprint"),
    ],
)
def test_lot_online_date_fetch_requires_exact_url_identity_and_schema(raw_update, error):
    from bankrotai.services.map_auction_dates import fetch_dates

    url = "https://catalog.lot-online.ru/lot/111"
    raw = {
        "detail_identity_verified": True,
        "detail_external_id": "lot-online:111",
        "requested_url": url,
        "url": url,
        "detail_schema_fingerprint": "a" * 64,
    }
    raw.update(raw_update)

    class Enricher:
        capabilities = frozenset({"detail_enrichment"})

        async def enrich_lot(self, lot):
            lot.raw_data = dict(raw)
            lot.auction_at = datetime(2026, 12, 16, 12)
            return lot

    row = SourceLot(
        source_system="lot-online.ru",
        external_id="lot-online:111",
        lot_url=url,
        source_url=url,
    )
    with pytest.raises(ValueError, match=error):
        asyncio.run(fetch_dates(Enricher(), row))


def test_lot_online_date_fetch_accepts_only_fingerprinted_exact_primary_detail():
    from bankrotai.services.map_auction_dates import fetch_dates

    url = "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=111"
    raw = {
        "detail_identity_verified": True,
        "detail_external_id": "lot-online:111",
        "requested_url": url,
        "url": "https://catalog.lot-online.ru/lot/111",
        "detail_schema_fingerprint": "b" * 64,
    }

    class Enricher:
        capabilities = frozenset({"detail_enrichment"})

        async def enrich_lot(self, lot):
            lot.raw_data = dict(raw)
            lot.application_deadline = datetime(2026, 12, 15, 18)
            return lot

    row = SourceLot(
        source_system="lot-online.ru",
        external_id="lot-online:111",
        lot_url=url,
        source_url=url,
    )
    detail = asyncio.run(fetch_dates(Enricher(), row))
    assert detail.raw_data["detail_schema_fingerprint"] == "b" * 64
    assert detail.application_deadline == datetime(2026, 12, 15, 18)


def test_torgi_russia_date_fetch_requires_exact_primary_url_before_submission():
    from bankrotai.services.map_auction_dates import fetch_dates

    url = "https://xn----etbpba5admdlad.xn--p1ai/lot/123456"
    raw = {
        "detail_identity_verified": True,
        "detail_external_id": "torgi-russia:123456",
        "torgi_russia_url": url,
    }

    class Enricher:
        capabilities = frozenset({"detail_enrichment"})

        async def enrich_lot(self, lot):
            lot.raw_data = dict(raw)
            lot.auction_at = datetime(2026, 12, 16, 12)
            return lot

    row = SourceLot(
        source_system="torgi-russia.ru",
        external_id="torgi-russia:123456",
        lot_url=url,
        source_url=url,
    )
    submitted = []
    detail = asyncio.run(fetch_dates(Enricher(), row, on_submit=lambda: submitted.append(row.external_id)))
    assert detail.raw_data["detail_identity_verified"] is True
    assert submitted == [row.external_id]

    invalid = SourceLot(
        source_system="torgi-russia.ru",
        external_id="torgi-russia:123456",
        lot_url="https://xn----etbpba5admdlad.xn--p1ai/lot/123457",
        source_url="https://xn----etbpba5admdlad.xn--p1ai/lot/123457",
    )
    submitted.clear()
    with pytest.raises(ValueError, match="stored publication URL"):
        asyncio.run(fetch_dates(Enricher(), invalid, on_submit=lambda: submitted.append(invalid.external_id)))
    assert submitted == []


def test_lot_online_invalid_stored_url_is_rejected_before_request_submission():
    from bankrotai.services.map_auction_dates import fetch_dates

    class Enricher:
        capabilities = frozenset({"detail_enrichment"})

        async def enrich_lot(self, lot):
            raise AssertionError("invalid stored URL must be rejected before detail fetch")

    row = SourceLot(
        source_system="lot-online.ru",
        external_id="lot-online:111",
        lot_url="https://catalog.lot-online.ru/lot/222",
        source_url="https://catalog.lot-online.ru/lot/222",
    )
    submitted = []
    with pytest.raises(ValueError, match="stored publication URL"):
        asyncio.run(fetch_dates(Enricher(), row, on_submit=lambda: submitted.append(row.external_id)))
    assert submitted == []

def test_empty_detail_does_not_increment_provider_circuit_failures():
    factory = sessions()
    mapped(factory, count=3)

    class EmptyDetails(FreshDetails):
        async def fetch_lot(self, external):
            self.calls.append(external)
            raise RuntimeError("M-ETS detail placeholder/interstitial")

    connector = EmptyDetails()
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector, interval=0)
    specs = date_refresh_specs(factory)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, specs))
    assert result["sources"][0]["outcomes"]["detail_empty"] == 3
    assert result["sources"][0]["outcomes"]["source_access_error"] == 0
    with factory() as session:
        assert not list(session.scalars(select(SourceHealthState)))
        for row in session.scalars(select(SourceLot)):
            assert row.raw_data[RECEIPT]["outcome"] == "detail_empty"

def test_hidden_source_can_be_rechecked_but_not_automatically_republished():
    from bankrotai.services.map_lifecycle import active_map_condition
    from bankrotai.services.map_audited_transition import audited_transition_ids

    factory = sessions()
    ids = mapped(factory)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for row in rows[:2]:
            row.is_active = False
            row.last_seen_at = now - timedelta(days=1)
        rows[0].archive_reason = "source_status_unverified"
        rows[0].source_status = "unknown"
        rows[1].is_archived = True
        rows[1].archived_at = now - timedelta(hours=2)
        rows[1].archive_reason = "missing_after_two_complete_syncs"
        session.commit()
        assert list(session.scalars(select(ProcessedLot.id).where(active_map_condition()))) == [ids[2]]
        assert candidates(session, None, "bidexpert.ru") == [rows[0].id, rows[2].id]
        previous = MapDataset(version="old-r14", published_at=now)
        candidate = MapDataset(version="new-r15", created_at=now + timedelta(minutes=1))
        def certified():
            return audited_transition_ids(session, previous=previous, candidate=candidate,
                                          old_points=dict.fromkeys(ids), new_ids=set())
        assert certified() == set(ids[:2])
        rows[1].archive_reason = "other"
        session.flush()
        assert certified() == {ids[0]}
        previous.version = "old-r15"
        assert not certified()


def test_date_waves_give_unvisited_sources_a_turn_before_recent_scans():
    from bankrotai.db import LotSyncRun, LotSyncSourceRun

    factory = sessions()
    with factory() as session:
        for name in ("bidexpert.ru", "utpl.ru", "lot-online.ru"):
            persist_lot(session, make_lot(f"{name}:1", name))
        session.add(LotSyncRun(id="wave", trigger_type="auction_dates", status="partial"))
        session.flush()
        for name, pages in (("bidexpert.ru", 10), ("utpl.ru", 0)):
            session.add(LotSyncSourceRun(sync_run_id="wave", source_system=name,
                                         started_at=datetime(2026, 12, 12), pages_scanned=pages))
        session.commit()
    specs = date_refresh_specs(factory, sources=["bidexpert.ru", "utpl.ru"], include_unmapped=True)
    assert [spec.source_id for spec in specs] == ["utpl.ru", "bidexpert.ru"]


def test_missing_start_precedes_complete_card_during_closure_refresh():
    factory = sessions()
    ids = mapped(factory, count=2)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row in rows:
            row.application_deadline = datetime(2026, 12, 15, 18)
            row.auction_at = datetime(2026, 12, 16, 12)
        rows[0].application_start_at = datetime(2026, 12, 1)
        session.commit()
        assert candidates(session, ids, rows[0].source_system, include_complete=True) == [rows[1].id, rows[0].id]


def test_full_wave_reserves_capacity_for_closure_checks_and_gaps():
    factory = sessions()
    ids = mapped(factory, count=7)
    now = datetime.now(timezone.utc)
    with factory() as db:
        rows = list(db.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row in rows[:2]:
            row.application_start_at = datetime(2026, 12, 1, 10)
            row.application_deadline = datetime(2026, 12, 15, 18)
            row.auction_at = datetime(2026, 12, 16, 12)
        for row in rows[2:]:
            row.raw_data = {RECEIPT: {"version": 1, "source_system": row.source_system,
                "external_id": row.external_id, "checked_at_utc": (now-timedelta(hours=18)).isoformat()}}
        db.commit()
        order = candidates(db, ids, "bidexpert.ru", now=now, include_complete=True)
        assert order == [rows[i].id for i in [2, 3, 4, 0, 5, 6, 1]]


def test_local_card_identity_errors_do_not_spend_network_failure_budget():
    factory = sessions()
    with factory() as session:
        for index in range(1, 5):
            detail = make_lot(f"m-ets.ru:215033-{index}", "m-ets.ru")
            detail.lot_url = detail.source_url = f"https://m-ets.ru/215033-{index if index==4 else 20}"
            persist_lot(session, detail)
        session.commit()
    connector = FreshDetails(source="m-ets.ru")
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector, interval=0,
                                    include_unmapped=True)
    specs = date_refresh_specs(factory, include_unmapped=True)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, specs))
    source = result["sources"][0]
    assert connector.calls == ["215033-4"]
    assert source["outcomes"]["schema_mismatch"] == 3
    assert source["outcomes"]["submitted"] == source["pages_scanned"] == 1
    assert source["outcomes"]["completed"] == 1


def test_later_access_failure_does_not_restore_a_fake_public_offer_clock():
    from bankrotai.services.map_auction_dates import MAX_AGE
    from bankrotai.services.source_auction_facts import TIMING_FORM_RECEIPT

    factory = sessions()
    mapped(factory, count=1)
    with factory() as session:
        row = session.scalar(select(SourceLot))
        row.auction_at = datetime(2026, 12, 4, 9)
        row.auction_type = None
        detail = make_lot(row.external_id, row.source_system)
        detail.auction_type = "Публичное предложение"
        detail.auction_at = None
        apply_dates(session, source_id=row.id, detail=detail,
                    fetched_at=datetime.now(timezone.utc) - MAX_AGE - timedelta(hours=1))
        raw = dict(row.raw_data)
        # Reproduce an existing production observation created before this change.
        del raw[TIMING_FORM_RECEIPT]
        row.raw_data = raw
        session.commit()
    connector = FreshDetails(refuse=True)
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector, interval=0)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    asyncio.run(service.run(run, date_refresh_specs(factory)))
    with factory() as session:
        row = session.scalar(select(SourceLot))
        assert row.raw_data[RECEIPT]["status"] == "error"
        assert row.raw_data[TIMING_FORM_RECEIPT]["observed_auction_type"] == "Публичное предложение"
        assert row.auction_at == datetime(2026, 12, 4, 9)
        assert source_auction_date(row, "auction_at") is None


def test_date_refresh_rejects_bare_dates_but_keeps_explicit_midnight_and_offset():
    factory = sessions()
    mapped(factory, count=1)
    with factory() as session:
        row = session.scalar(select(SourceLot))
        detail = make_lot(row.external_id, row.source_system)
        detail.application_start_at = "2026-12-01"
        detail.application_deadline = "15.12.2026 00:00:00"
        detail.auction_at = "2026-12-16T19:00:11+05:00"
        changes = apply_dates(session, source_id=row.id, detail=detail, fetched_at=datetime.now(timezone.utc))
        assert set(changes) == {"application_deadline", "auction_at"}
        assert row.application_start_at is None
        assert row.application_deadline == datetime(2026, 12, 15, 0)
        assert row.auction_at == datetime(2026, 12, 16, 17, 0, 11)


def test_slow_failed_attempt_cannot_overwrite_a_newer_successful_observation():
    factory = sessions()
    mapped(factory, count=1)

    class DelayedFailure(FreshDetails):
        async def fetch_lot(self, external):
            with factory() as writer:
                live = writer.scalar(select(SourceLot))
                winner = make_lot(external, self.source)
                winner.application_deadline = datetime(2026, 12, 15, 17)
                apply_dates(writer, source_id=live.id, detail=winner,
                            fetched_at=datetime.now(timezone.utc) + timedelta(seconds=1))
                writer.commit()
            raise ValueError("unrecognised date token")

    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: DelayedFailure(), interval=0)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, date_refresh_specs(factory)))
    assert result["sources"][0]["outcomes"]["parser_error"] == 1
    with factory() as session:
        row = session.scalar(select(SourceLot))
        assert row.raw_data[RECEIPT]["status"] == "completed"
        assert row.application_deadline == datetime(2026, 12, 15, 17)


def test_date_worker_uses_specific_timeline_adapter_with_exact_identity():
    from bankrotai.services.map_auction_dates import fetch_dates

    class Timeline(FreshDetails):
        async def fetch_auction_dates(self, external):
            return make_lot(external, self.source)

        async def fetch_lot(self, external):
            raise AssertionError("ordinary detail lacks the verified timeline")

    row = SourceLot(source_system="aukcioncenter.ru", external_id="aukcioncenter.ru:103570806:1")
    assert asyncio.run(fetch_dates(Timeline("aukcioncenter.ru"), row)).external_id == row.external_id
    with pytest.raises(ValueError, match="exact publication"):
        asyncio.run(fetch_dates(Timeline("nistp.ru"), row))


def test_date_worker_retains_exact_bidexpert_gis_binding_but_not_conflicts():
    from bankrotai.services.bidexpert_gis_evidence import KEY, bidexpert_target

    factory = sessions()
    with factory() as session:
        persist_lot(session, make_lot("bidexpert:11", "bidexpert.ru"))
        row = session.scalar(select(SourceLot))
        now = datetime.now(timezone.utc)
        detail = make_lot(row.external_id, row.source_system)
        detail.raw_data = {KEY: {
            "bidexpert_id": row.external_id, "gis_id": "torgi_gov:21000000000000000000_1",
        }}
        row.notice_number = "22000000000000000000"
        apply_dates(session, source_id=row.id, detail=detail, fetched_at=now)
        assert bidexpert_target(row) is None
        assert row.notice_number == "22000000000000000000"
        row.notice_number = None
        apply_dates(session, source_id=row.id, detail=detail, fetched_at=now + timedelta(seconds=1))
        assert bidexpert_target(row) == "torgi_gov:21000000000000000000_1"
        detail.raw_data["date_conflicts"] = ["auction_at"]
        apply_dates(session, source_id=row.id, detail=detail, fetched_at=now + timedelta(seconds=2))
        assert bidexpert_target(row) is None


def test_exact_bidexpert_minimum_price_form_suppresses_legacy_auction_clock():
    factory = sessions()
    mapped(factory, count=1)
    with factory() as session:
        row = session.scalar(select(SourceLot))
        row.auction_at = datetime(2026, 12, 4, 9)
        detail = make_lot(row.external_id, row.source_system)
        detail.auction_type = "Продажа по минимально допустимой цене"
        detail.auction_at = None
        apply_dates(session, source_id=row.id, detail=detail, fetched_at=datetime.now(timezone.utc))
        assert source_auction_date(row, "auction_at") is None


def test_zero_date_lane_does_not_starve_partial_or_closure_checks():
    factory = sessions()
    mapped(factory, count=9)
    now = datetime.now(timezone.utc)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row in rows[:4]:
            row.application_deadline = datetime(2026, 12, 31, 12)
        for row in rows[7:]:
            row.application_start_at = datetime(2026, 12, 24, 10)
            row.application_deadline = datetime(2026, 12, 30, 12)
            row.auction_at = datetime(2026, 12, 31, 12)
        rows[4].raw_data = {RECEIPT: {
            "version": 1, "checked_at_utc": (now - timedelta(minutes=30)).isoformat(),
            "source_system": rows[4].source_system, "external_id": rows[4].external_id,
        }}
        session.commit()
        got = candidates(session, None, "bidexpert.ru", now=now, include_complete=True, prioritize_zero=True)
        assert got[:4] == [rows[i].id for i in (5, 6, 0, 7)]
        assert set(got) == {row.id for idx, row in enumerate(rows) if idx != 4}
        assert len(got) == len(set(got)) == 8
        # Legacy receipts without outcome throttle immediate repeats only.
        assert rows[4].id in candidates(session, None, "bidexpert.ru", now=now + timedelta(minutes=30),
                                        include_complete=True, prioritize_zero=True)


def test_individual_unavailable_cards_do_not_stop_the_source_or_archive_rows():
    from bankrotai.connectors.exact_publication_unavailable import ExactPublicationUnavailable

    factory = sessions()
    mapped(factory, count=4)

    class ExactMissing(FreshDetails):
        async def fetch_lot(self, external):
            if external.endswith((":0", ":1", ":2")):
                self.calls.append(external)
                raise ExactPublicationUnavailable(self.source, "http_404")
            return await super().fetch_lot(external)

    connector = ExactMissing()
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector, interval=0,
                                    refresh_closures=True)
    specs = date_refresh_specs(factory)
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, specs))
    assert len(connector.calls) == 4
    stats = result["sources"][0]["outcomes"]
    assert stats["publication_unavailable"] == 3 and stats["completed"] == 1
    assert result["sources"][0]["items_failed"] == 0
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        assert all(not row.is_archived and row.auction_at is None for row in rows[:3])
        assert all(row.raw_data[RECEIPT]["outcome"] == "publication_unavailable" for row in rows[:3])
        assert rows[3].auction_at is not None


def test_synthetic_large_zero_cohort_advances_across_bounded_waves(monkeypatch):
    from types import SimpleNamespace
    from bankrotai.services import map_auction_dates as dates

    now = datetime.now(timezone.utc)
    clock = datetime(2026, 12, 31, 12)
    # Older database IDs are partial rows. Previously they could exhaust
    # every initial bounded wave before later completely empty publications.
    rows = {}
    empty_ids = set(range(1601, 2801))
    for ident in range(1, 3801):
        rows[ident] = {
            "id": ident, "external_id": f"bidexpert:{ident}", "source_system": "bidexpert.ru",
            "application_start_at": clock if ident > 2800 else None,
            "application_deadline": None if ident in empty_ids else clock,
            "auction_at": clock if ident > 2800 else None,
            "auction_type": "Аукцион",
            "raw_data": {},
        }

    def rows_for_test(*_args):
        return [SimpleNamespace(_mapping=row, **row) for row in rows.values()]

    monkeypatch.setattr(dates, "_candidate_rows", rows_for_test)
    before = dates.candidates(None, None, "bidexpert.ru", now=now, include_complete=True)[:500]
    assert not (set(before) & empty_ids)
    attempted = set()
    for _ in range(5):
        wave = dates.candidates(None, None, "bidexpert.ru", now=now, include_complete=True,
                                prioritize_zero=True)[:500]
        assert len(wave) == 500 and not attempted.intersection(wave)
        assert any(ident <= 1600 for ident in wave) and any(ident > 2800 for ident in wave)
        attempted.update(wave)
        for ident in wave:
            row = rows[ident]
            row["raw_data"] = {RECEIPT: {
                "version": dates.VERSION, "checked_at_utc": now.isoformat(),
                "source_system": row["source_system"], "external_id": row["external_id"],
            }}
    assert attempted >= empty_ids


def test_date_gaps_keep_their_lane_when_an_address_review_is_due(monkeypatch):
    factory = sessions()
    mapped(factory, count=8)
    monkeypatch.setattr("bankrotai.services.map_auction_dates._review_priority", lambda *_: 2)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row in rows[:4]:
            row.application_start_at = row.application_deadline = row.auction_at = datetime(2027, 1, 1)
        for row in rows[4:]:
            row.application_start_at = row.application_deadline = row.auction_at = None
        session.commit()
        got = candidates(session, None, "bidexpert.ru", include_complete=True,
                         prioritize_zero=True, prioritize_review=True)
        assert got[:4] == [rows[i].id for i in (0, 4, 5, 6)]


def test_bidexpert_missing_price_and_dates_gets_one_early_review(monkeypatch):
    factory = sessions()
    mapped(factory, count=9)
    monkeypatch.setattr("bankrotai.services.map_auction_dates._review_priority", lambda *_: 2)
    now = datetime.now(timezone.utc)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row in rows:
            row.start_price = 100
            row.application_start_at = row.application_deadline = row.auction_at = datetime(2027, 1, 1)
        rows[0].start_price = None  # Price only
        for row in rows[1:]:
            row.application_start_at = row.application_deadline = row.auction_at = None
        rows[-1].start_price = rows[-2].start_price = None
        # A legacy date-only wave saw a price but never applied card facts.
        rows[-1].raw_data = {RECEIPT: {
            "version": 1, "checked_at_utc": (now - timedelta(hours=13)).isoformat(),
            "source_system": rows[-1].source_system, "external_id": rows[-1].external_id,
            "bidexpert_facts_checked": True, "initial_price_observed": True,
        }}
        rows[-2].raw_data = {RECEIPT: {
            "version": 1, "checked_at_utc": now.isoformat(),
            "source_system": rows[-2].source_system, "external_id": rows[-2].external_id,
        }}
        session.commit()
        got = candidates(session, None, "bidexpert.ru", now=now, include_complete=True,
                         prioritize_zero=True, prioritize_review=True)
        assert got[:5] == [rows[i].id for i in (-1, 1, 2, 3, 0)]
        assert len(got) == len(set(got)) == 8
        assert rows[-2].id not in got


def test_retry_unchecked_bidexpert_prices_without_repeating_known_zero_notices():
    from bankrotai.services.date_dispatch import _pending_card_fields

    assert _pending_card_fields("bidexpert.ru", {"price_unchecked": 1})
    assert not _pending_card_fields("bidexpert.ru", {"price_missing": 10, "notice_zero": 10})
    assert not _pending_card_fields("torgi.gov.ru", {"price_unchecked": 1})
    assert _pending_card_fields("m-ets.ru", {"auction_missing": 1})

def test_lost_exact_price_retries_with_complete_dates_after_cooldown():
    factory = sessions()
    mapped(factory, count=3)
    now = datetime.now(timezone.utc)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        for index, row in enumerate(rows):
            row.start_price = row.current_price = None
            row.application_start_at = row.application_deadline = row.auction_at = datetime(2027, 1, 1)
            row.raw_data = {RECEIPT: {
                "version": 1, "checked_at_utc": (now - timedelta(minutes=30 if index == 1 else 90)).isoformat(),
                "source_system": row.source_system, "external_id": row.external_id,
                "source_lot_id": row.id, "sha256": "a"*64, "outcome": "completed",
                "gap_checked": True, "bidexpert_facts_checked": True,
                "initial_price_state": "zero" if index == 2 else "positive",
                "initial_price_observed": True,
            }}
        session.commit()
        assert candidates(session, None, "bidexpert.ru", now=now, include_complete=True,
                          prioritize_review=True) == [rows[0].id]
