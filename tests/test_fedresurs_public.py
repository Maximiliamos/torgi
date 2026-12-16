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

    def get(self, url, *, params=None, headers, timeout, allow_redirects=False):
        self.calls.append((url, params, headers))
        assert "Authorization" not in headers
        if url.endswith("/reference-book/regions"):
            return Response([{"code": "94", "description": "Регион каталога"}])
        if url.endswith("/biddings"):
            offset = params["offset"]
            rows = [{"guid": guid, "number": "23849–ОАОФ"} for guid in (GUID, OTHER_GUID)]
            return Response({"pageData": rows[offset:offset + params["limit"]], "found": len(rows)})
        if url.endswith("/main"):
            return Response({"number": "23849–ОАОФ", "status": {"code": "BiddingDeclared"}})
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
    assert lot.region_name == "Волгоградская область"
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
    assert lot.procedure_number == "23849–ОАОФ"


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


def test_registry_uses_public_catalogue_and_full_sync_cannot_archive_missing_lots():
    from bankrotai.connectors.registry import connector_registry
    from bankrotai.services.ingestion import default_source_specs, source_full_specs

    assert isinstance(connector_registry.create("fedresurs.ru"), FedresursBiddingsConnector)
    assert "fedresurs.ru" in {spec.source_id for spec in default_source_specs()}
    spec, = source_full_specs("fedresurs.ru")
    assert spec.reconcile_missing is False
    assert spec.max_batches is None
    assert spec.require_source_end is True
    assert spec.resume_from_checkpoint is True
    assert spec.filters.full_catalogue is True


def test_full_catalogue_batches_all_biddings_and_all_lots():
    session = Session(lots=[{**LOT, "number": n} for n in range(1, 18)])
    client = connector(session)
    filters = FedresursBiddingsFilters(full_catalogue=True)
    metadata = asyncio.run(client.prepare_catalogue(filters))
    assert metadata == {"pages": 1, "procedures": 2}
    page = asyncio.run(client.search(filters))
    assert len(page.items) == 34
    assert len({lot.external_id for lot in page.items}) == 34
    assert page.next_cursor is None
    assert page.metadata["progress_current"] == 2
    assert page.metadata["archival_enabled"] is False
    catalogue_calls = [call for call in session.calls if call[0].endswith("/biddings")]
    assert len(catalogue_calls) == 1
    assert catalogue_calls[0][1]["limit"] == 15


def test_capped_catalogue_uses_every_provider_region(monkeypatch):
    from bankrotai.connectors.registry import fedresurs_nationwide as full

    monkeypatch.setattr(full, "CATALOGUE_CAP", 2)
    session = Session()
    original = session.get

    def regional(url, **kwargs):
        if url.endswith("/reference-book/regions"):
            return Response([{"code": "1"}, {"code": "2"}])
        if url.endswith("/biddings"):
            params = kwargs["params"]
            rows = [{"guid": GUID}, {"guid": OTHER_GUID}]
            if params.get("regionCode"):
                rows = [rows[int(params["regionCode"]) - 1]]
            return Response({"pageData": rows, "found": len(rows)})
        return original(url, **kwargs)

    session.get = regional
    client = connector(session)
    filters = FedresursBiddingsFilters(full_catalogue=True)
    assert asyncio.run(client.prepare_catalogue(filters))["regions"] == 2
    first = asyncio.run(client.search(filters))
    assert first.next_cursor == "r:1:0"
    resumed = connector(session)
    asyncio.run(resumed.prepare_catalogue(filters))
    assert resumed.restore_resume_checkpoint(first.metadata["resume_checkpoint"]) == first.next_cursor
    second = asyncio.run(resumed.search(filters, first.next_cursor))
    assert [lot.external_id for lot in first.items + second.items] == [f"{GUID}:1", f"{OTHER_GUID}:1"]
    assert second.next_cursor is None
    assert second.metadata["complete_source_inventory"] is False
    assert second.metadata["regions_completed"] == 2


def test_active_public_offer_does_not_invent_current_price():
    public_card = {**CARD, "type": {"code": "PublicOffer"}}
    lot = {**LOT, "status": {"code": "ApplicationSessionStarted"}, "priceReduction": "Цена снижается по периодам"}
    normalized = FedresursBiddingsConnector._normalize(GUID, {}, public_card, lot)
    assert normalized.start_price == 858600
    assert normalized.current_price is None
    assert normalized.raw_data["current_price_evidence"] == "unverified"


def test_full_catalogue_rejects_duplicate_procedure():
    session = Session()
    session.get = lambda *_args, **_kwargs: Response({"pageData": [{"guid": GUID}, {"guid": GUID}], "found": 2})
    with pytest.raises(FedresursPublicError, match="Repeated"):
        asyncio.run(connector(session).prepare_catalogue(FedresursBiddingsFilters(full_catalogue=True)))


