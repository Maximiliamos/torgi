import asyncio
import json
from datetime import datetime
from unittest.mock import patch

import requests
import pytest

from bankrotai.connectors.registry.torgi_russia import TorgiRussiaConnector
from bankrotai.scraper_contracts import TorgiRussiaSearchFilters
from bankrotai.torgi_russia import PUBLIC_REGION_FILTER_EXPECTATIONS, PUBLIC_REGION_FILTER_IDS, TorgiRussiaClient


def test_missing_next_route_is_not_a_schema_failure_or_closure():
    from bankrotai.connectors.exact_publication_unavailable import ExactPublicationUnavailable

    def parse(route, status):
        flight = f'0:{{"c":["","lot","{route}"]}}\n6c:E{{"digest":"NEXT_HTTP_ERROR_FALLBACK;{status}"}}\n'
        html = f"<script>self.__next_f.push({json.dumps([1, flight])})</script>"
        return TorgiRussiaClient.parse_lot_page(html, "https://xn----etbpba5admdlad.xn--p1ai/lot/123")

    with pytest.raises(ExactPublicationUnavailable, match="next_route_404"):
        parse("123", 404)
    for route, status in (("124", 404), ("123", 403)):
        with pytest.raises(RuntimeError, match="identity does not match"):
            parse(route, status)


