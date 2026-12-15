from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests

from bankrotai.services import geo_locality as center, nspdmps

ADDRESS = "Московская область, Волоколамский м.о., д. Батурово"


def lot(**kwargs):
    return SimpleNamespace(**dict(dict(address=ADDRESS, region_code="50", region_name="Московская область",
        cadastral_number=None, cadastral_numbers=[], title="Земельный участок", description="",
        id=1, external_id="lot", source_system="test", current_geo_lat=None, current_geo_lon=None), **kwargs))


def feature(number=1, county="Волоколамский муниципальный округ"):
    return {"properties": {"osm_id": number, "osm_key": "place", "osm_value": "hamlet", "name": "Батурово",
                           "state": "Московская область", "county": county, "countrycode": "RU"},
            "geometry": {"type": "Point", "coordinates": [36.3, 56.13]}}


@pytest.mark.parametrize("values", [
    {"address": "Московская область, Волоколамский округ"},
    {"address": ADDRESS + ", ул. Лесная, д. 5"}, {"title": "дом № 16"},
    {"description": "50:12:0011234:98"}, {"cadastral_numbers": ["50:12:0011234:98"]},
    {"cadastral_number": "50:12:0011234:98"}, {"region_code": "67"},
])
def test_do_not_substitute_center(values):
    assert center.locator(lot(**values)) is None


def test_require_unique_settlement_in_region_and_district():
    target = center.locator(lot())
    assert target
    assert center.unique_place([feature(), feature(2, "Рузский округ")], target) == feature()
    assert not center.unique_place([feature(), feature(2)], target)
    assert not center.unique_place([feature(2, "Рузский округ")], target)


def test_center_keeps_original_address_and_blocks_unread_attachments():
    response = Mock()
    response.json.return_value = {"features": [feature()]}
    with (patch("bankrotai.geo.PHOTON_GEOCODER", base_url="http://photon"),
          patch.object(center, "record_provider_success"), patch.object(center, "require_provider"),
          patch.object(center.requests, "get", return_value=response)):
        result = center.resolve_with_locality(Mock(return_value=None), lot())
    assert result.confidence == "locality" and result.address is None and result.geometry_json is None
    source = lot(raw_data={})
    db = Mock()
    db.scalar.side_effect = [source, None, source, 42, source]
    assert center.can_save_center(db, lot(), result)
    assert not center.can_save_center(db, lot(), result)
    source.raw_data = {"lotAttachments": [{"fileId": "1"}]}
    assert not center.can_save_center(db, lot(), result)
    assert not center.can_save_center(db, lot(current_geo_lat=56.4), result)


def test_dns_retry_is_bounded(monkeypatch):
    monkeypatch.setattr(nspdmps, "_next", 0)
    with (patch.object(nspdmps, "require_provider"), patch.object(nspdmps.time, "sleep"),
          patch.object(nspdmps, "record_provider_failure"),
          patch.object(nspdmps.requests, "get", side_effect=requests.ConnectionError("getaddrinfo")) as get):
        with pytest.raises(nspdmps.GeoProviderUnavailable):
            nspdmps._get("tooltips", {})
        assert get.call_count == 2
