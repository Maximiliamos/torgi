import asyncio
from types import SimpleNamespace

import pytest

from bankrotai.bidexpert import BidExpertClient
from bankrotai.connectors.lot_online import LotOnlineClient, LotOnlineClientError
from bankrotai.connectors.registry.torgi_gov import TorgiGovConnector
from bankrotai.scrapers import TorgiGovClient, TorgiGovClientError
from bankrotai.scraper_contracts import BidExpertSearchFilters, LotOnlineSearchFilters, TorgiGovSearchFilters


def test_bidexpert_possesses_distinct_empty_terminal_unknown_and_error(monkeypatch):
    client = BidExpertClient()
    def response(html):
        monkeypatch.setattr(client, "_get_with_retry", lambda **_kwargs: SimpleNamespace(
            text=html, url="https://bidexpert.ru/bids/",
        ))
    card = '<div class="bid-item"><a href="/bids/lot/?n=1"><span class="title">Участок</span></a></div>'
    response(card)
    assert client.search_lots(BidExpertSearchFilters(category="land"))[1]["catalogue_pagination"] == "unknown"
    response('<p class="no-results">Лотов не найдено.</p>')
    assert client.search_lots(BidExpertSearchFilters(category="land"))[1]["catalogue_pagination"] == "terminal"
    response("<h1>Вход</h1>")
    with pytest.raises(RuntimeError, match="unverified"):
        client.search_lots(BidExpertSearchFilters(category="land"))
    response(card + '<span class="pages">Страница 1 из 2</span>')
    assert client.search_lots(BidExpertSearchFilters(category="land"))[1]["has_more"] is True
    with pytest.raises(RuntimeError, match="wrong"):
        client.search_lots(BidExpertSearchFilters(category="land", page=2))
    response(card + '<span class="pages">Страница 2 из 2</span>')
    with pytest.raises(RuntimeError, match="repeated"):
        client.search_lots(BidExpertSearchFilters(category="land", page=2))


def test_rad_does_not_treat_absent_markup_as_empty_catalogue(monkeypatch):
    client = LotOnlineClient()
    first = LotOnlineSearchFilters()
    empty = '<div class="ty-no-items">Нет товаров.</div>'
    assert client._parse_listing_html(empty, filters=first)[1]["catalogue_pagination"] == "terminal"
    with pytest.raises(LotOnlineClientError, match="unverified"):
        client._parse_listing_html("<h1>Вход</h1>", filters=first)
    card = ('<div class="ty-grid-list__item"><a class="product-title" '
            'href="/index.php?dispatch=products.view&product_id=1">Квартира</a></div>')
    assert client._parse_listing_html(card, filters=first)[1]["catalogue_pagination"] == "unknown"
    backward = '<div class="ty-pagination"><span class="ty-pagination__selected">2</span><a href="?page=1">1</a></div>'
    assert client._parse_listing_html(card + backward, filters=LotOnlineSearchFilters(page=2))[1]["catalogue_pagination"] == "unknown"
    last = backward.replace("</div>", '<span class="ty-pagination__next" aria-disabled="true">Дальше</span></div>')
    assert client._parse_listing_html(card + last, filters=LotOnlineSearchFilters(page=2))[1]["catalogue_pagination"] == "terminal"
    pager = '<div class="ty-pagination"><span class="ty-pagination__selected">1</span><a href="?page=2">2</a></div>'
    with pytest.raises(LotOnlineClientError, match="wrong"):
        client._parse_listing_html(card + pager, filters=LotOnlineSearchFilters(page=2))
    html = [card + pager]
    monkeypatch.setattr(client, "_get_with_retry", lambda *_a, **_k: SimpleNamespace(
        content=html[0].encode(), url="https://catalog.lot-online.ru/index.php",
    ))
    assert client.search_lots(first)[1]["catalogue_pagination"] == "more"
    html[0] = card + '<div class="ty-pagination"><span class="ty-pagination__selected">2</span><a href="?page=1">1</a></div>'
    with pytest.raises(RuntimeError, match="repeated"):
        client.search_lots(LotOnlineSearchFilters(page=2))


def test_gis_nested_empty_is_distinct_from_unrecognized_or_wrong_count(monkeypatch):
    client = TorgiGovClient()
    filters = TorgiGovSearchFilters(category_code="2")
    payload = [{"data": {"content": [], "totalElements": 0}, "page": {"number": 0, "last": True}}]
    monkeypatch.setattr(client, "_request_json", lambda _params: payload[0])
    assert client.search_lots(filters)[1]["catalogue_pagination"] == "terminal"
    payload[0] = {"message": "Please sign in"}
    with pytest.raises(TorgiGovClientError, match="schema"):
        client.search_lots(filters)
    payload[0] = {"content": [], "totalElements": 2, "last": True}
    with pytest.raises(TorgiGovClientError, match="contradicts"):
        client.search_lots(filters)


def test_gis_replayed_raw_page_is_error_even_when_normalized_list_is_empty():
    connector = TorgiGovConnector()
    def fake(f):
        more = f.category_code == "903" and f.page == 1
        return [], {"has_more": more, "raw_page_signature": f.category_code,
                    "page_number": f.page - 1, "catalogue_pagination": "more" if more else "terminal"}
    for client in connector._batch_clients:
        client.search_lots = fake
    filters = TorgiGovSearchFilters(category_code="903,2")
    first = asyncio.run(connector.search(filters))
    with pytest.raises(RuntimeError, match="repeated"):
        asyncio.run(connector.search(filters, first.next_cursor))