def test_healthcheck_rejects_invalid_json_contract():
    session = Session()
    session.get = lambda *_args, **_kwargs: Response({"message": "not a catalogue"})
    assert asyncio.run(connector(session).healthcheck()).status == "unavailable"


def test_resumed_changed_manifest_restarts_current_region(monkeypatch):
    from bankrotai.connectors.registry import fedresurs_nationwide as full

    monkeypatch.setattr(full, "BATCH_PROCEDURES", 1)
    session = Session()
    filters = FedresursBiddingsFilters(full_catalogue=True)
    first = connector(session)
    asyncio.run(first.prepare_catalogue(filters))
    page = asyncio.run(first.search(filters))
    assert page.next_cursor == "r:0:1"
    original = session.get

    def changed(url, **kwargs):
        if url.endswith("/biddings"):
            return Response({"pageData": [{"guid": OTHER_GUID}, {"guid": GUID}], "found": 2})
        return original(url, **kwargs)

    session.get = changed
    resumed = connector(session)
    asyncio.run(resumed.prepare_catalogue(filters))
    assert resumed.restore_resume_checkpoint(page.metadata["resume_checkpoint"]) == page.next_cursor
    second = asyncio.run(resumed.search(filters, page.next_cursor))
    assert second.items[0].external_id == f"{OTHER_GUID}:1"
    assert second.next_cursor == "r:0:1"


def test_full_catalogue_yields_with_checkpoint_at_time_budget(monkeypatch):
    from bankrotai.connectors.registry import fedresurs_nationwide as full

    monkeypatch.setattr(full, "BATCH_PROCEDURES", 1)
    monkeypatch.setattr(full, "SLICE_SECONDS", 0)
    client = connector()
    filters = FedresursBiddingsFilters(full_catalogue=True)
    asyncio.run(client.prepare_catalogue(filters))
    page = asyncio.run(client.search(filters))
    assert page.metadata["continuation_required"] is True
    assert page.metadata["resume_checkpoint"]["next_cursor"] == page.next_cursor


@pytest.mark.parametrize("previous_version", [2, 3, 4])
def test_previous_property_policy_checkpoint_replays_the_first_slice(monkeypatch, previous_version):
    from bankrotai.connectors.registry import fedresurs_nationwide as full
    from bankrotai.services.real_estate_filter import is_sale_real_estate_lot

    monkeypatch.setattr(full, "BATCH_PROCEDURES", 1)
    session = Session(lots=[{**LOT, "tradeObject": "Доля 1/2 в праве собственности: " + LOT["tradeObject"]}])
    filters = FedresursBiddingsFilters(full_catalogue=True)
    first = connector(session)
    asyncio.run(first.prepare_catalogue(filters))
    page = asyncio.run(first.search(filters))
    checkpoint = {**page.metadata["resume_checkpoint"], "version": previous_version}
    assert page.next_cursor == "r:0:1"
    resumed = connector(session)
    asyncio.run(resumed.prepare_catalogue(filters))
    assert resumed.restore_resume_checkpoint(checkpoint) is None
    replayed = asyncio.run(resumed.search(filters))
    assert replayed.items[0].external_id == page.items[0].external_id
    assert not is_sale_real_estate_lot(replayed.items[0])
    assert replayed.metadata["resume_checkpoint"]["version"] == full.CHECKPOINT_VERSION


def test_resume_preserves_verified_procedures_across_overlapping_regions(monkeypatch):
    from bankrotai.connectors.registry import fedresurs_nationwide as full

    monkeypatch.setattr(full, "CATALOGUE_CAP", 2)
    session = Session()
    original = session.get

    def regional(url, **kwargs):
        if url.endswith("/reference-book/regions"):
            return Response([{"code": "1"}, {"code": "2"}])
        if url.endswith("/biddings"):
            rows = [{"guid": GUID}] if kwargs["params"].get("regionCode") else [{"guid": GUID}, {"guid": GUID}]
            return Response({"pageData": rows, "found": len(rows)})
        return original(url, **kwargs)

    session.get = regional
    filters = FedresursBiddingsFilters(full_catalogue=True)
    first = connector(session)
    asyncio.run(first.prepare_catalogue(filters))
    page = asyncio.run(first.search(filters))
    before = len([call for call in session.calls if call[0].endswith("/lots")])
    resumed = connector(session)
    asyncio.run(resumed.prepare_catalogue(filters))
    assert resumed.restore_resume_checkpoint(page.metadata["resume_checkpoint"]) == page.next_cursor
    second = asyncio.run(resumed.search(filters, page.next_cursor))
    assert second.items == []
    assert second.metadata["overlapping_procedures_skipped"] == 1
    assert len([call for call in session.calls if call[0].endswith("/lots")]) == before


