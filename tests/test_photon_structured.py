from unittest.mock import Mock, patch

import pytest

from bankrotai import geo
from bankrotai.services.photon_search import queries, region_bbox


def test_precision_search_preserves_house_and_limits_region():
    items = list(queries("Екатеринбург, ул. Техническая, д. 144", [], "екатеринбург",
                         ("улица", "техническая"), "144", "66"))
    assert [path for path, _ in items] == ["structured", "api"]
    assert items[0][1]["city"] == "екатеринбург"
    assert items[0][1]["housenumber"] == "144"
    assert items[0][1]["bbox"] == region_bbox("66")["bbox"]
    assert items[1][1]["layer"] == "house"
    assert region_bbox(None) == {}


def test_office_contact_is_not_a_building_query():
    assert not list(queries("Адрес организатора, по предварительной записи", ["Клин"],
                            "клин", ("улица", "лесная"), "12", "50"))


def test_wrong_house_suffix_cannot_supply_an_exact_coordinate():
    response = Mock()
    response.json.return_value = {"features": [{"geometry": {"coordinates": [38.1, 50.2]},
        "properties": {"city": "Валуйки", "street": "улица Чапаева", "housenumber": "30В",
                       "state": "Белгородская область"}}]}
    with (patch.object(geo, "require_provider"), patch.object(geo, "record_provider_success"),
          patch.object(geo.requests, "get", return_value=response) as get):
        found = geo.PhotonGeocoder("http://photon").geocode(
            "Белгородская область, г. Валуйки, ул. Чапаева, дом 30")
        assert found is None
        assert get.call_args_list[0].args[0].endswith("/structured")
        assert get.call_count == 2


def test_owner_clause_does_not_override_village_or_enter_photon():
    from bankrotai.services.geo_feature_precision import address_fields, expected_locality_name

    base = "Скопинский район, с. Богослово, ул. Центральная, д. 3"
    text = base + ", с кадастровым номером 62:19:0010401:4; договор с Ивановым Иваном"
    assert expected_locality_name(text) == "богослово"
    assert address_fields(text) == base
    assert address_fields(text + "; ул. Лесная, д. 9") != base


def test_hyphenated_letter_is_not_the_base_building():
    from bankrotai.services.geo_feature_precision import normalize_house, property_number

    number = property_number("с. Маклино, ул. Центральная, д. 77-А. Категория: Здания")
    assert number == normalize_house("77А") == normalize_house("77-А")
    assert number != normalize_house("77")
    assert property_number("дом 7-12") == "7-12"
    assert property_number("дом 7 - земельный участок") == "7"


def test_fractional_number_bypasses_rejected_structured_syntax_but_stays_exact():
    search = list(queries("г. Пушкино, пл. Советская, д. 1/7", [], "пушкино",
                          ("площадь", "советская"), "1/7", "50"))
    assert [route for route, params in search] == ["api", "api"]
    assert all(params["q"].endswith("1/7") for _, params in search)
    assert search[0][1]["layer"] == "house"
    response = Mock()
    response.json.return_value = {"features": [{"geometry": {"coordinates": [37.8, 56.0]},
        "properties": {"city": "Пушкино", "street": "Советская площадь", "housenumber": "7",
                       "state": "Московская область"}}]}
    with (patch.object(geo, "require_provider"), patch.object(geo, "record_provider_success"),
          patch.object(geo.requests, "get", return_value=response) as get):
        assert geo.PhotonGeocoder("http://photon").geocode(
            "Московская область, г. Пушкино, пл. Советская, д. 1/7") is None
        assert get.call_count == 2
        assert get.call_args.args[0].endswith("/api")


@pytest.mark.parametrize("house", ["7-12", "8-144", "30-12"])
def test_digit_hyphen_digit_uses_free_text_and_preserves_entire_number(house):
    search = list(queries(f"г. Мытищи, пл. Советская, д. {house}", [], "мытищи",
                          ("площадь", "советская"), house, "50"))
    assert [route for route, params in search] == ["api", "api"]
    assert all(params["q"].endswith(house) for _, params in search)
    assert all(params["layer"] == "house" for _, params in search)


@pytest.mark.parametrize("house", ["7", "144", "77a"])
def test_ordinary_house_number_still_uses_structured_first(house):
    search = list(queries("Мытищи", [], "мытищи", ("улица", "советская"), house, "50"))
    assert [route for route, _ in search] == ["structured", "api"]