def _nextjs_search_html(
    items: list[dict],
    *,
    current_page: int = 1,
    last_page: int = 1,
    total: int | None = None,
    per_page: int = 24,
) -> str:
    flight = "25:" + json.dumps(
        [
            "$",
            "$L86",
            None,
            {
                "initialLots": items,
                "initialMeta": {
                    "current_page": current_page,
                    "last_page": last_page,
                    "per_page": per_page,
                    "total": len(items) if total is None else total,
                },
            },
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ) + "\n"
    script_payload = json.dumps([1, flight], ensure_ascii=False)
    links = "".join(f'<a href="/lot/{item["id"]}">lot</a>' for item in items)
    return (
        "<html><body><main>"
        + links
        + f"</main><script>self.__next_f.push({script_payload})</script></body></html>"
    )


def _new_site_lot(*, lot_id: int = 7180653, region_title: str = "Владимирская область") -> dict:
    return {
        "id": lot_id,
        "title": "Здание 33:01:000001:42",
        "status": "Идёт приём заявок",
        "status_id": 1,
        "pictures": [
            {
                "id": 1,
                "url": "https://example.test/full.jpg",
            }
        ],
        "start_price": 5105700,
        "current_price": 4900000,
        "price_difference": 205700,
        "region_title": region_title,
        "marketplace_title": "ЭТП.ТР",
        "trade_type_title": "Коммерческие торги",
        "trade_form": "Открытый аукцион",
        "days_remaining": "10 дней до торгов",
        "category_ids": [6, 343],
    }


def test_torgi_russia_search_requires_matching_cadastral_number() -> None:
    html = """
    <article><a href="/lot/111">First</a><p>76:02:000000:1</p></article>
    <article><a href="/lot/6884641">Second</a><p>76:02:071501:198</p></article>
    """

    assert TorgiRussiaClient._matching_lot_url(html, "76:02:071501:198").endswith("/lot/6884641")
    assert TorgiRussiaClient._matching_lot_url(html, "76:02:071501:999") is None


def test_torgi_russia_lot_page_parses_gallery_and_related_links() -> None:
    html = """
    <div id="lot-gallery" data-gallery='[
      {"url":"/pictures/one.jpg","thumb_url":"/thumb/one.jpg"},
      {"url":"https://cdn.example/two.jpg"}
    ]'></div>
    <a href="https://catalog.lot-online.ru/notice/21000002210000009602/1">Торги на ЭТП</a>
    <a href="https://torgi.gov.ru/new/public/lots/lot/example/(lotInfo:info)">Лот на ГИС Торги</a>
    """

    result = TorgiRussiaClient.parse_lot_page(
        html,
        "https://xn----etbpba5admdlad.xn--p1ai/lot/6884641",
    )

    assert result.torgi_russia_url.endswith("/lot/6884641")
    assert result.etp_url == "https://catalog.lot-online.ru/notice/21000002210000009602/1"
    assert result.gis_torgi_url.endswith("/(lotInfo:info)")
    assert result.image_urls == [
        "https://xn----etbpba5admdlad.xn--p1ai/pictures/one.jpg",
        "https://cdn.example/two.jpg",
    ]


def test_torgi_russia_lot_page_parses_structured_detail_fields() -> None:
    html = """
    <dl>
      <dt>Адрес местонахождения имущества</dt><dd>г. Ярославль, ул. Свободы, 1</dd>
      <dt>Категория имущества</dt><dd>Земельные участки</dd>
      <dt>Начало приема заявок</dt><dd>20.08.2026 в 09:00</dd>
      <dt>Окончание приема заявок</dt><dd>25.08.2026 в 18:00</dd>
      <dt>Дата проведения аукциона</dt><dd>27.08.2026 в 10:30</dd>
    </dl>
    """

    result = TorgiRussiaClient.parse_lot_page(html, "https://торги-россии.рф/lot/1")

    assert result.address == "г. Ярославль, ул. Свободы, 1"
    assert result.category == "Земельные участки"
    assert result.application_start_at.isoformat() == "2026-08-20T09:00:00"
    assert result.application_deadline.isoformat() == "2026-08-25T18:00:00"
    assert result.auction_at.isoformat() == "2026-08-27T10:30:00"


def test_torgi_russia_lot_page_parses_current_lot_data_rows() -> None:
    html = """
    <div class="lot-data__text"><span>Начало приёма заявок:</span> 24.08.2026 10:00</div>
    <div class="lot-data__text"><span>Конец приёма заявок:</span> 28.09.2026 10:00</div>
    <div class="lot-data__text"><span>Начало приема ценовых предложений:</span> 30.09.2026 10:00</div>
    <div class="lot-data__text"><span>Конец приема ценовых предложений:</span> 30.09.2026 15:00</div>
    """

    result = TorgiRussiaClient.parse_lot_page(html, "https://торги-россии.рф/lot/2")

    assert result.application_start_at.isoformat() == "2026-08-24T10:00:00"
    assert result.application_deadline.isoformat() == "2026-09-28T10:00:00"
    assert result.auction_at.isoformat() == "2026-09-30T10:00:00"


def test_torgi_russia_enrichment_keeps_raw_dates_json_serializable() -> None:
    item = _new_site_lot()
    item["stages"] = {"begin_bid_time": "2026-08-20 09:00:00",
                      "end_bid_time": "2026-08-25 18:00:00",
                      "begin_offer_time": "2026-08-27 10:30:00"}
    html = _nextjs_search_html([item])
    connector = TorgiRussiaConnector()
    lot = TorgiRussiaClient.parse_search_payload({"data": [_new_site_lot()]})[0]
    with patch.object(connector.client, "fetch_lot_page", return_value=(html, lot.lot_url)):
        enriched = asyncio.run(connector.enrich_lot(lot))
    raw = json.loads(json.dumps(enriched.raw_data))
    assert raw["application_start_at"] == "2026-08-20T09:00:00"
    assert raw["application_deadline"] == "2026-08-25T18:00:00"
    assert raw["auction_at"] == "2026-08-27T10:30:00"
    assert enriched.application_start_at.isoformat() == raw["application_start_at"]
    assert enriched.application_deadline.isoformat() == raw["application_deadline"]
    assert enriched.auction_at.isoformat() == raw["auction_at"]


def test_torgi_russia_parse_search_page() -> None:
    html = """
    <main><article class="card">
      <div class="card-meta"><div class="card-meta__item">7143576</div><div class="card-meta__item">Республика Башкортостан</div></div>
      <div class="card-gallery" data-photos='[{"url":"/pictures/one.png"}]'></div>
      <h3 class="card__title"><a href="/lot/7143576">Земельный участок 02:31:040801:78</a></h3>
      <p class="card__excerpt">Участок площадью 1489 кв.м.</p>
      <div class="card__bids" data-current-bid="345 870,00" data-start-bid="500 000,00"></div>
    </article></main>
    """
    lots = TorgiRussiaClient.parse_search_page(
        html,
        "https://xn----etbpba5admdlad.xn--p1ai/search?categories%5B0%5D=6&history_only=0",
    )
    assert len(lots) == 1
    lot = lots[0]
    assert lot.external_id == "torgi-russia:7143576"
    assert lot.region_slug == "02"
    assert lot.cadastral_number == "02:31:040801:78"
    assert lot.start_price == 500000
    assert lot.current_price == 345870
    assert lot.raw_data["image_urls"] == [
        "https://xn----etbpba5admdlad.xn--p1ai/pictures/one.png"
    ]


def test_torgi_russia_parse_new_search_payload() -> None:
    payload = {"data": [_new_site_lot()]}
    lots = TorgiRussiaClient.parse_search_payload(payload)
    assert len(lots) == 1
    assert lots[0].external_id == "torgi-russia:7180653"
    assert lots[0].region_slug == "33"
    assert lots[0].cadastral_number == "33:01:000001:42"
    assert lots[0].start_price == 5105700
    assert lots[0].current_price == 4900000
    assert lots[0].raw_data["image_urls"] == ["https://example.test/full.jpg"]
    assert lots[0].raw_data["marketplace"] == "ЭТП.ТР"
    assert lots[0].raw_data["trade_type"] == "Коммерческие торги"
    assert lots[0].auction_type == lots[0].raw_data["trade_form"]
    assert lots[0].raw_data["source_status"] == "Идёт приём заявок"



def test_torgi_russia_extracts_full_building_address_from_catalogue_title() -> None:
    item = _new_site_lot()
    item["title"] = (
        "Квартира, общ.пл. 63,9 кв.м., к/н: 50:16:0302009:1849, "
        "адрес: МО, г. Ногинск, ул. Леснова, д. 3 к. 1, кв. 10. "
        "П.1495-ТАИ. Собств: Сёмина Е.Е. Цена: 8 012 000,00 р."
    )

    lot = TorgiRussiaClient.parse_search_payload({"data": [item]})[0]

    assert lot.address == "МО, г. Ногинск, ул. Леснова, д. 3 к. 1"
    assert lot.raw_data["listing_fingerprint"]


def test_torgi_russia_catalogue_address_requires_explicit_address_label() -> None:
    item = _new_site_lot()
    item["title"] = "Квартира в Ногинске рядом с улицей Леснова, кадастр 50:16:0302009:1849"

    lot = TorgiRussiaClient.parse_search_payload({"data": [item]})[0]

    assert lot.address is None


def test_torgi_russia_accepts_canonical_decimal_string_identifier() -> None:
    item = _new_site_lot()
    item["id"] = str(item["id"])

    lot = TorgiRussiaClient.parse_search_payload({"data": [item]})[0]

    assert lot.external_id == "torgi-russia:7180653"


@pytest.mark.parametrize("bad_id", [True, "-1", "7.5", " 42 ", "лот-42"])
def test_torgi_russia_rejects_noncanonical_identifier(bad_id) -> None:
    item = _new_site_lot()
    item["id"] = bad_id

    assert TorgiRussiaClient.parse_search_payload({"data": [item]}) == []


def test_torgi_russia_normalizes_structured_trade_type_for_postgres() -> None:
    item = _new_site_lot()
    item["trade_type"] = {"id": 1, "title": "Банкротство"}
    item.pop("trade_type_title", None)

    lot = TorgiRussiaClient.parse_search_payload({"data": [item]})[0]

    assert lot.auction_type == lot.raw_data["trade_form"]
    assert lot.raw_data["trade_type"] == {"id": 1, "title": "Банкротство"}


def test_torgi_russia_extracts_lots_from_nextjs_flight_payload() -> None:
    html = _nextjs_search_html([_new_site_lot()], current_page=1, last_page=209, total=5000)
    records, metadata = TorgiRussiaClient.parse_next_search_payload(
        html,
        page_url=(
            "https://xn----etbpba5admdlad.xn--p1ai/"
            "search?search=&categorie_childs%5B%5D=6&page=1"
        ),
        current_page=1,
    )

    assert [item["id"] for item in records] == [7180653]
    assert records[0]["region_title"] == "Владимирская область"
    assert metadata["has_more"] is True
    assert metadata["total_pages"] == 209
    assert metadata["total"] == 5000
    assert metadata["per_page"] == 24


def test_torgi_russia_parser_ignores_cookie_and_ad_overlays() -> None:
    html = _nextjs_search_html(
        [_new_site_lot()], current_page=2, last_page=209, total=5000,
    ).replace(
        "<main>",
        """
        <div role="dialog" data-ad-popup>
          <button aria-label="Закрыть">Закрыть</button>
          <a href="/landing_ad/999">Рекламный объект 999</a>
        </div>
        <aside aria-label="Уведомление об использовании cookie">
          <button>Хорошо</button>
        </aside>
        <main>
        """,
    )

    records, metadata = TorgiRussiaClient.parse_next_search_payload(
        html,
        page_url="https://xn----etbpba5admdlad.xn--p1ai/search?page=2",
        current_page=2,
    )

    assert [item["id"] for item in records] == [7180653]
    assert metadata["has_more"] is True
    assert metadata["total_pages"] == 209


def test_torgi_russia_nextjs_parser_ignores_unlinked_widget_lots() -> None:
    linked = _new_site_lot(lot_id=7180653)
    hidden = _new_site_lot(lot_id=7180654)
    flight = "27:" + json.dumps(
        ["$", "$L95", None, {"lots": [linked, hidden]}],
        ensure_ascii=False,
        separators=(",", ":"),
    ) + "\n"
    html = (
        '<main><a href="/lot/7180653">shown</a></main>'
        f"<script>self.__next_f.push({json.dumps([1, flight], ensure_ascii=False)})</script>"
    )

    records, _ = TorgiRussiaClient.parse_next_search_payload(
        html,
        page_url="https://xn----etbpba5admdlad.xn--p1ai/search?page=1",
        current_page=1,
    )

    assert [item["id"] for item in records] == [7180653]


def test_torgi_russia_new_payload_matches_cadastral_number() -> None:
    payload = {
        "data": [
            {"id": 1, "title": "Лот 76:02:000000:1"},
            {"id": 2, "title": "Лот 76:02:071501:198"},
        ]
    }
    result = TorgiRussiaClient._matching_lot_url_from_payload(payload, "76:02:071501:198")
    assert result == "https://xn----etbpba5admdlad.xn--p1ai/lot/2"


def test_torgi_russia_parse_detail_payload() -> None:
    detail = TorgiRussiaClient.parse_detail_payload(
        {
            "information": (
                "Недвижимое имущество, расположенное по адресу: Владимирская область, "
                "г. Суздаль, ул. Ленина, д. 1. К\\н: 33:05:130102:857<br>Начальная цена: 10 ₽"
            ),
            "cadastrals": ["33:05:130102:857"],
            "pictures": [{"link": "https://example.test/one.jpg"}],
            "trade_link": "https://example.test/trade/1",
            "status": {"id": 1, "title": "Идёт приём заявок"},
        }
    )

    assert detail["address"] == "Владимирская область, г. Суздаль, ул. Ленина, д. 1"
    assert detail["cadastral_numbers"] == ["33:05:130102:857"]
    assert detail["image_urls"] == ["https://example.test/one.jpg"]
    assert "Начальная цена" in detail["description"]


def test_torgi_russia_search_uses_verified_real_estate_categories() -> None:
    item = _new_site_lot()
    html = _nextjs_search_html([item], current_page=1, last_page=1, total=1)

    class Response:
        url = (
            "https://xn----etbpba5admdlad.xn--p1ai/"
            "search?categorie_childs%5B%5D=7&page=1"
        )
        text = html

        def raise_for_status(self):
            return None

    class Session:
        headers = {}
        called_url = None
        called_params = None

        def get(self, url, *, params=None, timeout=None):
            self.called_url = url
            self.called_params = params
            return Response()

    session = Session()
    client = TorgiRussiaClient(session=session)
    lots, metadata = client.search_lots(TorgiRussiaSearchFilters())

    assert session.called_url == "https://xn----etbpba5admdlad.xn--p1ai/search"
    selected_categories = [
        value for key, value in session.called_params if key == "categorie_childs[]"
    ]
    assert selected_categories == [7, 33, 343, 9, 18, 17, 16]
    assert ("page", 1) in session.called_params
    assert len(lots) == 1
    assert metadata["transport"] == "public-nextjs-html"
    assert metadata["per_page"] == 24
    assert lots[0].raw_data["transport"] == "public-nextjs-html"


def test_torgi_russia_page_two_uses_hydration_api_not_repeated_ssr() -> None:
    page_two_item = _new_site_lot(lot_id=7254906, region_title="Республика Адыгея")

    class Response:
        url = "https://xn--80aqu.xn----etbpba5admdlad.xn--p1ai/api/v2/search?page=2"
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [page_two_item],
                "meta": {
                    "current_page": 2, "last_page": 4,
                    "total": 85, "per_page": 24,
                },
            }

    class Session:
        headers = {}

        def __init__(self):
            self.called_url = None
            self.called_json = None
            self.called_headers = None

        def post(self, url, *, json=None, headers=None, timeout=None):
            self.called_url = url
            self.called_json = json
            self.called_headers = headers
            return Response()

    session = Session()
    lots, metadata = TorgiRussiaClient(session=session).search_lots(
        TorgiRussiaSearchFilters(page=2, region_id=1)
    )

    assert session.called_url.endswith("/api/v2/search")
    assert session.called_json == {
        "search": "",
        "history_only": 0,
        "categorie_childs": [7, 33, 343, 9, 18, 17, 16],
        "regions": [1],
        "page": 2,
    }
    assert session.called_headers == {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://xn----etbpba5admdlad.xn--p1ai",
        "Referer": "https://xn----etbpba5admdlad.xn--p1ai/",
    }
    assert [lot.external_id for lot in lots] == ["torgi-russia:7254906"]
    assert metadata["has_more"] is True
    assert metadata["total_pages"] == 4
    assert metadata["transport"] == "public-first-party-json"