@pytest.mark.parametrize("status", [302, 401, 403, 429, 451])
def test_access_refusal_and_redirect_stop_before_next_request(status):
    session = Session()
    calls = []

    def refused(*args, **kwargs):
        calls.append(kwargs)
        assert kwargs["allow_redirects"] is False
        return Response({}, status)

    session.get = refused
    client = connector(session)
    with pytest.raises(FedresursPublicError, match="access_limited|HTTP"):
        asyncio.run(client.search(FedresursBiddingsFilters()))
    with pytest.raises(FedresursPublicError, match="access_limited|HTTP"):
        asyncio.run(client.search(FedresursBiddingsFilters()))
    assert len(calls) == 1


@pytest.mark.parametrize("code,expected", [("Finished", "closed"), ("BiddingFail", "failed"), ("BiddingCanceled", "cancelled")])
def test_observed_terminal_lot_statuses_are_not_unknown(code, expected):
    normalized = connector()._normalize(GUID, {"status": {"code": "ApplicationSessionStarted"}}, CARD,
        {**LOT, "status": {"code": code}})
    assert normalized.auction_status == expected
    assert normalized.current_price is None


def test_book_classifier_does_not_make_movable_property_a_building():
    from bankrotai.services.real_estate_filter import is_sale_real_estate_lot

    for description in ("Шкаф управления CUB-1", "Орг.техн. (монитор 2 шт.)", "Состав лота определен в Приложении 1 к Положению"):
        normalized = connector()._normalize(GUID, {}, CARD, {**LOT, "tradeObject": description,
            "classifiers": ["Книги, предметы искусства, издания"]})
        assert not is_sale_real_estate_lot(normalized)


def test_plural_building_classifier_is_normalized_as_property():
    normalized = connector()._normalize(GUID, {}, CARD, {**LOT, "tradeObject": "Состав имущества в приложении",
        "classifiers": ["Здания и сооружения предприятий"]})
    assert normalized.category == "commercial_building"


@pytest.mark.parametrize("description,expected", [
    ("Земельный участок. Адрес г. Ухта, ул. Моторная, д. 8. Справки по телефону 123", "г. Ухта, ул. Моторная, д. 8"),
    ("Квартира, Россия, Республика Адыгея, аул Кошехабль, ул. Кабардинская 9, кв. 9, площадь 52,8. По предварительной записи у организатора торгов.", "Россия, Республика Адыгея, аул Кошехабль, ул. Кабардинская 9, кв. 9"),
    ("Квартира. Республика Карелия, г. Петрозаводск, ул. Ленина, д. 1. Ознакомление по адресу: Москва, ул. Садовая, д. 20", "Республика Карелия, г. Петрозаводск, ул. Ленина, д. 1"),
    ("Земельный участок 06:04:0200003:12. Ознакомление с документами по адресу: Москва, ул. Садовая, д. 20", None),
    ("Земельный участок. По предварительной записи у организатора по адресу: Москва, ул. Садовая, д. 20", None),
    ("Состав имущества в приложении. Республика Марий Эл", None),
    ("Для получения всей информации необходимо направить запрос на адрес эл. почты: test@example.invalid. На земельном участке есть жилой дом.", None),
    ("Дополнительная информация предоставляется в адрес организатора торгов, г. Москва, ул. Садовая, д. 20", None),
    ("Местонахождение документов: г. Вологда, ул. Козленская, д.61, оф. 2. Информация об участии в торгах", None),
    ("Земельный участок 12:15:6801004:4065, адрес, Республика Марий Эл, р-н Волжский, пгт Приволжский, сады Новатор, участок № 64, виды разрешенного использования: садоводство. Осмотр предмета торгов по адресу организатора торгов", "Республика Марий Эл, р-н Волжский, пгт Приволжский, сады Новатор, участок № 64"),
    ("Квартира 10:01:0010101:1, расположенная по адресу: г. Петрозаводск, ул. Розовая, д.27. Обременены залогом (ипотекой) в пользу банка", "г. Петрозаводск, ул. Розовая, д.27"),
    ("Здание 01:02:010101:1 и участок 01:02:010101:2, адрес: Республика Адыгея, г. Майкоп, ул. Ленина, д. 1", None),
    ("Земельный участок, адрес: Российская Федерация, Республика Карелия", None),
    ("Здание магазина, адрес: с. Ельники, ул. Ленина, д. 10; Здание магазина; РМ, с. Чурино; холодильник", None),
])
def test_property_address_excludes_viewing_office(description, expected):
    normalized = connector()._normalize(GUID, {}, CARD, {**LOT, "tradeObject": description})
    assert normalized.address == expected