@pytest.mark.parametrize("offered,accepted", [("7", False), ("12", False), ("7-12", True)])
def test_numeric_hyphen_photon_exact_match_required(offered, accepted):
    response = Mock()
    response.json.return_value = {"features": [{"geometry": {"coordinates": [37.8, 56.0]},
        "properties": {"city": "Мытищи", "street": "Советская площадь", "housenumber": offered,
                       "state": "Московская область"}}]}
    with (patch.object(geo, "require_provider"), patch.object(geo, "record_provider_success"),
          patch.object(geo.requests, "get", return_value=response) as get):
        result = geo.PhotonGeocoder("http://photon").geocode(
            "Московская область, г. Мытищи, пл. Советская, д. 7-12")
        assert (result is not None) == accepted
        assert all(call.args[0].endswith("/api") for call in get.call_args_list)
        assert all(call.kwargs["params"]["q"].endswith("7-12") for call in get.call_args_list)


@pytest.mark.parametrize("house", ["1a-2", "1ж-28", "5-ak4"])
def test_retained_hyphen_with_letter_uses_free_text_without_truncation(house):
    search = list(queries("г. Тверь, ул. Дарвина", [], "тверь",
                          ("улица", "дарвина"), house, "69"))
    assert [path for path, _ in search] == ["api", "api"]
    number = house.translate(str.maketrans("abcexkmhopt", "авсехкмнорт"))
    assert all(params["q"].endswith(number) for _, params in search)
    assert all(params["layer"] == "house" for _, params in search)


@pytest.mark.parametrize(("offered", "accepted"), [("2", False), ("1А", False), ("1А-2", True)])
def test_mixed_hyphen_exact_identity_after_avoiding_structured_400(offered, accepted):
    response = Mock()
    response.json.return_value = {"features": [{"geometry": {"coordinates": [85.2, 54.6]},
        "properties": {"city": "Ленинск-Кузнецкий", "street": "улица Ломоносова",
                       "housenumber": offered, "state": "Кемеровская область"}}]}
    with (patch.object(geo, "require_provider"), patch.object(geo, "record_provider_success"),
          patch.object(geo.requests, "get", return_value=response) as get):
        result = geo.PhotonGeocoder("http://photon").geocode(
            "Кемеровская область, г. Ленинск-Кузнецкий, ул. Ломоносова, д. 1А-2")
        assert (result is not None) == accepted
        assert all(call.args[0].endswith("/api") for call in get.call_args_list)
        assert all(call.kwargs["params"]["q"].endswith("1а-2") for call in get.call_args_list)



@pytest.mark.parametrize(("address", "city", "street", "identity", "readable"), [
    ("г. Москва, ул. Скотопрогонная, дом 35, стр. 2", "москва",
     ("улица", "скотопрогонная"), "35c2", "35 строение 2"),
    ("г. Тверь, ул. Дарвина, д. 4, корп.2, квартира № 75", "тверь",
     ("улица", "дарвина"), "4k2", "4 корпус 2"),
    ("г. Тюмень, ул. Республики, дом 204 к 10, кв. 99", "тюмень",
     ("улица", "республики"), "204k10", "204 корпус 10"),
    ("г. Краснодар, ул. Российская, д. 267, корпус № 5", "краснодар",
     ("улица", "российская"), "267k5", "267 корпус 5"),
    ("г. Мурино, пл. Привокзальная, д. 5-А, к.4", "мурино",
     ("площадь", "привокзальная"), "5-ak4", "5-а корпус 4"),
])
def test_readable_compound_queries_preserve_entire_building_identity(address, city, street, identity, readable):
    from bankrotai.services.geo_feature_precision import property_number, normalize_house
    assert property_number(address) == identity
    routes = list(queries(address, [], city, street, identity, None))
    assert [path for path, _ in routes] == ["api", "api"]
    assert routes[0][1]["q"].endswith(readable)
    assert all("квартира" not in params["q"] and ", кв" not in params["q"] for _, params in routes)
    assert normalize_house(readable) == identity


def test_plot_and_literal_suffix_do_not_get_reinterpreted_as_compound_house():
    from bankrotai.services.geo_feature_precision import expanded_house_locator, property_number
    for address in (
        "г. Тверь, ул. Дарвина, земельный участок 4, корп.2",
        "г. Тверь, ул. Дарвина, д. 4А",
        "г. Тверь, ул. Дарвина, д. 4/2",
        "г. Тверь, ул. Дарвина, д. 4, квартира 2",
    ):
        assert expanded_house_locator(address, property_number(address)) is None