def test_torgi_russia_page_two_ids_differ_from_ssr_page_one() -> None:
    first_item = _new_site_lot(lot_id=7255000, region_title="Республика Адыгея")
    second_item = _new_site_lot(lot_id=7254906, region_title="Республика Адыгея")

    class Response:
        def __init__(self, *, url: str, text: str = "", payload: dict | None = None):
            self.url = url
            self.text = text
            self.content = text.encode()
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class Session:
        headers = {}

        def get(self, url, *, params=None, timeout=None):
            return Response(
                url=f"{url}?page=1",
                text=_nextjs_search_html(
                    [first_item], current_page=1, last_page=2, total=2
                ),
            )

        def post(self, url, *, json=None, headers=None, timeout=None):
            return Response(
                url=url,
                payload={
                    "data": [second_item],
                    "meta": {
                        "current_page": 2,
                        "last_page": 2,
                        "total": 2,
                        "per_page": 24,
                    },
                },
            )

    client = TorgiRussiaClient(session=Session())
    page_one, _ = client.search_lots(
        TorgiRussiaSearchFilters(page=1, region_id=1)
    )
    page_two, metadata = client.search_lots(
        TorgiRussiaSearchFilters(page=2, region_id=1)
    )

    assert {lot.external_id for lot in page_one}.isdisjoint(
        lot.external_id for lot in page_two
    )
    assert metadata["has_more"] is False


