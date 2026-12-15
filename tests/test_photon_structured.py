from unittest.mock import Mock, patch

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
