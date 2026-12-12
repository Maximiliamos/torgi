from unittest.mock import Mock

import pytest

from bankrotai import geo


QUERY = "г. Ярославль, ул. Свободы, д. 12"
LABEL = "12, улица Свободы, Ярославль, Ярославская область, Россия"


def _match(monkeypatch, *items):
    response = Mock()
    response.json.return_value = list(items)
    monkeypatch.setattr(geo, "require_provider", Mock())
    monkeypatch.setattr(geo, "record_provider_success", Mock())
    monkeypatch.setattr(geo, "NOMINATIM_GEOCODER", geo.NominatimGeocoder())
    monkeypatch.setattr(geo, "NOMINATIM_MIN_REQUEST_INTERVAL", 0)
    monkeypatch.setattr(geo.PHOTON_GEOCODER, "geocode", lambda _: None)
    monkeypatch.setattr(geo.requests, "get", lambda *args, **kwargs: response)
    monkeypatch.setattr(geo, "build_geocoding_address_candidates", lambda _: [QUERY])
    return geo.CadastralGeocoder().search_by_address(QUERY)


def _item(label, number, road="улица Свободы", *, lat=57.626, importance=0.1):
    return {
        "display_name": label,
        "address": {"house_number": number, "road": road},
        "lat": lat,
        "lon": 39.88,
        "importance": importance,
    }


def test_nominatim_ranks_verified_house_before_popular_neighbor(monkeypatch):
    wrong = _item(LABEL.replace("12", "13"), "13", lat=57.63, importance=0.9)
    result = _match(monkeypatch, wrong, _item(LABEL, "12"))
    assert result.lat == 57.626
    assert result.address == LABEL
    assert result.query == QUERY
    assert result.info["Найденный адрес"] == LABEL
    assert geo.validate_geocoding_result(
        result, cadastral_number=None, address=QUERY, region_name="Ярославская область", region_code="76"
    ) == (True, "validated")


@pytest.mark.parametrize("item", [
    _item("", "12"),
    _item(LABEL, None),
    _item(LABEL, "12к2"),
    _item(LABEL, "12", "улица Мира"),
    _item(LABEL.replace("12", "13"), "12"),
    _item(LABEL.replace("Ярославль", "Рыбинск"), "12"),
    _item("улица Свободы, Ярославль, Ярославская область", None),
])
def test_nominatim_rejects_missing_or_conflicting_address_evidence(monkeypatch, item):
    result = _match(monkeypatch, item)
    assert result.lat is None and result.lon is None


def test_provider_without_observed_address_cannot_validate_against_query(monkeypatch):
    monkeypatch.setattr(geo.PHOTON_GEOCODER, "geocode", lambda _: {
        "centroid_lat": 57.626, "centroid_lon": 39.88, "geo_confidence": "high",
    })
    result = geo.CadastralGeocoder().search_by_address(QUERY)
    assert result.address is None
    assert geo.validate_geocoding_result(
        result, cadastral_number=None, address=QUERY, region_name="Ярославская область", region_code="76"
    )[0] is False