def test_torgi_russia_page_api_rejects_wrong_page() -> None:
    class Response:
        url = "https://xn--80aqu.xn----etbpba5admdlad.xn--p1ai/api/v2/search?page=2"
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [_new_site_lot()],
                "meta": {"current_page": 1, "last_page": 4},
            }

    class Session:
        headers = {}

        def post(self, _url, *, json=None, headers=None, timeout=None):
            return Response()

    with pytest.raises(RuntimeError, match="wrong page"):
        TorgiRussiaClient(session=Session()).search_lots(
            TorgiRussiaSearchFilters(page=2, region_id=1)
        )


def test_torgi_russia_page_api_proves_partial_terminal_page() -> None:
    terminal_items = [
        _new_site_lot(
            lot_id=7188706 - index,
            region_title="Республика Адыгея",
        )
        for index in range(13)
    ]

    class Response:
        url = "https://xn--80aqu.xn----etbpba5admdlad.xn--p1ai/api/v2/search?page=4"
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": terminal_items,
                "meta": {
                    "current_page": 4, "last_page": 4,
                    "total": 85, "per_page": 24,
                },
            }

    class Session:
        headers = {}

        def post(self, _url, *, json=None, headers=None, timeout=None):
            return Response()

    lots, metadata = TorgiRussiaClient(session=Session()).search_lots(
        TorgiRussiaSearchFilters(page=4, region_id=1)
    )

    assert len(lots) == 13
    assert len({lot.external_id for lot in lots}) == 13
    assert metadata["total"] == 85
    assert metadata["per_page"] == 24
    assert metadata["total_pages"] == 4
    assert metadata["has_more"] is False


def test_torgi_russia_connector_uses_verified_internal_region_filter_ids() -> None:
    connector = TorgiRussiaConnector()
    assert connector._region_ids == list(PUBLIC_REGION_FILTER_IDS)
    assert connector._region_ids[0] == 1
    assert connector._region_ids[-1] == 86
    assert len(connector._region_ids) == 86
    assert PUBLIC_REGION_FILTER_EXPECTATIONS[80] == "83"
    assert PUBLIC_REGION_FILTER_EXPECTATIONS[81] == "86"
    assert PUBLIC_REGION_FILTER_EXPECTATIONS[82] == "87"
    assert PUBLIC_REGION_FILTER_EXPECTATIONS[83] == "89"
    assert PUBLIC_REGION_FILTER_EXPECTATIONS[84] == "82"
    assert PUBLIC_REGION_FILTER_EXPECTATIONS[85] == "92"
    assert PUBLIC_REGION_FILTER_EXPECTATIONS[86] is None


def test_torgi_russia_connector_pages_each_region_without_legacy_region_api() -> None:
    connector = TorgiRussiaConnector()
    connector._region_ids = [33, 76]
    calls = []

    def search(filters):
        calls.append((filters.region_id, filters.page))
        return [], {
            "has_more": filters.region_id == 33 and filters.page == 1,
            "total_pages": 2 if filters.region_id == 33 else 1,
        }

    connector.client.search_lots = search
    first = asyncio.run(connector.search(TorgiRussiaSearchFilters()))
    second = asyncio.run(connector.search(TorgiRussiaSearchFilters(), first.next_cursor))
    third = asyncio.run(connector.search(TorgiRussiaSearchFilters(), second.next_cursor))

    assert calls == [(33, 1), (33, 2), (76, 1)]
    assert first.next_cursor == "region:0:2"
    assert second.next_cursor == "region:1:1"
    assert third.next_cursor is None
    assert third.metadata["regions_total"] == 2
    assert third.metadata["progress_total"] == 2


def test_torgi_russia_legacy_numeric_cursor_maps_to_first_region() -> None:
    assert TorgiRussiaConnector._decode_cursor("17") == (0, 17)
    assert TorgiRussiaConnector._decode_cursor("region:5:17") == (5, 17)


