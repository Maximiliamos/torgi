from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest
import requests

from bankrotai.connectors.registry.fedresurs_public import (
    FedresursBiddingsConnector, FedresursBiddingsFilters, FedresursPublicError,
)


GUID = "0bfb1414-f35a-4333-90b1-4cc43f356eee"
OTHER_GUID = "094ddd0c-98b1-4669-b514-f5f8b481c70f"
LOT = {
    "number": 1,
    "tradeObject": "Жилое помещение, площадью 27,2 м2; кадастровый номер: 34:35:030120:21499; местоположение: Волгоградская область, г. Волжский, ул. Молодежная, д. 42",
    "startPrice": 858600.0,
    "advancePercent": 20,
    "stepPricePercent": 5,
    "status": {"code": "BiddingDeclared", "name": "Объявлены торги"},
    "classifiers": ["Жилые здания (помещения)"],
}
CARD = {
    "message": {"guid": OTHER_GUID, "number": "25715622", "datePublish": "2026-11-26T17:39:15.223"},
    "applicationPeriod": {"startDate": "2026-11-27T00:00:00", "endDate": "2027-01-11T23:59:00"},
    "biddingPeriod": {"startDate": "2027-01-14T09:00:00", "endDate": "2027-01-14T11:00:00"},
    "tradePlace": {"name": "Профит", "url": "https://etp-profit.ru"},
    "debtor": {"name": "Тестовый должник"},
    "organizer": {"name": "Тестовый организатор"},
    "arbitrManager": {"name": "Тестовый управляющий"},
    "legalCase": {"number": "А00-123/2026"},
    "type": {"code": "OpenAuction"},
}


class Response:
    def __init__(self, value, status=200):
        self.value, self.status_code = value, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.value


class Session:
    def __init__(self, *, lots=None):
        self.lots = [deepcopy(LOT)] if lots is None else lots
        self.calls = []

    def get(self, url, *, params=None, headers, timeout):
        self.calls.append((url, params, headers))
        assert "Authorization" not in headers
        if url.endswith("/reference-book/regions"):
            return Response([{"code": "94", "description": "Регион каталога"}])
        if url.endswith("/biddings"):
            offset = params["offset"]
            return Response({"pageData": [{"guid": GUID if offset == 0 else OTHER_GUID, "number": "23849–ОАОФ"}] if offset < 2 else [], "found": 2})
        if url.endswith("/lots"):
            offset, limit = params["offset"], params["limit"]
            assert 1 <= limit <= 15  # Match the website's accepted page window.
            return Response({"pageData": self.lots[offset:offset + limit], "found": len(self.lots)})
        return Response(deepcopy(CARD))


def connector(session=None):
    return FedresursBiddingsConnector(session=session or Session(), request_interval=0)


def test_link_filters_use_the_public_wire_contract_and_individual_lots():
    filters = FedresursBiddingsFilters.from_url(
        "https://fedresurs.ru/biddings?tradeType=all&price=null&tradePeriod=null&bankrupt=null&onlyAvailableToParticipate=true&regionNumber=94&limit=15"
    )
    session = Session()
    page = asyncio.run(connector(session).search(filters))
    params = session.calls[0][1]
    assert params == {"limit": 1, "offset": 0, "regionCode": "94", "onlyAvailableToParticipate": "true"}
    lot = page.items[0]
    assert lot.external_id == f"{GUID}:1"
    assert lot.cadastral_number == "34:35:030120:21499"
    assert lot.raw_data["region_code"] == "34"  # Never copy catalogue region 94 to property.
    assert lot.region_name is None
    assert lot.area == 27.2
    assert lot.start_price == 858600
    assert lot.deposit_percent == 20
    assert lot.application_deadline.isoformat() == "2027-01-11T23:59:00"
    assert lot.auction_at.isoformat() == "2027-01-14T09:00:00"
    assert lot.efresb_message_number == "25715622"
    assert lot.auction_status == "scheduled"
    assert page.metadata["complete_source_inventory"] is False
    assert page.metadata["archival_enabled"] is False


def test_nested_lot_pages_do_not_skip_lots_or_collapse_different_biddings():
    lots = [{**LOT, "number": n} for n in (1, 2, 3)]
    client = connector(Session(lots=lots))
    filters = FedresursBiddingsFilters(page_size=2)
    seen = []
    cursor = None
    for _ in range(4):
        page = asyncio.run(client.search(filters, cursor))
        seen.extend(item.external_id for item in page.items)
        cursor = page.next_cursor
    assert seen == [f"{g}:{n}" for g in (GUID, OTHER_GUID) for n in (1, 2, 3)]
    assert cursor is None


def test_price_filter_does_not_import_other_lots_from_a_matching_bidding():
    client = connector(Session(lots=[LOT, {**LOT, "number": 2, "startPrice": 10}]))
    page = asyncio.run(client.search(FedresursBiddingsFilters(price_min=100)))
    assert [item.external_id for item in page.items] == [f"{GUID}:1"]
    assert page.next_cursor == "1:0:-"


def test_explicit_detail_lookup_preserves_authoritative_deadlines():
    lot = asyncio.run(connector().fetch_lot(f"{GUID}:1"))
    assert lot.bankruptcy_case_number == "А00-123/2026"
    assert lot.auction_manager_name == "Тестовый управляющий"
    assert lot.raw_data["lot"]["number"] == 1


@pytest.mark.parametrize("cursor", ["../admin", "-1:0:-", "10000:0:-", "0:15:-", "0:0:not-a-guid"])
def test_bad_cursors_are_rejected_without_network_requests(cursor):
    session = Session()
    with pytest.raises(ValueError):
        asyncio.run(connector(session).search(FedresursBiddingsFilters(), cursor))
    assert not session.calls


@pytest.mark.parametrize("payload", [{"items": []}, {"pageData": [], "found": 2}, {"pageData": "invalid", "found": 0}])
def test_unexpected_or_incomplete_pages_are_not_treated_as_source_end(payload):
    session = Session()
    session.get = lambda *_args, **_kwargs: Response(payload)
    with pytest.raises(FedresursPublicError):
        asyncio.run(connector(session).search(FedresursBiddingsFilters()))


def test_provider_block_is_not_silently_reported_as_an_empty_catalogue():
    session = Session()
    session.get = lambda *_args, **_kwargs: Response({}, 429)
    with pytest.raises(FedresursPublicError):
        asyncio.run(connector(session).search(FedresursBiddingsFilters()))


def test_repeated_lot_page_is_detected_before_it_can_loop_forever():
    session = Session(lots=[{**LOT, "number": n} for n in (1, 2, 3)])
    original = session.get

    def repeat(url, **kwargs):
        if url.endswith("/lots"):
            return Response({"pageData": session.lots[:2], "found": 3})
        return original(url, **kwargs)

    session.get = repeat
    client = connector(session)
    first = asyncio.run(client.search(FedresursBiddingsFilters(page_size=2)))
    with pytest.raises(FedresursPublicError, match="did not advance"):
        asyncio.run(client.search(FedresursBiddingsFilters(page_size=2), first.next_cursor))


def test_registry_uses_public_catalogue_and_discovery_cannot_archive_missing_lots():
    from bankrotai.connectors.registry import connector_registry
    from bankrotai.services.ingestion import default_source_specs, source_full_specs

    assert isinstance(connector_registry.create("fedresurs.ru"), FedresursBiddingsConnector)
    assert "fedresurs.ru" not in {spec.source_id for spec in default_source_specs()}
    spec, = source_full_specs("fedresurs.ru")
    assert spec.reconcile_missing is False
    assert spec.max_batches == 10
