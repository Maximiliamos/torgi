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


def test_center_keeps_original_address_without_opening_attachments():
    response = Mock()
    response.json.return_value = {"features": [feature()]}
    with (patch("bankrotai.geo.PHOTON_GEOCODER", base_url="http://photon"),
          patch.object(center, "record_provider_success"), patch.object(center, "require_provider"),
          patch.object(center.requests, "get", return_value=response)):
        result = center.resolve_with_locality(Mock(return_value=None), lot())
    assert result.confidence == "locality" and result.address is None and result.geometry_json is None
    source = lot(raw_data={})
    db = Mock()
    db.scalar.return_value = source
    assert center.can_save_center(db, lot(), result)
    source.raw_data = {"lotAttachments": [{"fileId": "1"}]}
    assert center.can_save_center(db, lot(), result)
    assert db.scalar.call_count == 2
    source.raw_data["raw"] = {"cadastralNumber": "50:12:0011234:98"}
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


@pytest.mark.parametrize("setting", [None, "true", "false"])
def test_automatic_documents_require_explicit_resume(setting):
    from unittest.mock import MagicMock
    from bankrotai.services import lot_location_recovery as recovery

    factory = MagicMock()
    factory.return_value.__enter__.return_value.scalar.return_value = setting
    resolver = recovery.automatic_resolver(factory)
    assert resolver.keywords["docs"] is (recovery.document_inputs if setting == "false" else None)


def test_repeated_street_in_card_still_allows_approximate_marker():
    address = ADDRESS + ", ул. Солнечная, категория земель: Земли населенных пунктов"
    assert center.locator(lot(address=address, title=address, description=address + "."))
    for detail in (", д. 5", ", № 8", ", 16", ", з/у 2", ", ул. Чужая", ", 50:11:1234567:42"):
        assert not center.locator(lot(address=address, description=address + detail))


def test_place_label_inside_same_district_boundary():
    point, boundary = feature(), feature(2)
    point["properties"]["osm_type"] = "N"
    boundary["properties"].update(osm_type="R", extent=[36.28, 56.15, 36.32, 56.12])
    target = center.locator(lot())
    assert center.unique_place([point, boundary], target) == point
    boundary["properties"]["extent"][0] = 36.31
    assert center.unique_place([point, boundary], target) is None


@pytest.mark.parametrize(("address", "expected"), [
    ("р-н Конаковский, с. Бакшеево. Арест: запрет на рег. действия", "бакшеево"),
    ("село Княжьи Горы.Категория земельного участка: земли", "княжьи горы"),
    ("д. Съяново-2 50:32:0030225:10317", "съяново-2"),
    ("д. Новлянка ул. Совхозная", "новлянка"),
    ("г. Мценск, д. 26. Взыскатель: администрация г. Мценска", "мценск"),
])
def test_locality_is_not_legal_or_street_text(address, expected):
    assert center.expected_locality_name(address) == expected