def test_torgi_russia_accepts_khmao_yugra_public_title() -> None:
    item = _new_site_lot(region_title="Ханты-Мансийский автономный округ - Югра")
    html = _nextjs_search_html([item], total=1)

    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1&regions%5B%5D=81"
        text = html

        def raise_for_status(self):
            return None

    class Session:
        headers = {}

        def get(self, _url, *, params=None, timeout=None):
            return Response()

    lots, metadata = TorgiRussiaClient(session=Session()).search_lots(
        TorgiRussiaSearchFilters(region_id=81)
    )

    assert len(lots) == 1
    assert lots[0].region_slug == "86"
    assert lots[0].region_name == "Ханты-Мансийский автономный округ - Югра"
    assert metadata["region_id"] == 81


def test_torgi_russia_accepts_shifted_internal_region_filter_id() -> None:
    item = _new_site_lot(region_title="Ненецкий автономный округ")
    html = _nextjs_search_html([item], total=1)

    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1&regions%5B%5D=80"
        text = html

        def raise_for_status(self):
            return None

    class Session:
        headers = {}

        def get(self, _url, *, params=None, timeout=None):
            return Response()

    lots, metadata = TorgiRussiaClient(session=Session()).search_lots(
        TorgiRussiaSearchFilters(region_id=80)
    )

    assert len(lots) == 1
    assert lots[0].region_slug == "83"
    assert metadata["region_id"] == 80


def test_torgi_russia_accepts_other_territories_source_bucket() -> None:
    item = _new_site_lot(
        region_title="Иные территории, включая город и космодром Байконур"
    )
    html = _nextjs_search_html([item], total=1)

    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1&regions%5B%5D=86"
        text = html

        def raise_for_status(self):
            return None

    class Session:
        headers = {}

        def get(self, _url, *, params=None, timeout=None):
            return Response()

    lots, metadata = TorgiRussiaClient(session=Session()).search_lots(
        TorgiRussiaSearchFilters(region_id=86)
    )

    assert len(lots) == 1
    assert lots[0].region_slug is None
    assert lots[0].region_name == "Иные территории, включая город и космодром Байконур"
    assert metadata["region_id"] == 86


def test_torgi_russia_rejects_ignored_region_filter() -> None:
    item = _new_site_lot(region_title="Тамбовская область")
    html = _nextjs_search_html([item], total=1)

    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1&regions%5B%5D=33"
        text = html

        def raise_for_status(self):
            return None

    class Session:
        headers = {}

        def get(self, _url, *, params=None, timeout=None):
            return Response()

    client = TorgiRussiaClient(session=Session())
    try:
        client.search_lots(TorgiRussiaSearchFilters(region_id=33))
    except RuntimeError as exc:
        assert "public region filter was not applied" in str(exc)
    else:
        raise AssertionError("ignored region filter must fail closed")


def test_torgi_russia_region_guard_accepts_nested_live_region_shape() -> None:
    item = _new_site_lot(region_title="Республика Адыгея")
    item["region"] = {"title": item.pop("region_title")}
    html = _nextjs_search_html([item], total=1)

    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1&regions%5B%5D=1"
        text = html
        status_code = 200
        content = html.encode()

        def raise_for_status(self):
            return None

    class Session:
        headers = {}

        def get(self, _url, *, params=None, timeout=None):
            return Response()

    lots, _metadata = TorgiRussiaClient(session=Session()).search_lots(
        TorgiRussiaSearchFilters(region_id=1)
    )

    assert len(lots) == 1
    assert lots[0].region_slug == "01"
    assert lots[0].region_name == "Республика Адыгея"


def test_torgi_russia_retries_incomplete_http_body() -> None:
    item = _new_site_lot()
    html = _nextjs_search_html([item], total=1)

    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1"
        text = html
        status_code = 200

        def raise_for_status(self):
            return None

    class Session:
        headers = {}

        def __init__(self):
            self.calls = 0

        def get(self, _url, *, params=None, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise requests.exceptions.ChunkedEncodingError("incomplete body")
            return Response()

    session = Session()
    with patch("bankrotai.torgi_russia.time.sleep") as sleep:
        lots, _ = TorgiRussiaClient(session=session).search_lots(TorgiRussiaSearchFilters())

    assert len(lots) == 1
    assert session.calls == 2
    assert [call.args[0] for call in sleep.call_args_list] == [1]


def test_torgi_russia_retries_read_timeout_with_exact_backoff() -> None:
    item = _new_site_lot()
    html = _nextjs_search_html([item], total=1)

    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1"
        text = html
        status_code = 200

        def raise_for_status(self):
            return None

    class Session:
        headers = {}

        def __init__(self):
            self.calls = 0

        def get(self, _url, *, params=None, timeout=None):
            self.calls += 1
            if self.calls <= 2:
                raise requests.ReadTimeout("temporary read timeout")
            return Response()

    session = Session()
    with patch("bankrotai.torgi_russia.time.sleep") as sleep:
        lots, _ = TorgiRussiaClient(session=session).search_lots(TorgiRussiaSearchFilters())

    assert len(lots) == 1
    assert session.calls == 3
    assert [call.args[0] for call in sleep.call_args_list] == [1, 2]


@pytest.mark.parametrize("refusal", [401, 403, 429])
def test_torgi_russia_retries_only_retryable_http_statuses(refusal) -> None:
    item = _new_site_lot()
    html = _nextjs_search_html([item], total=1)

    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1"
        text = html

        def __init__(self, status_code):
            self.status_code = status_code

        def raise_for_status(self):
            if self.status_code >= 400:
                response = requests.Response()
                response.status_code = self.status_code
                raise requests.HTTPError(f"HTTP {self.status_code}", response=response)

    class Session:
        headers = {}

        def __init__(self, statuses):
            self.statuses = list(statuses)
            self.calls = 0

        def get(self, _url, *, params=None, timeout=None):
            status = self.statuses[self.calls]
            self.calls += 1
            return Response(status)

    retry_session = Session([503, 200])
    with patch("bankrotai.torgi_russia.time.sleep") as sleep:
        lots, _ = TorgiRussiaClient(session=retry_session).search_lots(TorgiRussiaSearchFilters())
    assert len(lots) == 1
    assert retry_session.calls == 2
    assert [call.args[0] for call in sleep.call_args_list] == [1]

    permanent_session = Session([refusal])
    with patch("bankrotai.torgi_russia.time.sleep") as sleep:
        try:
            TorgiRussiaClient(session=permanent_session).search_lots(TorgiRussiaSearchFilters())
        except requests.HTTPError:
            pass
        else:
            raise AssertionError(f"HTTP {refusal} must fail without retry")
    assert permanent_session.calls == 1
    sleep.assert_not_called()


def test_torgi_russia_exhausts_transient_status_retries_fail_closed() -> None:
    class Response:
        url = "https://xn----etbpba5admdlad.xn--p1ai/search?page=1"
        text = ""
        status_code = 503

        def raise_for_status(self):
            response = requests.Response()
            response.status_code = self.status_code
            raise requests.HTTPError("HTTP 503", response=response)

    class Session:
        headers = {}

        def __init__(self):
            self.calls = 0

        def get(self, _url, *, params=None, timeout=None):
            self.calls += 1
            return Response()

    session = Session()
    with patch("bankrotai.torgi_russia.time.sleep") as sleep:
        try:
            TorgiRussiaClient(session=session).search_lots(TorgiRussiaSearchFilters())
        except requests.HTTPError:
            pass
        else:
            raise AssertionError("exhausted transient retries must fail closed")

    assert session.calls == 5
    assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4, 8]


