import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bankrotai.connectors.etp_sources import SOURCE_CONNECTOR_TYPES, SourceAccessError, SourceSchemaError
from bankrotai.connectors.etp_sources.fabrikant import lot_urls
from bankrotai.connectors.etp_sources.roseltorg import parse_roseltorg, RoseltorgUnpricedGoods
from bankrotai.connectors.registry.torgi_gov import TorgiGovConnector
from bankrotai.scraper_contracts import TorgiGovSearchFilters


def test_fabrikant_showcase_identity():
    token = "VBikd8IiSRrZQ-Gc7FaseQ/BR6PR9Vex5GD3dZV7o2IAg"
    links = [f"https://fabrikant.ru/procedure/search/lot/{token}",
             f"/v2/trades/procedure/lot/view/{token}", "/procedure/search/lot/foo/bar",
             f"https://example.org/procedure/search/lot/{token}"]
    assert lot_urls("".join(f'<a href="{u}">lot</a>' for u in links), base_url="https://www.fabrikant.ru/") == [
        f"https://www.fabrikant.ru/v2/trades/procedure/lot/view/{token}"]


def test_sberbank_block_is_not_a_json_parser_failure(monkeypatch):
    connector = SOURCE_CONNECTOR_TYPES["sberbank-ast.ru"]()
    response = SimpleNamespace(content="Действия блокированы защитой ЭТП".encode(),
                               json=Mock(side_effect=ValueError()))
    monkeypatch.setattr(connector, "_read_request", lambda *args, **kwargs: response)
    with pytest.raises(SourceAccessError, match="access limited"):
        asyncio.run(connector.search({}))
    response.content = b"<html>unexpected</html>"
    with pytest.raises(SourceSchemaError, match="invalid JSON"):
        asyncio.run(connector.search({}))


@pytest.mark.parametrize("title,goods", [
    ("Самосвал", True), ("Самосвал и здание", False),
    ("Стол лабораторный СЛ -180.80 .90.КРГ", True),
    ("Шкаф зонт - вытяжной ШЗВ -СТЛ.90.КРГ", True),
    ("Табурет лабораторный", True),
    ("Стеллаж С 120.50.200.М.5", True),
    ("Стеллаж С 120.50.200.М.5 и гараж", False),
    ("Стол лабораторный СЛ -180.80 .90.КРГ с земельным участком", False),
    ("Помещение лаборатории", False),
    ("Стол лабораторный СЛ 77:02:0020008:2010", False),
])
def test_zero_price_roseltorg(title, goods):
    category = "Грузовые автомобили" if title.startswith("Самосвал") else "Иное и годные остатки (кроме автомобильных)"
    profile = SOURCE_CONNECTOR_TYPES["roseltorg.ru"].profile
    body = f"""<div class="lot__content"><div data-feature-favorite-lots-procedure-number="SALE"
        data-feature-favorite-lots-lot-number="1"></div><h1 class="lot__title-text">{title}</h1>
        <a class="lot__category">Покупка</a><a class="lot__category">{category}</a>
        <div class="lot-sidebar__price"><div class="lot-price__title">Начальная цена</div>
        <div class="lot-sidebar__price-nums">0,00₽</div></div>
        <span class="lot-sidebar__status--acceptance">Прием заявок</span></div>"""
    with pytest.raises(SourceSchemaError) as caught:
        parse_roseltorg(profile, body, "https://www.roseltorg.ru/procedure/SALE/1", "roseltorg.ru:SALE-1")
    assert isinstance(caught.value, RoseltorgUnpricedGoods) == goods


@pytest.mark.parametrize("persistent", [True, False])
def test_gis_offset_replay_retries_only_the_repeated_page(persistent):
    connector = TorgiGovConnector(concurrency=1, requests_per_second=1000)
    calls = []

    def request(params):
        page = int(params["page"])
        if params["catCode"] == "2":
            return {"content": [], "totalElements": 0, "totalPages": 0, "number": 0, "last": True}
        calls.append(page)
        ids = ["A", "B"] if persistent or len(calls) <= 2 else ["C", "D"]
        return {"content": [{"id": value, "lotName": "Земельный участок", "categoryCode": "903",
                             "lotStatus": "PUBLISHED", "priceMin": 100} for value in ids],
                "totalElements": 4, "totalPages": 2, "number": page, "last": page == 1}

    for client in connector._batch_clients:
        client._request_json = request
    filters = TorgiGovSearchFilters(category_code="903,2", page_size=2)
    first = asyncio.run(connector.search(filters))
    if persistent:
        with pytest.raises(RuntimeError, match="repeated catalogue page"):
            asyncio.run(connector.search(filters, first.next_cursor))
    else:
        last = asyncio.run(connector.search(filters, first.next_cursor))
        assert last.metadata["catalogue_pagination"] == "unknown"
        assert last.metadata["page_manifest"][0]["ids"] == ["C", "D"]
    assert calls == [0, 1, 1]