@pytest.mark.parametrize(("address", "city", "street", "state", "offered", "accepted"), [
    ("г. Москва, ул. Скотопрогонная, дом 35, стр. 2", "Москва", "Скотопрогонная улица", "Москва", "35с2", True),
    ("г. Москва, ул. Скотопрогонная, дом 35, стр. 2", "Москва", "Скотопрогонная улица", "Москва", "35к2", False),
    ("г. Москва, ул. Скотопрогонная, дом 35, стр. 2", "Москва", "Скотопрогонная улица", "Москва", "35", False),
    ("г. Тверь, ул. Дарвина, д. 4, корп.2, квартира № 75", "Тверь", "улица Дарвина", "Тверская область", "4к2", True),
    ("г. Тверь, ул. Дарвина, д. 4, корп.2, квартира № 75", "Тверь", "улица Дарвина", "Тверская область", "4с2", False),
])
def test_expanded_search_still_requires_exact_locality_street_and_compound(address, city, street, state, offered, accepted):
    response = Mock()
    response.json.return_value = {"features": [{"geometry": {"coordinates": [37.6, 55.7]},
        "properties": {"osm_key": "building", "city": city, "street": street,
                       "housenumber": offered, "state": state}}]}
    with (patch.object(geo, "require_provider"), patch.object(geo, "record_provider_success"),
          patch.object(geo.requests, "get", return_value=response) as get):
        result = geo.PhotonGeocoder("http://photon").geocode(address)
        assert (result is not None) == accepted
        assert all(call.args[0].endswith("/api") for call in get.call_args_list)



@pytest.mark.parametrize(("lot_id", "region_name", "region_code", "accepted"), [
    (1215129, "г. Москва", "77", True),
    (1215130, "г. Москва", "77", True),
    (1215131, "г. Москва", "77", True),
    (1215140, "г. Москва", "77", True),
    (1215993, "г. Санкт-Петербург", "78", False),
    (1233005, None, None, True),
])
def test_six_reduced_source_card_building_queries_keep_region_guard(lot_id, region_name, region_code, accepted):
    # Real source-card building fields, unit omitted. Mock coordinate and
    # provider response are not evidence of a real geocoded point.
    if lot_id == 1233005:
        address = "г. Тверь, ул. Дарвина, д. 4, корп.2"
        matched = "г. Тверь, ул. Дарвина, дом 4, корпус 2, Тверская область"
        lat, lon = 56.85, 35.90
    else:
        address = "г. Москва, ул. Скотопрогонная, дом 35, стр. 2"
        matched = "г. Москва, ул. Скотопрогонная, дом 35, строение 2"
        lat, lon = 55.73, 37.67
    result = geo.CadastralObjectResult(query=address, address=matched, lat=lat, lon=lon,
                                      source="photon", confidence="high")
    valid, _ = geo.validate_geocoding_result(
        result, cadastral_number=None, address=address,
        region_name=region_name, region_code=region_code,
    )
    assert valid == accepted



@pytest.mark.parametrize(("lot_id", "region_name", "region_code", "accepted"), [
    (1215129, "г. Москва", "77", True),
    (1215130, "г. Москва", "77", True),
    (1215131, "г. Москва", "77", True),
    (1215140, "г. Москва", "77", True),
    (1215993, "г. Санкт-Петербург", "78", False),
    (1233005, None, None, True),
])
def test_resolver_round_trip_of_observed_exact_public_building_features(
    monkeypatch, lot_id, region_name, region_code, accepted,
):
    # Reduced public building feature actually observed in local Photon.
    # No private unit or details, no network, no provider health writes.
    if lot_id == 1233005:
        address = "г. Тверь, ул. Дарвина, д. 4, корп.2"
        props = {"city": "Тверь", "street": "улица Дарвина", "housenumber": "4 к2",
                 "state": "Тверская область", "osm_key": "building", "osm_type": "W",
                 "osm_id": 89334051}
        lat, lon = 56.8490357, 35.9030164
    else:
        address = "г. Москва, ул. Скотопрогонная, дом 35, стр. 2"
        props = {"city": "Москва", "street": "Скотопрогонная улица", "housenumber": "35 с2",
                 "state": "Москва", "osm_key": "building", "osm_type": "W",
                 "osm_id": 595114339}
        lat, lon = 55.7263504, 37.7004819
    from bankrotai.services import yandex_geocoder
    monkeypatch.setattr(yandex_geocoder, "try_yandex", lambda **_: None)
    monkeypatch.setenv("GEO_BULK_NSPDMPS_FALLBACK", "false")
    monkeypatch.setattr(geo, "PHOTON_GEOCODER", geo.PhotonGeocoder("http://photon"))
    response = Mock()
    response.json.return_value = {"features": [{"geometry": {"coordinates": [lon, lat]},
                                                "properties": props}]}
    with (patch.object(geo, "require_provider"), patch.object(geo, "record_provider_success"),
          patch.object(geo.requests, "get", return_value=response) as get):
        result = geo.resolve_lot_geo(address=address, region_name=region_name,
                                     region_code=region_code, bulk=True)
        assert bool(result and result.lat is not None and result.lon is not None) == accepted
        if accepted:
            assert (result.lat, result.lon, result.source) == (lat, lon, "photon")
        assert get.call_args_list[0].args[0].endswith("/api")