def test_unknown_auction_type_does_not_claim_current_price():
    row = {**LOT, "status": {"code": "ApplicationSessionStarted"}}
    assert FedresursBiddingsConnector._normalize(GUID, {}, {}, row).current_price is None


def test_explicit_current_price_is_not_replaced_by_initial():
    row = {**LOT, "currentPrice": 420000, "status": {"code": "ApplicationSessionStarted"}}
    lot = FedresursBiddingsConnector._normalize(GUID, {}, {**CARD, "type": {"code": "PublicOffer"}}, row)
    assert lot.start_price == 858600
    assert lot.current_price == 420000
    assert lot.raw_data["current_price_evidence"] == "explicit_lot_field"


@pytest.mark.parametrize(("prefix", "code", "name"), [("81", "59", "Пермский край"), ("95", "81", "Луганская народная Республика")])
def test_persisted_region_uses_cadastral_district_translation(prefix, code, name):
    row = {**LOT, "tradeObject": f"Земельный участок {prefix}:01:0000001:10"}
    lot = FedresursBiddingsConnector._normalize(GUID, {}, CARD, row)
    assert lot.raw_data["region_code"] == code
    assert lot.region_name == name


def test_property_address_region_is_persisted_without_a_cadastral_number():
    row = {**LOT, "tradeObject": "Квартира, Ярославская область, г. Ярославль, ул. Свободы, д. 1. Организатор торгов: Республика Ингушетия"}
    lot = FedresursBiddingsConnector._normalize(GUID, {}, CARD, row)
    assert lot.raw_data["region_code"] == "76"
    assert lot.region_name == "Ярославская область"


def test_http_date_retry_after_reaches_source_backoff_without_truncation():
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime
    from bankrotai.services.source_resilience import classify_source_error

    response = Response({}, 429)
    response.headers = {"Retry-After": format_datetime(datetime.now(timezone.utc) + timedelta(days=14), usegmt=True)}
    session = Session()
    calls = []
    def refused(*args, **kwargs):
        calls.append(1)
        return response
    session.get = refused
    client = connector(session)
    with pytest.raises(FedresursPublicError) as caught:
        client._get("biddings")
    classified = classify_source_error(caught.value)
    assert classified.http_status == 429
    assert 1209595 <= classified.retry_after_seconds <= 1209600
    with pytest.raises(FedresursPublicError):
        client._get("biddings")
    assert len(calls) == 1


@pytest.mark.parametrize("kind", ["PublicOffer", "ClosePublicOffer"])
def test_scheduled_public_offer_does_not_invent_price_or_auction_clock(kind):
    card = dict(CARD, type={"code": kind})
    first = FedresursBiddingsConnector._normalize(GUID, {}, card, LOT)
    assert first.current_price is None and first.auction_at is None
    assert first.application_deadline is not None
    assert first.raw_data["auction_at_applicable"] is False


def test_checked_lifecycle_clocks_respect_offset_and_never_assume_midnight():
    card = dict(CARD, applicationPeriod={
        "startDate": "2027-01-10", "endDate": "2027-01-11T20:59:00Z",
    }, biddingPeriod={"startDate": "2027-01-14 09:00:00+29:00"})
    lot = FedresursBiddingsConnector._normalize(GUID, {}, card, LOT)
    assert lot.application_start_at is None and lot.auction_at is None
    assert lot.application_deadline.isoformat() == "2027-01-11T23:59:00"
    card["applicationPeriod"]["startDate"] = "2027-01-12T00:00:00"
    inverted = FedresursBiddingsConnector._normalize(GUID, {}, card, LOT)
    assert inverted.application_start_at is inverted.application_deadline is None
    assert len(inverted.raw_data["date_conflicts"]) == 2


def test_boolean_price_is_not_a_ruble_and_bad_peer_does_not_stop_national_page():
    with pytest.raises(FedresursPublicError, match="Invalid Fedresurs lot price"):
        FedresursBiddingsConnector._normalize(GUID, {}, CARD, dict(LOT, startPrice=True))
    value = FedresursBiddingsConnector._normalize(GUID, {}, CARD, dict(LOT, currentPrice=True))
    assert value.current_price is None and value.raw_data["current_price_evidence"] == "invalid_lot_field"
    conn = connector(Session(lots=[deepcopy(LOT), dict(LOT, number=2, startPrice=True)]))
    page = asyncio.run(conn.search(FedresursBiddingsFilters(full_catalogue=True)))
    assert {row.external_id for row in page.items} == {f"{GUID}:1", f"{OTHER_GUID}:1"}
    assert page.metadata["quarantine_reasons"] == {"fedresurs_invalid_start_price": 2}
    assert page.metadata["cycle_quarantined_lots"] == 2
    assert page.metadata["archival_enabled"] is False