def test_page_number_429_is_not_a_provider_rate_limit():
    from bankrotai.services.source_resilience import classify_source_error
    result = classify_source_error("GIS repeated catalogue page; page=429 previous=3")
    assert not result.operational and result.http_status is None
    assert result.category == "parser_contract"


def test_partial_page_overlap_invalidates_completion_without_losing_verified_peers(monkeypatch):
    client = BidExpertClient()
    def card(number):
        return f'<div class="bid-item"><a href="/bids/lot/?n={number}"><span class="title">Участок</span></a></div>'
    listing = [card(1) + card(2) + '<span class="pages">Страница 1 из 2</span>']
    monkeypatch.setattr(client, "_get_with_retry", lambda **kwargs: SimpleNamespace(
        text=listing[0], url="https://bidexpert.ru/bids/",
    ))
    assert client.search_lots(BidExpertSearchFilters(category="land"))[1]["catalogue_pagination"] == "more"
    listing[0] = card(2) + card(3) + '<span class="pages">Страница 2 из 2</span>'
    lots, metadata = client.search_lots(BidExpertSearchFilters(category="land", page=2))
    assert {lot.external_id for lot in lots} == {"bidexpert:2", "bidexpert:3"}
    assert metadata["catalogue_pagination"] == "unknown" and metadata["has_more"] is False


def test_gis_nested_native_total_blocks_false_terminal_at_connector():
    connector = TorgiGovConnector()
    payload = {
        "data": {"content": [{"id": "A", "lotName": "land", "categoryCode": "903",
                              "lotStatus": "PUBLISHED", "priceMin": 100}],
                 "totalElements": 2, "totalPages": 1, "number": 0, "last": True}
    }
    connector.client._request_json = lambda _params: payload
    result = asyncio.run(connector.search(TorgiGovSearchFilters(category_code="903")))
    assert result.next_cursor is None
    assert result.metadata["advertised_total"] == 2
    assert result.metadata["unique_ids_seen"] == 1
    assert result.metadata["count_proof_issue"] == "terminal_unique_count_mismatch"
    assert result.metadata["catalogue_pagination"] == "unknown"


def test_gis_nested_native_total_pages_can_drive_next_page():
    client = TorgiGovClient()
    client._request_json = lambda _params: {
        "data": {"content": [{"id": "A", "lotName": "land", "categoryCode": "903",
                              "lotStatus": "PUBLISHED", "priceMin": 100}],
                 "page": {"number": 0, "totalPages": 2, "totalElements": 2}}
    }
    _, metadata = client.search_lots(TorgiGovSearchFilters(category_code="903", page_size=100))
    assert metadata["page_number"] == 0
    assert metadata["total_pages"] == 2
    assert metadata["has_more"] is True


@pytest.mark.parametrize("root, nested", [
    ({"totalElements": 2}, {"totalElements": 3}),
    ({"page": {"number": 0}}, {"number": 1}),
    ({"page": {"last": True}}, {"last": False}),
])
def test_gis_contradictory_nested_page_metadata_is_rejected(root, nested):
    client = TorgiGovClient()
    client._request_json = lambda _params: {
        **root, "data": {"content": [{"id": "A"}], **nested}
    }
    with pytest.raises(TorgiGovClientError, match="contradictory catalogue page metadata"):
        client.search_lots(TorgiGovSearchFilters(category_code="903"))


def test_gis_nested_batch_terminal_checks_exact_counts():
    async def run(total):
        connector = TorgiGovConnector(concurrency=1)
        def mock(params):
            if params["catCode"] == "2":
                return {"data": {"content": [], "page": {"totalElements": 0, "totalPages": 0, "number": 0, "last": True}}}
            page = int(params["page"])
            return {"data": {"content": [{"id": "A" if page == 0 else "B",
                        "lotName": "land", "categoryCode": "903", "lotStatus": "PUBLISHED", "priceMin": 100}],
                        "page": {"totalElements": total, "totalPages": 2, "number": page, "last": page == 1}}}
        for client in connector._batch_clients:
            client._request_json = mock
        filters = TorgiGovSearchFilters(category_code="903,2", page_size=100)
        first = await connector.search(filters)
        assert first.next_cursor is not None
        second = await connector.search(filters, first.next_cursor)
        assert second.next_cursor is None
        return second.metadata

    complete = asyncio.run(run(2))
    assert complete["catalogue_pagination"] == "terminal"
    assert complete["page_manifest"][0]["advertised_total"] == 2
    assert complete["page_manifest"][0]["unique_ids_seen"] == 2
    incomplete = asyncio.run(run(3))
    assert incomplete["catalogue_pagination"] == "unknown"
    assert incomplete["page_manifest"][0]["count_proof_issue"] == "terminal_unique_count_mismatch"


def test_gis_page_metadata_ignores_unselected_sibling_envelope():
    client = TorgiGovClient()
    client._request_json = lambda _params: {
        "content": [], "totalElements": 0, "last": True, "number": 0,
        "data": {"content": [{"id": "unselected"}], "totalElements": 5, "last": False}
    }
    lots, metadata = client.search_lots(TorgiGovSearchFilters(category_code="903"))
    assert lots == []
    assert metadata["catalogue_pagination"] == "terminal"
    assert metadata["page_info"]["totalElements"] == 0