@pytest.mark.parametrize(
    ("upstream", "expected"),
    [
        ("Идёт приём заявок", "active"),
        ({"title": "Прием заявок"}, "active"),
        ("Завершено", "closed"),
        ({"title": "Торги отменены"}, "closed"),
        ("Истёк срок торгов", "unknown"),
        ("", "unknown"),
        ({}, "unknown"),
        ("Неизвестный статус", "unknown"),
    ],
)
def test_p14_torgi_russia_requires_authoritative_status(upstream, expected) -> None:
    item = _new_site_lot()
    item["status"] = upstream
    lots = TorgiRussiaClient.parse_search_payload({"data": [item]})
    assert len(lots) == 1
    assert lots[0].auction_status == expected
    assert lots[0].raw_data["source_status"] == upstream


def test_p14_torgi_russia_history_never_becomes_active() -> None:
    item = _new_site_lot()
    assert TorgiRussiaClient.parse_search_payload(
        {"data": [item]}, history_only=True
    )[0].auction_status == "archived"


def test_p14_legacy_html_unknown_is_not_assumed_active() -> None:
    html = """<main><article class="card">
      <h3 class="card__title"><a href="/lot/7143576">Земельный участок</a></h3>
      <p class="card__excerpt">Участок площадью 1489 кв.м.</p>
    </article></main>"""
    assert TorgiRussiaClient.parse_search_page(
        html, "https://xn----etbpba5admdlad.xn--p1ai/search?history_only=0"
    )[0].auction_status == "unknown"
    with_status = html.replace(
        '<p class="card__excerpt">',
        '<span class="card__status">Завершены</span><p class="card__excerpt">',
    )
    assert TorgiRussiaClient.parse_search_page(
        with_status, "https://xn----etbpba5admdlad.xn--p1ai/search?history_only=0"
    )[0].auction_status == "closed"


def test_torgi_russia_lot_page_prefers_property_description_over_generic_address() -> None:
    html = """
    <table>
      <tr><th>Описание лота</th><td>
        Земельный участок, площадью 885 кв. м., по адресу:
        Ярославская область, Гаврилов-Ямский, с/п Заячье-Холмский,
        с. Унимерь, кадастровый номер 76:04:033901:2483
      </td></tr>
      <tr><th>Адрес</th><td>
        Ярославская область, г. Переславль-Залесский, Кривоколенный переулок, 16
      </td></tr>
      <tr><th>Конец подачи заявок</th><td>10.11.2026 18:00</td></tr>
      <tr><th>Дата проведения</th><td>14.11.2026 10:30</td></tr>
    </table>
    """

    detail = TorgiRussiaClient.parse_lot_page(
        html, "https://xn----etbpba5admdlad.xn--p1ai/lot/7267108"
    )

    assert detail.address == (
        "Ярославская область, Гаврилов-Ямский, "
        "с/п Заячье-Холмский, с. Унимерь"
    )
    assert detail.application_deadline.isoformat() == "2026-11-10T18:00:00"
    assert detail.auction_at.isoformat() == "2026-11-14T10:30:00"
    assert "76:04:033901:2483" in detail.description


def test_torgi_russia_detail_description_address_accepts_location_phrase() -> None:
    detail = TorgiRussiaClient.parse_detail_payload({
        "information": (
            "Земельный участок, по адресу: Ярославская область, "
            "Гаврилов-Ямский, с/п Заячье-Холмский, с. Унимерь, "
            "Кадастровый номер: 76:04:033901:2483"
        )
    })

    assert detail["address"] == (
        "Ярославская область, Гаврилов-Ямский, "
        "с/п Заячье-Холмский, с. Унимерь"
    )

def test_torgi_russia_actual_land_address_in_catalogue_and_detail() -> None:
    # Redacted excerpt from a real November 2026 Next.js auction-card title.
    # The cadastral number precedes the address; a legal pledge notice follows it.
    from bankrotai.torgi_russia_address import extract_catalogue_address

    title = (
        "Земельный участок, площадью 1 500 кв. м, с кадастровым номером: "
        "47:22:0325001:373, расположенный по адресу: "
        "Ленинградская область, Волосовский район, д Прологи. "
        "В залоге у банка."
    )
    expected = "Ленинградская область, Волосовский район, д Прологи"

    assert extract_catalogue_address(title) == expected
    assert TorgiRussiaClient._property_address_from_description(title) == expected
    result = TorgiRussiaClient.parse_detail_payload({"information": f"<p>{title}</p>"})
    assert result["address"] == expected
    assert result["cadastral_numbers"] == ["47:22:0325001:373"]

