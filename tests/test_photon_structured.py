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
