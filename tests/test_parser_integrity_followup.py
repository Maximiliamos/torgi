import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from bankrotai.bidexpert import BidExpertClient
from bankrotai.connectors.registry.torgi_gov import TorgiGovConnector
from bankrotai.scraper_contracts import BidExpertSearchFilters, TorgiGovSearchFilters
from bankrotai.scrapers import ManualHtmlParser, TBankrotClient


def test_missing_gis_total_pages_uses_positive_next_page_signal():
    connector = TorgiGovConnector()
    calls = []

    def fake_search(filters):
        calls.append((filters.category_code, filters.page))
        return [], {
            "total_pages": 3 if filters.category_code == "903" and filters.page > 1 else None,
            "has_more": filters.category_code == "903" and filters.page < 3,
            "page_number": filters.page - 1,
        }

    for client in connector._batch_clients:
        client.search_lots = fake_search

    async def fetch_all():
        filters = TorgiGovSearchFilters(category_code="903,2", page=1)
        cursor = None
        for _ in range(3):
            page = await connector.search(filters, cursor)
            cursor = page.next_cursor
            if not cursor:
                return
        pytest.fail("GIS did not finish after provider's terminal page")

    asyncio.run(fetch_all())
    assert sorted(calls) == [("2", 1), ("903", 1), ("903", 2), ("903", 3)]


def test_bidexpert_does_not_take_deposit_as_price_or_crash_on_bad_calendar():
    client = BidExpertClient()
    assert client._parse_moscow_datetime("31-02-2027, 12:00") is None
    assert client._parse_moscow_datetime("15.01.2027 12:00") == datetime(2027, 1, 15, 12)
    html = """
    <div class="bid-item"><a href="/bids/lot/?n=123" class="title">Квартира</a>
    <span class="deposit">Задаток 10 000 руб.</span>
    <div class="application-submit-end"><span>31-02-2027, 12:00</span></div></div>
    """
    lot, = client.parse_listing_html(html, filters=BidExpertSearchFilters())
    assert lot.start_price is None and lot.application_deadline is None


@pytest.mark.parametrize("encoding,declared", [("utf-8", ""), ("utf-8-sig", ""), ("cp1251", "windows-1251")])
def test_manual_html_import_preserves_russian_letters(tmp_path, monkeypatch, encoding, declared):
    parser = ManualHtmlParser()
    monkeypatch.setattr(parser, "parse_html", lambda text: text)
    file = tmp_path / "lot.html"
    html = (f'<meta charset="{declared}">' if declared else "") + "<p>Квартира</p>"
    file.write_bytes(html.encode(encoding))
    assert parser.parse_file(str(file)) == html


def test_tbankrot_never_follows_replacement_card(monkeypatch):
    client = TBankrotClient()
    calls = []

    def fake(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(
            status_code=200, url="https://tbankrot.ru/item?id=22",
            text='<div id="lot_info" data-id="22">Чужой лот</div>', raise_for_status=lambda: None,
        )

    monkeypatch.setattr(client.session, "get", fake)
    with pytest.raises(ValueError, match="identity mismatch"):
        client.fetch_detail_fields("https://tbankrot.ru/item?id=11")
    assert calls[0][1]["allow_redirects"] is False


def test_tbankrot_ignores_lifecycle_words_in_description_and_rejects_date_only():
    fields = TBankrotClient.parse_detail_html("""
      <div id="lot_info" data-id="11">
        <span class="lot_status">Идут торги</span>
        <div class="lot_text">Торги завершены. Дата проведения: 01.01.2020 10:00</div>
        <div>Дата окончания заявок: 26.01.2027</div>
      </div>
    """, "https://tbankrot.ru/item?id=11")
    assert fields["detail_external_id"] == "tbankrot:11"
    assert fields["auction_status"] == "active"
    assert fields["application_deadline"] is None and fields["auction_at"] is None