def test_torgi_russia_reported_current_timeline_pairs_with_comma_dates() -> None:
    html = """
    <div>
      <p class="label-sm text-neutral-950">30.10.2026, 10:00</p>
      <p class="text-xs text-neutral-500">Начало приема заявок</p>
    </div>
    <div>
      <p class="label-sm text-neutral-500">04.12.2026, 10:00</p>
      <p class="text-xs text-neutral-500">Конец приема заявок</p>
    </div>
    <div>
      <p class="label-sm text-neutral-500">07.12.2026, 10:00</p>
      <p class="text-xs text-neutral-500">Начало приема предложений о цене</p>
    </div>
    """

    result = TorgiRussiaClient.parse_lot_page(
        html,
        "https://xn----etbpba5admdlad.xn--p1ai/lot/7267108",
    )

    assert result.application_start_at.isoformat() == "2026-10-30T10:00:00"
    assert result.application_deadline.isoformat() == "2026-12-04T10:00:00"
    assert result.auction_at.isoformat() == "2026-12-07T10:00:00"


def test_torgi_russia_reported_nextjs_stages_and_exact_status() -> None:
    item = _new_site_lot(
        lot_id=7267108,
        region_title="Ярославская область",
    )
    item.update({
        "status": {
            "id": 1,
            "title": "Идёт приём заявок",
        },
        "information": (
            "<p>Земельный участок, площадью 885 кв. м., "
            "по адресу: Ярославская область, Гаврилов-Ямский, "
            "с/п Заячье-Холмский, с. Унимерь, "
            "кадастровый номер 76:04:033901:2483</p>"
        ),
        "cadastrals": ["76:04:033901:2483"],
        "stages": {
            "begin_bid_time": "2026-10-30 10:00:00",
            "end_bid_time": "2026-12-04 10:00:00",
            "begin_offer_time": "2026-12-07 10:00:00",
            "end_offer_time": "",
        },
    })

    html = _nextjs_search_html([item])

    result = TorgiRussiaClient.parse_lot_page(
        html,
        "https://xn----etbpba5admdlad.xn--p1ai/lot/7267108",
    )

    assert result.auction_status == "active"
    assert result.application_start_at.isoformat() == "2026-10-30T10:00:00"
    assert result.application_deadline.isoformat() == "2026-12-04T10:00:00"
    assert result.auction_at.isoformat() == "2026-12-07T10:00:00"
    assert result.cadastral_numbers == ["76:04:033901:2483"]
    assert "Унимерь" in result.description


def test_nextjs_detail_never_uses_recommended_cadastre_or_primary_link():
    item = _new_site_lot(lot_id=7267108)
    item["cadastrals"] = ["33:01:000001:42"]
    item["information"] = "Здание 33:01:000001:42"
    primary = "https://torgi.gov.ru/new/public/lots/lot/23000054230000000401_9/(lotInfo:info)"
    item["source_links"] = [{"link": primary, "title": "Лот на ГИС Торги"}]
    html = _nextjs_search_html([item]) + '''
    <article>Рекомендуемый лот 77:01:0004010:123
    <a href="https://torgi.gov.ru/new/public/lots/lot/OTHER_1/(lotInfo:info)">ГИС</a>
    </article>'''
    detail = TorgiRussiaClient.parse_lot_page(html, "https://торги-россии.рф/lot/7267108")
    assert detail.cadastral_numbers == ["33:01:000001:42"]
    assert detail.gis_torgi_url == primary


def test_nextjs_detail_requires_the_requested_record():
    html = _nextjs_search_html([_new_site_lot(lot_id=999)])
    with pytest.raises(RuntimeError, match="identity"):
        TorgiRussiaClient.parse_lot_page(html, "https://торги-россии.рф/lot/7267108")


def test_enrichment_refuses_unproven_legacy_detail_identity():
    connector = TorgiRussiaConnector()
    lot = TorgiRussiaClient.parse_search_payload({"data": [_new_site_lot()]})[0]
    with patch.object(connector.client, "fetch_lot_page", return_value=("<html>Login</html>", lot.lot_url)):
        with pytest.raises(RuntimeError, match="identity"):
            asyncio.run(connector.enrich_lot(lot))
    assert lot.detail_level == "search"
    assert "detail_enrichment_status" not in lot.raw_data


def test_torgi_russia_reported_completed_exact_status_is_closed() -> None:
    item = _new_site_lot(
        lot_id=7265021,
        region_title="Московская область",
    )
    item.update({
        "status": {
            "id": 5,
            "title": "Торги не состоялись",
        },
        "information": (
            "<p>Квартира по адресу: МО, г. Ногинск, "
            "ул. Леснова, д. 3 к. 1, кв. 10, "
            "кадастровый номер 50:16:0302009:1849</p>"
        ),
        "cadastrals": ["50:16:0302009:1849"],
        "stages": {
            "begin_bid_time": "2026-08-01 10:00:00",
            "end_bid_time": "2026-09-01 10:00:00",
            "begin_offer_time": "2026-09-05 10:00:00",
            "end_offer_time": "",
        },
    })

    html = _nextjs_search_html([item])

    result = TorgiRussiaClient.parse_lot_page(
        html,
        "https://xn----etbpba5admdlad.xn--p1ai/lot/7265021",
    )

    assert result.auction_status == "closed"
    assert result.address == "МО, г. Ногинск, ул. Леснова, д. 3 к. 1"


def test_torgi_russia_detail_enrichment_v8_keeps_v7_until_natural_expiry() -> None:
    assert TorgiRussiaConnector.detail_enrichment_version == 9
    assert TorgiRussiaConnector.compatible_detail_enrichment_versions == frozenset({7, 8, 9})



