from datetime import datetime
from types import SimpleNamespace
import pytest
from bankrotai.bidexpert import BidExpertClient
from bankrotai.connectors.lot_online import LotOnlineClient, LotOnlineClientError
from bankrotai.db import SourceLot
from bankrotai.scraper_contracts import BidExpertSearchFilters
from bankrotai.scrapers import TorgiGovClient
from bankrotai.services.map_auction_dates import needs_date_refresh
from bankrotai.services.source_auction_facts import source_auction_date
from bankrotai.torgi_russia import TorgiRussiaClient


@pytest.mark.parametrize(("body", "hour"), [
    ('<div class="application-submit-end">Подача заявок до: 15-01-2027, 07:00</div>', 7),
    ('<div class="title">Лот. Подача заявок до: 15-01-2027, 07:00</div>', None),
    ('<div class="title">Лот. Подача заявок до: 15-01-2027, 10:00 (МСК)</div>', 10),
    ('<div class="title">Лот. Подача заявок до: 15-01-2027, 10:00 (МСК+3)</div>', None),
    ('<div class="title">Лот. Подача заявок до: 15-01-2027, 10:00 (МСК)</div>'
     '<div class="application-submit-end"><span>15-01-2027, 07:00</span></div>', None),
])
def test_bidexpert_listing_deadline_uses_presence_and_scope_of_clock(body, hour):
    card = f'<div class="bid-item"><a href="/bids/lot/?n=12345">{body}</a></div>'
    lot, = BidExpertClient().parse_listing_html(card, filters=BidExpertSearchFilters(category="land"))
    assert lot.application_deadline == (datetime(2027, 1, 15, hour) if hour is not None else None)


def test_bidexpert_stage_ending_clock_is_not_start_result_or_foreign_schedule():
    html = '''
    <html><head><title>Земельный участок, лот №12345</title></head><body>
    <div class="section-title">Земельный участок</div>
    <div class="bid-info"><div class="bids-stages"><div class="stages-list">
      <div class="stage-item current"><div class="title">Прием заявок:</div><div class="dates">
        <div class="date-item"><div class="prefix">с</div><div class="date"></div></div>
        <div class="date-item"><div class="prefix">по</div><div class="date">15-01-2027, 10:00</div></div>
      </div></div>
      <div class="stage-item"><div class="title">Подведение итогов:</div><div class="date">21-01-2027, 15:00</div></div>
    </div></div></div>
    <div class="bid-card"><div class="bid-card-content-item"><div class="title">Форма торгов:</div>
    <div class="content">Аукцион</div></div></div>
    <section class="recommendations"><div class="stages-list"><div class="stage-item">
    <div class="title">Дата проведения торгов</div><div class="date">20-01-2027, 07:00</div></div></div></section>
    </body></html>'''
    lot = BidExpertClient().parse_detail_html(html, lot_id="12345", endpoint="https://bidexpert.ru/bids/lot/?n=12345")
    assert lot.application_start_at is lot.auction_at is None
    assert lot.application_deadline == datetime(2027, 1, 15, 10)


@pytest.mark.parametrize("bound", [False, True])
def test_gis_schedule_needs_exact_notice_and_clock_not_result_or_foreign_card(bound):
    notice = "22000149210000001234"
    lot = TorgiGovClient()._normalize_api_lot({
        "id": f"{notice}_1", "lotName": "Земельный участок",
        "biddStartTime": "2026-12-15", "biddEndTime": "2027-01-15T07:00:00Z",
        "notice": {"noticeNumber": notice if bound else "22000149210000001111",
                   "auctionStartDate": "2027-01-21T06:00:00Z"},
        "other": {"auctionStartDate": "2027-01-29T08:00:00Z"},
        "summationDate": "2027-01-25T08:00:00Z",
        "biddForm": {"name": "Электронный аукцион"},
    })
    assert lot.application_start_at is None
    assert lot.application_deadline == datetime(2027, 1, 15, 10)
    assert lot.auction_at == (datetime(2027, 1, 21, 9) if bound else None)
    assert lot.raw_data["auction_start_date"] == (lot.auction_at.isoformat() if bound else None)


def test_gis_conflicting_clocks_do_not_reenter_through_raw_persistence_alias():
    lot = TorgiGovClient()._normalize_api_lot({
        "id": "22000149210000001234_1", "lotName": "Земельный участок",
        "biddEndTime": "2027-01-15T07:00:00Z", "applicationEndDate": "2027-01-15T08:00:00Z",
        "auctionStartDate": "2027-01-21",
    })
    assert lot.application_deadline is lot.auction_at is None
    assert lot.raw_data["bidd_end_time"] is lot.raw_data["auction_start_date"] is None
    assert lot.raw_data["date_conflicts"] == ["application_deadline"]


def test_bidexpert_notice_form_needs_only_its_application_window():
    source = SourceLot(
        source_system="bidexpert.ru", external_id="bidexpert:12345",
        auction_type="Сообщение о предоставлении (реализации)",
        application_start_at=datetime(2026, 12, 15, 6), application_deadline=datetime(2027, 1, 13, 14),
        auction_at=datetime(2027, 1, 14, 18),
    )
    assert source_auction_date(source, "auction_at") is None
    assert not needs_date_refresh(source)


def test_russia_catalogue_clock_is_visible_only_for_its_exact_publication_with_no_conflict():
    lot, = TorgiRussiaClient().parse_search_payload({"data": [{
        "id": 4567, "title": "Земельный участок", "stages": {"end_bid_time": "2027-01-13 17:30:00"},
    }]})
    source = SourceLot(source_system=lot.source_system, external_id=lot.external_id,
                       application_deadline=lot.application_deadline, raw_data=lot.raw_data)
    assert source_auction_date(source, "application_deadline") == datetime(2027, 1, 13, 17, 30)
    source.external_id = "torgi-russia:47"
    assert source_auction_date(source, "application_deadline") is None
    source.external_id = lot.external_id
    source.raw_data = dict(source.raw_data, detail_external_id=lot.external_id, detail_identity_verified=True,
                           detail_enrichment_version=8, application_deadline="2027-01-12T15:00")
    assert source_auction_date(source, "application_deadline") is None


def test_rad_rejects_mixed_revisions_before_certifying_exact_product_dates(monkeypatch):
    client = LotOnlineClient()
    endpoint = "https://catalog.lot-online.ru/lot/1234"
    monkeypatch.setattr(client, "_get_with_retry", lambda url: SimpleNamespace(content=b"", url=endpoint))
    monkeypatch.setattr(client, "parse_detail_fields", lambda *_a, **_kw: {
        "auction_type": "Аукцион",
        "application_start_at": datetime(2025, 10, 30, 17),
        "application_deadline": datetime(2026, 12, 23, 17),
        "auction_at": datetime(2025, 10, 30, 17),
    })
    with pytest.raises(LotOnlineClientError, match="precedes"):
        client.fetch_detail_fields(endpoint, expected_external_id="lot-online:1234")
