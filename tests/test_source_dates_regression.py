from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bankrotai.connectors.lot_online_dates import checked_primary_url, parse_primary_dates
from bankrotai.db import LotSyncRun, LotSyncSourceRun, SourceLot, utc_now
from bankrotai.logic import persist_lot
from bankrotai.services import date_dispatch
from bankrotai.services.linked_refresh import save
from bankrotai.services.linked_timing import evidence, target
from bankrotai.services.map_auction_dates import RECEIPT, apply_dates
from bankrotai.services.source_auction_facts import auction_timing_kind, source_auction_date
from bankrotai.services.torgi_gov_normalization import torgi_gov_schedule
from test_gis_batch_persistence import make_lot, sessions


@pytest.mark.parametrize("host", ["land", "rad", "lease"])
def test_rad_portal_uses_exact_lot_and_only_moscow_clocks(host):
    url = f"https://{host}.lot-online.ru/lot/details.html?lotId=42"
    html = b"""<input id="l_id" value="42"><table>
    <tr><td id="app_receipt_elapsed"></td><td>18/11/2026 08:00 (MCK)</td></tr>
    <tr><td id="till_end_app_receipt"></td><td>01/12/2026 20:00 (MCK)</td></tr>
    <tr><td id="till_tender_start"></td><td>03/12/2026 09:00 (MCK)</td></tr></table>"""
    data = parse_primary_dates(html, url)
    assert data["application_start_at"] == datetime(2026, 11, 18, 8)
    assert data["application_deadline"] == datetime(2026, 12, 1, 20)
    assert data["auction_at"] == datetime(2026, 12, 3, 9)
    assert checked_primary_url(url.replace(".ru/", ".ru.invalid/")) is None
    with pytest.raises(ValueError):
        parse_primary_dates(html, url + "1")


def test_gis_contest_notice_attribute_cannot_override_conflicting_clock():
    identity = "21000002670000000120_1"
    ext = "torgi_gov:" + identity
    raw = {"id": identity, "biddForm": {"code": "EK"}, "biddEndTime": "2026-12-24T09:00:00Z",
           "noticeAttributes": [{"code": "DA_auctionStartDate_EK(178)",
                                 "fullName": "Дата и время проведения конкурса", "value": "2026-12-28T02:00:00Z"}]}
    row = SimpleNamespace(source_system="torgi.gov.ru", external_id=ext, raw_data={"raw": raw},
                          application_deadline=datetime(2026, 12, 24, 12), auction_type=None)
    assert source_auction_date(row, "auction_at") == datetime(2026, 12, 28, 5)
    assert torgi_gov_schedule(raw, external_id=ext+"2")[0]["auction_at"] is None
    raw["auctionStartDate"] = "2026-12-28T03:00:00Z"
    assert source_auction_date(row, "auction_at") is None


def test_roseltorg_exact_link_expires_on_deadline_change():
    now = datetime.now(timezone.utc)
    num = "21000002670000000120"
    end = datetime(2026, 12, 24, 12)
    url = f"https://www.roseltorg.ru/procedure/{num}/1"
    ext = f"roseltorg.ru:{num}-1"
    row = SimpleNamespace(source_system="roseltorg.ru", external_id=ext, is_archived=False,
                          application_start_at=None, application_deadline=end, auction_at=None, auction_type=None,
                          raw_data={"individual_lot_identity_verified": True, RECEIPT: {
                              "external_id": ext, "source_system": "roseltorg.ru", "status": "completed",
                              "observed_fields": ["application_deadline"], "sha256": "a"*64,
                              "source_url": url, "detail_url": url}})
    _, ident, link = target(row)
    start = end - timedelta(days=14)
    official = SimpleNamespace(external_id=ident, source_system="torgi.gov.ru", is_active=True, is_archived=False,
                               application_start_at=start, application_deadline=end, auction_at=None, auction_type=None,
                               lot_url=link, raw_data={"ingestion_observed_at": now.isoformat(),
                               "gis_exact_timing_v1": {"source_system": "torgi.gov.ru", "external_id": ident,
                               "kind": "auction", "conflicts": [], "fields": {
                                   "application_start_at": start.isoformat(), "application_deadline": end.isoformat()}}})
    assert save(row, target(row), official, now)
    assert source_auction_date(row, "application_start_at") == start
    assert row.application_start_at is None
    row.application_deadline += timedelta(minutes=5)
    assert not evidence(row)
    row.raw_data[RECEIPT]["detail_url"] += "2"
    assert target(row) is None


def test_sealed_result_does_not_invent_an_auction():
    lot = make_lot("cdtrf:123", "cdtrf.ru")
    lot.auction_at = None
    lot.auction_type = "Открытый аукцион"
    lot.application_start_at = datetime(2026, 12, 12)
    lot.application_deadline = datetime(2027, 1, 27, 23, 50)
    lot.raw_data = {"sealed_result_at": "28.01.2027 18:00"}
    with sessions()() as session:
        persist_lot(session, lot)
        session.flush()
        row = session.scalar(select(SourceLot))
        apply_dates(session, source_id=row.id, detail=lot, fetched_at=datetime.now(timezone.utc))
        assert auction_timing_kind(row) == "sealed_bids"
        assert evidence(row)["result_at"] == "2027-01-28T18:00:00"
        assert source_auction_date(row, "auction_at") is None


def test_continuations_return_to_overdue_sources_without_bypassing_pause(monkeypatch):
    now = utc_now()
    monkeypatch.setattr(date_dispatch, "source_access_error", lambda _, name: name == "m-ets.ru" or None)
    with sessions()() as session:
        run = LotSyncRun(id="recent", trigger_type="auction_dates", triggered_by=date_dispatch.AUTO,
                         created_at=now-timedelta(hours=1), finished_at=now-timedelta(minutes=21),
                         status="partial", result_json={"more_sources": ["bidexpert.ru"]})
        session.add(run)
        session.flush()
        for source in ("lot-online.ru", "m-ets.ru", "tbankrot.ru", "fedresurs.ru"):
            session.add(LotSyncSourceRun(sync_run_id=run.id, source_system=source, status="success",
                                         started_at=now-timedelta(hours=13), finished_at=now-timedelta(hours=12)))
        session.flush()
        assert date_dispatch.scheduled_plan(session, now=now) == (True, ["bidexpert.ru", "lot-online.ru"])