def test_scoped_reverse_time_labels_with_seconds():
    primary = _new_site_lot()
    primary["stages"] = {}
    flight = "25:" + json.dumps(["$", "$L86", None, {"lot": primary}], ensure_ascii=False, separators=(",", ":")) + "\n"
    html = f"<script>self.__next_f.push({json.dumps([1, flight])})</script>"
    html += """<li><p>Дата и время начала подачи заявок:</p><p>01.12.2026 в 09:00:15 (МСК)</p></li>
        <li><p>20.12.2026, 18:00</p><p>Дата и время окончания приема заявок</p></li>
        <div class="similar"><li><p>Начало подачи заявок</p><p>01.01.2027, 10:00</p></li></div>"""
    lot = TorgiRussiaClient.parse_lot_page(html, f"https://торги-россии.рф/lot/{primary['id']}")
    assert lot.application_start_at == datetime(2026, 12, 1, 9, 0, 15)
    assert lot.application_deadline == datetime(2026, 12, 20, 18)


def test_primary_detail_record_wins_over_short_recommendation_with_same_id():
    primary = _new_site_lot()
    primary["stages"] = {"begin_bid_time": "2026-12-01 09:00:00",
                         "end_bid_time": "2026-12-20 18:00:00",
                         "begin_offer_time": "2026-12-21 10:00:00"}
    flight = "25:" + json.dumps(["$", "$L86", None, {
        "lot": primary, "recommendations": [_new_site_lot()]
    }], ensure_ascii=False, separators=(",", ":")) + "\n"
    html = f"<script>self.__next_f.push({json.dumps([1, flight])})</script>"
    detail = TorgiRussiaClient.parse_lot_page(
        html, f"https://торги-россии.рф/lot/{primary['id']}")
    assert detail.application_deadline == datetime(2026, 12, 20, 18)
    assert detail.auction_at == datetime(2026, 12, 21, 10)


def test_other_primary_identity_cannot_be_replaced_by_recommendation():
    flight = "25:" + json.dumps(["$", "$L86", None, {
        "lot": _new_site_lot(lot_id=999), "recommendations": [_new_site_lot()]
    }], ensure_ascii=False, separators=(",", ":")) + "\n"
    html = f"<script>self.__next_f.push({json.dumps([1, flight])})</script>"
    with pytest.raises(RuntimeError, match="primary detail identity"):
        TorgiRussiaClient.parse_lot_page(html, "https://торги-россии.рф/lot/7180653")


def test_nextjs_detail_uses_exact_primary_card_timeline_when_stage_payload_is_empty():
    item = _new_site_lot(lot_id=6754487)
    item.update({
        "status": "Торги объявлены",
        "stages": {},
        "information": "<p>Земельный участок, кадастровый номер 76:00:000000:1</p>",
    })
    html = _nextjs_search_html([item])
    primary_timeline = """
      <section class="lot-primary">
        <div class="lot-data__text"><span>Начало приема ценовых предложений:</span> 03.09.2026 10:00</div>
        <div class="lot-data__text"><span>Конец приема ценовых предложений:</span> 03.09.2026 11:00</div>
        <div class="lot-data__text"><span>Начало приёма заявок:</span> 27.07.2026 09:00</div>
        <div class="lot-data__text"><span>Конец приёма заявок:</span> 31.08.2026 16:00</div>
      </section>
      <article class="card-item recommendation">
        <div class="lot-data__text"><span>Начало приёма заявок:</span> 01.01.2030 10:00</div>
        <div class="lot-data__text"><span>Начало приема ценовых предложений:</span> 02.01.2030 10:00</div>
      </article>
      <noindex>
        <div class="lot-data__text"><span>Начало приёма заявок:</span> 01.01.2040 10:00</div>
      </noindex>
    """
    html = html.replace("</main>", primary_timeline + "</main>")
    result = TorgiRussiaClient.parse_lot_page(
        html, "https://xn----etbpba5admdlad.xn--p1ai/lot/6754487",
    )
    assert result.detail_identity_verified is True
    assert result.detail_external_id == "torgi-russia:6754487"
    assert result.application_start_at == datetime(2026, 7, 27, 9, 0)
    assert result.application_deadline == datetime(2026, 8, 31, 16, 0)
    assert result.auction_at == datetime(2026, 9, 3, 10, 0)


def test_nextjs_detail_marks_conflicting_payload_and_dom_dates_unresolved():
    item = _new_site_lot(lot_id=6754487)
    item.update({
        "stages": {
            "begin_bid_time": "2026-07-27 09:00:00",
            "end_bid_time": "2026-08-31 16:00:00",
            "begin_offer_time": "2026-09-03 10:00:00",
        },
    })
    html = _nextjs_search_html([item])
    html = html.replace(
        "</main>",
        '<div class="lot-data__text"><span>Начало приёма заявок:</span> 01.01.2030 10:00</div></main>',
    )
    result = TorgiRussiaClient.parse_lot_page(
        html, "https://xn----etbpba5admdlad.xn--p1ai/lot/6754487",
    )
    assert result.application_start_at is None


def test_catalogue_preserves_explicit_public_offer_form_and_no_separate_auction():
    item = _new_site_lot()
    item["trade_form"] = "Public offer"
    item["stages"] = {"begin_bid_time": "2026-12-11 09:00:00",
                      "end_bid_time": "2027-01-15 14:00:00",
                      "begin_offer_time": "2026-12-12 09:00:00"}
    lot = TorgiRussiaClient.parse_search_payload({"data": [item]})[0]
    assert lot.auction_type == "Public offer"
    assert lot.raw_data["trade_type"] == item["trade_type_title"]
    assert lot.application_deadline == datetime(2027, 1, 15, 14)
    assert lot.auction_at is None


def test_catalogue_does_not_infer_public_offer_from_absent_auction_date():
    item = _new_site_lot()
    item["trade_form"] = "Open auction"
    item["stages"] = {}
    lot = TorgiRussiaClient.parse_search_payload({"data": [item]})[0]
    assert lot.auction_type == "Open auction"
    assert lot.auction_at is None
