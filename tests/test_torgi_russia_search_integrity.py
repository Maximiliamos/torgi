"""Fail closed when a Torgi Russia public search page no longer proves complete data."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from bankrotai.scraper_contracts import TorgiRussiaSearchFilters
from bankrotai.connectors.registry.torgi_russia import TorgiRussiaConnector
from bankrotai.torgi_russia import TorgiRussiaClient


def html_with_meta(records, *, total):
    flight = "25:" + json.dumps(
        ["$", "$L86", None, {"initialLots": records, "initialMeta": {
            "current_page": 1, "last_page": 1, "total": total, "per_page": 24
        }}],
        ensure_ascii=False, separators=(",", ":"),
    )
    script = json.dumps([1, flight], ensure_ascii=False)
    return f"<html><main></main><script>self.__next_f.push({script})</script></html>"


def html_with_detail_lot(record):
    # Mirrors the current Next.js detail shape: the lot is nested under a
    # component "lot" property and key order does not start with id/title.
    ordered = {
        "pictures": record.get("pictures", []),
        "status": record.get("status", {"id": 1, "title": "Идёт приём заявок"}),
        "begin_offer_time": record.get("begin_offer_time"),
        **record,
    }
    flight = "25:" + json.dumps(
        ["$", "$L7f", None, {"lot": ordered}],
        ensure_ascii=False, separators=(",", ":"),
    )
    script = json.dumps([1, flight], ensure_ascii=False)
    return f"<html><main></main><script>self.__next_f.push({script})</script></html>"


class FakeResponse:
    status_code = 200
    url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1"

    def __init__(self, html):
        self.text = html
        self.content = html.encode("utf-8")

    def raise_for_status(self):
        return None


def test_search_preserves_explicit_lot_clocks_before_enrichment():
    rows = [
        {"id": 11, "title": "Дом", "begin_offer_time": "2027-01-21 10:30:00",
         "stages": {"begin_bid_time": "2026-12-10 09:00:00", "end_bid_time": "2027-01-19 18:00:00"}},
        {"id": 12, "title": "Здание", "days_remaining": 5, "begin_offer_time": ""},
        {"id": 13, "title": "Склад", "stages": {
            "begin_bid_time": "2026-12-10 09:00:00", "end_bid_time": "2026-12-09 18:00:00"}},
    ]
    first, empty, inverted = TorgiRussiaClient.parse_search_payload({"data": rows})
    assert first.application_start_at.isoformat() == "2026-12-10T09:00:00"
    assert first.application_deadline.isoformat() == "2027-01-19T18:00:00"
    assert first.auction_at.isoformat() == "2027-01-21T10:30:00"
    assert first.auction_timezone == "Europe/Moscow"
    assert empty.auction_at is empty.application_deadline is empty.application_start_at is None
    assert inverted.application_start_at is inverted.application_deadline is None


def test_detail_conflict_cannot_be_filled_from_search(monkeypatch):
    row = {"id": 11, "title": "Дом", "begin_offer_time": "2027-01-21 10:30:00"}
    lot, = TorgiRussiaClient.parse_search_payload({"data": [row]})
    html = html_with_detail_lot(row).replace(
        "</main>", '<div class="lot-data__text"><span>Дата аукциона:</span> 22.01.2027 10:30</div></main>'
    )
    connector = TorgiRussiaConnector()
    monkeypatch.setattr(connector.client, "fetch_lot_page", lambda _: (html, lot.lot_url))
    assert asyncio.run(connector.enrich_lot(lot)).auction_at is None


class FakeSession:
    def __init__(self, html):
        self.headers = {}
        self.html = html

    def get(self, *args, **kwargs):
        return FakeResponse(self.html)


class RoutedResponse(FakeResponse):
    def __init__(self, html, url):
        super().__init__(html)
        self.url = url


class RoutedSession:
    def __init__(self, routes):
        self.headers = {}
        self.routes = routes
        self.urls = []

    def get(self, url, *args, **kwargs):
        self.urls.append(url)
        return RoutedResponse(self.routes[url], url)


def test_html_interstitial_is_not_accepted_as_empty_source_page():
    client = TorgiRussiaClient(session=FakeSession("<html><h1>Проверка браузера</h1></html>"))
    with pytest.raises(RuntimeError, match="SSR schema is missing or invalid"):
        client.search_lots(TorgiRussiaSearchFilters(region_id=1))


def test_reported_lots_must_not_be_silently_lost():
    client = TorgiRussiaClient(session=FakeSession(html_with_meta([], total=12)))
    with pytest.raises(RuntimeError, match="positive total but parsed zero"):
        client.search_lots(TorgiRussiaSearchFilters(region_id=1))


def test_isolated_bad_lot_is_quarantined_without_stopping_page_walk():
    records = [{"id": 42, "title": "", "region_title": "Республика Адыгея", "start_price": 12}]
    client = TorgiRussiaClient(session=FakeSession(html_with_meta(records, total=1)))
    lots, metadata = client.search_lots(TorgiRussiaSearchFilters(region_id=1))
    assert lots == []
    assert metadata["quarantined_records"] == 1
    assert metadata["complete_source_inventory"] is False
    assert metadata["safe_for_archival"] is False


def test_bad_lot_record_reports_safe_rejection_reason():
    records = [{"id": 42, "title": "", "region_title": "Республика Адыгея"}]
    client = TorgiRussiaClient(session=FakeSession(html_with_meta(records, total=1)))

    _lots, metadata = client.search_lots(TorgiRussiaSearchFilters(region_id=1))
    assert metadata["quarantine_reasons"] == {"empty_title": 1}
    assert "unknown_parser_drop" not in metadata["quarantine_reasons"]


def test_detail_lot_payload_is_extracted_independent_of_json_key_order():
    record = {
        "id": 7266197,
        "title": "",
        "region": {"id": 36, "title": "Воронежская область"},
        "start_price": 35612.46,
        "current_price": 35612.46,
        "source_links": [{"link": "https://m-ets.ru/242937-2"}],
    }
    records = TorgiRussiaClient._extract_public_lot_records(
        html_with_detail_lot(record), require_linked=False,
    )

    assert len(records) == 1
    assert records[0]["id"] == 7266197
    assert records[0]["title"] == ""
    assert records[0]["source_links"][0]["link"] == "https://m-ets.ru/242937-2"


def test_empty_title_is_recovered_only_from_matching_official_mets_detail():
    search_record = {
        "id": 7266197,
        "title": "",
        "region_title": "Воронежская область",
        "start_price": 35612.46,
        "current_price": 35612.46,
        "status": {"title": "Идёт приём заявок"},
    }
    detail_record = {
        **search_record,
        "source_links": [
            {"link": "https://m-ets.ru/242937-2", "title": "Лот на ЭТП"},
            {"link": "https://m-ets.ru/242937", "title": "Торги на ЭТП"},
        ],
    }
    detail_html = html_with_meta([detail_record], total=1)
    mets_html = (
        '<html><head><meta itemprop="sku" content="242937-МЭТС-2"></head><body>'
        '<h1>242937-МЭТС</h1><h2 class="lot-title">Земельный участок 600 кв. м</h2>'
        '<div class="lot-regnumber">Идентификационный номер: 242937-МЭТС-2</div>'
        '<div class="lot-cost-item price"><div class="value">35 612,46 ₽</div>'
        '<div class="title">Начальная цена</div></div>'
        '<div class="lot-cost-item status"><div class="lot-status-name">'
        'Торги в стадии приема заявок</div></div>'
        '<span itemprop="description">Земельный участок в Воронежской области</span>'
        '</body></html>'
    )
    search_url = "https://xn----etbpba5admdlad.xn--p1ai/search"
    detail_url = "https://xn----etbpba5admdlad.xn--p1ai/lot/7266197"
    mets_url = "https://m-ets.ru/242937-2"
    mets_public_url = "https://meetings.m-ets.ru/242937-2"
    session = RoutedSession({
        search_url: html_with_meta([search_record], total=1),
        detail_url: detail_html,
        mets_public_url: mets_html,
    })
    client = TorgiRussiaClient(session=session)

    lots, metadata = client.search_lots(TorgiRussiaSearchFilters(region_id=36))

    assert metadata["loaded"] == 1
    assert lots[0].external_id == "torgi-russia:7266197"
    assert lots[0].title == "Земельный участок 600 кв. м"
    assert lots[0].raw_data["title_evidence"] == "official_mets_detail"
    assert lots[0].raw_data["title_evidence_url"] == mets_public_url
    assert lots[0].raw_data["title_evidence_canonical_url"] == mets_url
    assert lots[0].raw_data["title_evidence_external_id"] == "242937-2"
    assert session.urls == [search_url, detail_url, mets_public_url]


def test_empty_title_recovery_falls_back_from_mets_spinner_to_canonical():
    search_record = {
        "id": 7266197,
        "title": "",
        "region_title": "Воронежская область",
        "start_price": 35612.46,
        "current_price": 35612.46,
        "status": {"title": "Идёт приём заявок"},
    }
    detail_record = {
        **search_record,
        "region": {"id": 36, "title": "Воронежская область"},
        "source_links": [{"link": "https://m-ets.ru/242937-2", "title": "Лот на ЭТП"}],
    }
    detail_html = html_with_detail_lot(detail_record)
    placeholder = (
        '<html><head><meta name="robots" content="noindex, noarchive"></head>'
        '<body><div class="gorizontal-vertikal">'
        '<img src="data:image/gif;base64,R0lGODlhQgBCAAAA"></div></body></html>'
    )
    mets_html = (
        '<html><head><meta itemprop="sku" content="242937-МЭТС-2"></head><body>'
        '<h2 class="lot-title">Земельный участок 600 кв. м</h2>'
        '<div>Идентификационный номер: 242937-МЭТС-2</div>'
        '<div class="lot-cost-item price"><div class="value">35 612,46 ₽</div>'
        '<div class="title">Начальная цена</div></div>'
        '<div class="lot-cost-item status"><div class="lot-status-name">'
        'Торги в стадии приема заявок</div></div>'
        '<span itemprop="description">Земельный участок в Воронежской области</span>'
        '</body></html>'
    )
    search_url = "https://xn----etbpba5admdlad.xn--p1ai/search"
    detail_url = "https://xn----etbpba5admdlad.xn--p1ai/lot/7266197"
    mirror_url = "https://meetings.m-ets.ru/242937-2"
    canonical_url = "https://m-ets.ru/242937-2"
    session = RoutedSession({
        search_url: html_with_meta([search_record], total=1),
        detail_url: detail_html,
        mirror_url: placeholder,
        canonical_url: mets_html,
    })

    lots, metadata = TorgiRussiaClient(session=session).search_lots(
        TorgiRussiaSearchFilters(region_id=36)
    )

    assert metadata["quarantined_records"] == 0
    assert lots[0].title == "Земельный участок 600 кв. м"
    assert lots[0].raw_data["title_evidence_url"] == canonical_url
    assert session.urls == [search_url, detail_url, mirror_url, canonical_url]


def test_empty_title_fallback_rejects_mets_price_mismatch():
    search_record = {
        "id": 7266197,
        "title": "",
        "region_title": "Воронежская область",
        "start_price": 35612.46,
    }
    detail_record = {
        **search_record,
        "source_links": [{"link": "https://m-ets.ru/242937-2"}],
    }
    mets_html = (
        '<html><head><meta itemprop="sku" content="242937-МЭТС-2"></head><body>'
        '<h1>242937-МЭТС</h1><h2 class="lot-title">Чужой объект</h2>'
        '<div>Идентификационный номер: 242937-МЭТС-2</div>'
        '<div class="lot-cost-item price"><div class="value">99 999 ₽</div>'
        '<div class="title">Начальная цена</div></div>'
        '</body></html>'
    )
    search_url = "https://xn----etbpba5admdlad.xn--p1ai/search"
    detail_url = "https://xn----etbpba5admdlad.xn--p1ai/lot/7266197"
    mets_url = "https://m-ets.ru/242937-2"
    mets_public_url = "https://meetings.m-ets.ru/242937-2"
    client = TorgiRussiaClient(session=RoutedSession({
        search_url: html_with_meta([search_record], total=1),
        detail_url: html_with_meta([detail_record], total=1),
        mets_public_url: mets_html,
    }))

    lots, metadata = client.search_lots(TorgiRussiaSearchFilters(region_id=36))
    assert lots == []
    assert metadata["quarantine_reasons"] == {"empty_title": 1}
    assert metadata["quarantine_samples"][0]["external_id"] == "7266197"
    assert metadata["quarantine_samples"][0]["recovery_failure"] == "RuntimeError:mets_price_mismatch"
    assert "unknown_parser_drop" not in metadata["quarantine_reasons"]


def test_systemic_malformed_page_still_fails_closed():
    records = [
        {"id": item_id, "title": "", "region_title": "Республика Адыгея"}
        for item_id in range(1, 5)
    ]
    client = TorgiRussiaClient(session=FakeSession(html_with_meta(records, total=4)))

    with pytest.raises(RuntimeError, match="systemic malformed records"):
        client.search_lots(TorgiRussiaSearchFilters(region_id=1))


def test_legitimate_zero_region_stays_zero_with_proven_ssr_meta():
    client = TorgiRussiaClient(session=FakeSession(html_with_meta([], total=0)))
    lots, metadata = client.search_lots(TorgiRussiaSearchFilters(region_id=1))
    assert lots == []
    assert metadata["loaded"] == 0
    assert metadata["total"] == 0


def test_repeated_nonempty_page_aborts_source_before_reconciliation():
    """A stale upstream page must not be mistaken for a completed region."""
    connector = TorgiRussiaConnector()
    connector._region_ids = [1]

    class RepeatingClient:
        def search_lots(self, filters):
            return (
                [SimpleNamespace(external_id="torgi-russia:123")],
                {"has_more": filters.page == 1},
            )

    connector.client = RepeatingClient()
    filters = TorgiRussiaSearchFilters(category_id="6", history_only=False, page=1)
    first = asyncio.run(connector.search(filters))
    assert first.next_cursor == "region:0:2"
    with pytest.raises(RuntimeError, match="repeated pagination identity"):
        asyncio.run(connector.search(filters, first.next_cursor))


def test_different_pages_are_not_mistaken_for_repeated_inventory():
    connector = TorgiRussiaConnector()
    connector._region_ids = [1]

    class PagedClient:
        def search_lots(self, filters):
            return (
                [SimpleNamespace(external_id=f"torgi-russia:{filters.page}")],
                {"has_more": filters.page == 1},
            )

    connector.client = PagedClient()
    filters = TorgiRussiaSearchFilters(category_id="6", history_only=False, page=1)
    first = asyncio.run(connector.search(filters))
    second = asyncio.run(connector.search(filters, first.next_cursor))
    assert second.next_cursor is None

def test_scoped_ssr_keeps_canonical_string_ids_and_quarantines_invalid_rows():
    a = {"id": "42", "title": "Дом", "region_title": "Республика Адыгея"}
    b = {"id": True, "title": "Лот с ошибочным ID", "region_title": "Республика Адыгея"}
    html = html_with_meta([a, b], total=2).replace(
        "</main>", '<a href="/lot/99">Соседний виджет</a></main>'
    )
    client = TorgiRussiaClient(session=FakeSession(html))
    rows, meta = client.search_lots(TorgiRussiaSearchFilters(region_id=1))
    assert [lot.external_id for lot in rows] == ["torgi-russia:42"]
    assert meta["catalogue_rows"] == 2 and meta["quarantined_records"] == 1


def test_missing_last_page_requires_independent_count_and_page_size():
    from bankrotai.torgi_russia import checked_page_metadata

    with pytest.raises(RuntimeError, match="pagination end is unverified"):
        checked_page_metadata({"current_page": 2, "total": 65}, 2, transport="test")
    metadata = checked_page_metadata(
        {"current_page": 2, "total": 65, "per_page": 24}, 2, transport="test",
    )
    assert metadata["has_more"] and metadata["total_pages"] == 3


def test_wrong_page_and_short_regional_walk_cannot_report_success(monkeypatch):
    from bankrotai.torgi_russia import checked_page_metadata

    with pytest.raises(RuntimeError, match="wrong page"):
        checked_page_metadata({"current_page": 1, "last_page": 3}, 2, transport="test")
    connector = TorgiRussiaConnector()
    connector._region_ids = [1]
    monkeypatch.setattr(connector.client, "search_lots", lambda filters: (
        [], {"has_more": False, "catalogue_rows": 1, "catalogue_ids": [42], "total": 2},
    ))
    with pytest.raises(RuntimeError, match="advertised=2 observed=1"):
        asyncio.run(connector.search(TorgiRussiaSearchFilters()))


def test_exact_detail_uses_string_id_keeps_cadastres_and_does_not_invent_timing(monkeypatch):
    row = {
        "id": "11",
        "title": "Помещение, кадастровый номер 76:23:010101:42",
        "information": "Помещение. Адрес: Ярославская область, г. Ярославль, ул. Свободы, д. 9; "
                       "Адрес организатора: г. Москва, ул. Арбат, д. 1.",
        "cadastrals": ["76:23:010101:42", "76:23:010101:43", "без номера"],
        "trade_form": "Публичное предложение",
        "begin_offer_time": "2027-01-21 10:30:00",
        "stages": {"begin_bid_time": "15.12.2026", "end_bid_time": "2027-01-19 18:00:00"},
    }
    lot, = TorgiRussiaClient.parse_search_payload({"data": [row]})
    connector = TorgiRussiaConnector()
    html = html_with_detail_lot(row)
    monkeypatch.setattr(connector.client, "fetch_lot_page", lambda _: (html, lot.lot_url))
    exact = asyncio.run(connector.enrich_lot(lot))
    assert exact.address == "Ярославская область, г. Ярославль, ул. Свободы, д. 9"
    assert exact.cadastral_number is None
    assert exact.raw_data["cadastral_numbers"] == ["76:23:010101:42", "76:23:010101:43"]
    assert exact.application_start_at is None and exact.auction_at is None
    assert exact.application_deadline.isoformat() == "2027-01-19T18:00:00"
    assert exact.raw_data["auction_at_applicable"] is False


def test_conflicting_visible_deadlines_do_not_win_or_reuse_storage_proof():
    from datetime import datetime
    from bankrotai.services.source_auction_facts import source_auction_date

    row = {"id": 11, "title": "Дом"}
    html = html_with_detail_lot(row).replace("</main>",
        '<div class="lot-data__text"><span>Конец приема заявок:</span> 22.01.2027 10:00</div>'
        '<div class="lot-data__text"><span>Конец приема заявок:</span> 23.01.2027 12:00</div></main>')
    parsed = TorgiRussiaClient.parse_lot_page(html, "https://example.test/lot/11")
    assert parsed.application_deadline is None
    assert "application_deadline" in parsed.date_conflicts
    source = SimpleNamespace(
        source_system="torgi-russia.ru", external_id="torgi-russia:11",
        application_deadline=datetime(2027, 1, 22, 10), raw_data={
          **parsed.as_dict(), "detail_enrichment_version": 8,
          "verified_source_fields": {
              "application_deadline": {"sha256": "a" * 64, "checked_at_utc": "2026-12-05T10:00:00+00:00"}
          },
        },
    )
    assert source_auction_date(source, "application_deadline") is None

def test_exact_property_region_conflict_is_quarantined_without_shallow_write(monkeypatch):
    from bankrotai.services.detail_freshness import without_failed_etp_details
    from bankrotai.services.ingestion_models import SourceSyncResult
    from bankrotai.services.ingestion_quarantine import quarantine_detail_error

    row = {
        "id": 11, "title": "Помещение", "cadastrals": ["76:23:010101:42"],
        "information": "Помещение по адресу: Вологодская область, г. Вологда, ул. Мира, д. 5",
    }
    lot, = TorgiRussiaClient.parse_search_payload({"data": [row]})
    connector = TorgiRussiaConnector()
    monkeypatch.setattr(connector.client, "fetch_lot_page", lambda _: (html_with_detail_lot(row), lot.lot_url))
    row["stages"] = {"begin_bid_time": "2026-10-19 10:00:00", "end_bid_time": "2026-11-24 10:00:00"}
    schedule = asyncio.run(connector.enrich_schedule(lot))
    assert schedule.application_deadline.isoformat() == "2026-11-24T10:00:00"
    assert not schedule.address and not schedule.cadastral_number and not schedule.description
    assert not schedule.raw_data["cadastral_numbers"] and not schedule.raw_data["address"]
    with pytest.raises(ValueError, match="torgi_russia_exact_property_region_conflict") as caught:
        asyncio.run(connector.enrich_lot(lot))
    result = SourceSyncResult(source_system="torgi-russia.ru")
    assert quarantine_detail_error(result, lot, caught.value)
    assert result.quarantined_records == 1
    lot.raw_data["detail_enrichment_status"] = "failed"
    assert without_failed_etp_details([lot], "torgi-russia.ru") == [lot]
    lot.raw_data["detail_enrichment_quarantined"] = True
    assert without_failed_etp_details([lot], "torgi-russia.ru") == []


def test_moving_region_is_replayed_once_then_other_regions_continue_without_certification():
    from bankrotai.services.sale_evidence import Walk

    connector = TorgiRussiaConnector()
    connector._region_ids = [1, 2]
    pages = iter([([1, 2], 3, True), ([3, 4], 4, False),
                  ([1, 2], 4, True), ([3, 4, 5], 5, False), ([6], 1, False)])

    class MovingClient:
        def search_lots(self, filters):
            ids, total, more = next(pages)
            return ([SimpleNamespace(external_id=f"torgi-russia:{i}", source_system="torgi-russia.ru",
                                     title="Property") for i in ids],
                    {"catalogue_ids": ids, "total": total, "has_more": more})

    connector.client = MovingClient()
    walk = Walk("torgi-russia.ru")
    cursor = None
    for expected in ["region:0:2", "region:0:1:retry", "region:0:2:retry", "region:1:1", None]:
        result = asyncio.run(connector.search({}, cursor))
        evidence = walk.page(cursor, result)
        if expected in {"region:0:1:retry", "region:0:2:retry", "region:1:1"}:
            assert evidence["pagination"] == "unknown"
        cursor = result.next_cursor
        assert cursor == expected
