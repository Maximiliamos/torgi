from __future__ import annotations

from dataclasses import replace
import io
import json
from unittest.mock import MagicMock, Mock

import pytest
import requests

from bankrotai import geo
from bankrotai.services import reestr54_geocoder as provider
from bankrotai.services.geo_resilience import GeoProviderUnavailable
from bankrotai.services.geo_save_guard import final_geo_result_allowed

CAD = "76:20:060302:19"
BUILDING = "76:20:060302:39"
ADDRESS = "Ярославская область, г. Рыбинск, ул. Баженова, д. 7б"
SQUARE = [
    [4320000, 7980000], [4320200, 7980000], [4320200, 7980200],
    [4320000, 7980200], [4320000, 7980000],
]


def feature(cad=CAD, *, category=36368, geometry=None, **options):
    return {"id": 77, "properties": {"category": category, "options": {
        "cad_num": cad, "status": "Ранее учтённый", "readable_address": ADDRESS, **options,
    }}, "geometry": geometry if geometry is not None else {"type": "Polygon", "coordinates": [SQUARE]}}


def payload(*features):
    return {"kind": "feature", "features": list(features)}


def response(code, *, body=None, headers=None):
    res = requests.Response()
    res.status_code = code
    res.headers.update(headers or {"Content-Type": "application/json"})
    res.raw = io.BytesIO(body if body is not None else json.dumps(payload(feature())).encode())
    return res


def stub_runtime(monkeypatch, *, enabled=True, bulk=True):
    settings = replace(geo.get_settings(), geo_reestr54_enabled=enabled, geo_bulk_reestr54_fallback=bulk)
    monkeypatch.setattr(provider, "get_settings", lambda: settings)
    monkeypatch.setattr(provider, "require_provider", Mock())
    monkeypatch.setattr(provider, "record_provider_success", Mock())
    monkeypatch.setattr(provider, "record_provider_failure", Mock())
    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "_search_nspd_geoportal", Mock(return_value=None))
    monkeypatch.setattr(geo.IK12_GEOCODER, "search_by_cadastral_number", Mock(return_value=None))
    monkeypatch.setattr(geo.PHOTON_GEOCODER, "geocode", Mock(return_value=None))
    monkeypatch.setattr(geo.NOMINATIM_GEOCODER, "geocode", Mock(return_value=None))


def test_exact_polygon_converted_to_lon_lat_and_coordinate_inside():
    hole = [
        [4320040, 7980040], [4320160, 7980040], [4320160, 7980160],
        [4320040, 7980160], [4320040, 7980040],
    ]
    got = provider.parse_exact_response(CAD, payload(feature(
        geometry={"type": "Polygon", "coordinates": [SQUARE, hole]}, cad_number=CAD)))
    assert got and got.lat and got.lon and got.geometry_json and got.has_boundary
    assert (got.cadastral_number, got.source, got.confidence) == (CAD, "reestr54", "medium")
    lon_min, lat_min = got.geometry_json["coordinates"][0][0]
    lon_max, lat_max = got.geometry_json["coordinates"][0][2]
    hole_left, hole_down = got.geometry_json["coordinates"][1][0]
    hole_right, hole_up = got.geometry_json["coordinates"][1][2]
    assert 58 < lat_min < got.lat < lat_max < 59
    assert 38 < lon_min < got.lon < lon_max < 39
    assert not (hole_left < got.lon < hole_right and hole_down < got.lat < hole_up)


@pytest.mark.parametrize("feat, reason", [
    (feature(BUILDING, category=36369, geometry={"type": "Point", "coordinates": SQUARE[0]},
             geocoderObject=True), "provider_point_not_boundary"),
    (feature(BUILDING, category=37163), "unsupported_object_type"),
    (feature(BUILDING, category=36369, removed_GCU=True), "unverified_active_status"),
    (feature(BUILDING, category=36369, cancel_date="2026-01-03"), "unverified_active_status"),
    (feature(BUILDING, category=36369, common_data_status="Снят с учета"), "unverified_active_status"),
    (feature(BUILDING, category=36369, geometry={"type": "Point", "coordinates": SQUARE[0]}),
     "no_verified_boundary"),
    (feature(BUILDING, category=36369, geometry={"type": "Polygon", "coordinates": [SQUARE[:-1]]}),
     "no_verified_boundary"),
    (feature(BUILDING, category=36369, geometry={"type": "Polygon", "coordinates": [[
        [39.0, 57.0], [39.1, 57.0], [39.1, 57.1], [39.0, 57.0],
    ]]}), "no_verified_boundary"),
])
def test_non_authoritative_shapes_and_statuses_never_get_a_pin(feat, reason):
    result = provider.parse_exact_response(BUILDING, payload(feat))
    assert result and result.error == reason
    assert result.lat is None and result.lon is None and not result.has_boundary


@pytest.mark.parametrize("data", [
    payload(feature(BUILDING)),
    payload(feature(cad_number=BUILDING)),
    payload(feature(), feature()),
    payload({"geometry": {"type": "Polygon"}}),
    {"kind": "error", "features": []},
    {"kind": "not_found", "features": [feature()]},
])
def test_ambiguous_mismatched_and_unknown_responses_fail_closed(data):
    with pytest.raises(ValueError):
        provider.parse_exact_response(CAD, data)


def test_confirmed_empty_search_is_not_a_transport_failure():
    assert provider.parse_exact_response(CAD, {"kind": "not_found", "features": []}) is None


def test_transport_one_public_lookup_no_redirect_and_budget_blocks_repeat(monkeypatch):
    stub_runtime(monkeypatch)
    redis = MagicMock()
    redis.__enter__.return_value = redis
    redis.set.side_effect = (True, None)
    post = Mock(return_value=response(200))
    geocoder = provider.Reestr54Geocoder(post=post, redis_factory=lambda: redis)
    assert geocoder.search(CAD)
    with pytest.raises(provider.Reestr54Deferred, match="shared_budget"):
        geocoder.search(CAD)
    assert geocoder.search("99:35:101475:10") is None
    post.assert_called_once()
    assert post.call_args.args == (provider.SEARCH_URL,)
    assert post.call_args.kwargs["json"] == {"query": CAD, "zoom": 12}
    assert not post.call_args.kwargs["allow_redirects"]
    assert redis.set.call_args.kwargs == {"nx": True, "ex": 60}


@pytest.mark.parametrize("code, cooldown", [(429, 1200), (403, 86_400), (503, 1200)])
def test_retry_after_and_access_denials_hold_the_shared_slot(monkeypatch, code, cooldown):
    stub_runtime(monkeypatch)
    redis = MagicMock()
    redis.__enter__.return_value = redis
    post = Mock(return_value=response(code, headers={"Retry-After": "1200"}))
    geocoder = provider.Reestr54Geocoder(post=post, redis_factory=lambda: redis)
    with pytest.raises(GeoProviderUnavailable):
        geocoder.search(CAD)
    post.assert_called_once()
    assert redis.set.call_args.args[-1] == "provider_hold"
    assert redis.set.call_args.kwargs["ex"] == cooldown


def test_redis_failure_does_not_send_requests(monkeypatch):
    stub_runtime(monkeypatch)
    redis_factory = Mock(side_effect=provider.RedisError("down"))
    post = Mock()
    with pytest.raises(provider.Reestr54Deferred, match="shared_budget_unavailable"):
        provider.Reestr54Geocoder(post=post, redis_factory=redis_factory).search(CAD)
    post.assert_not_called()


@pytest.mark.parametrize("code, body, content_type", [
    (302, b"", "application/json"), (200, b"<html>not JSON</html>", "text/html"),
    pytest.param(200, b"x" * (512 * 1024 + 1), "application/json", id="oversized-json"),
])
def test_refuse_redirect_html_and_oversized_body(monkeypatch, code, body, content_type):
    stub_runtime(monkeypatch)
    redis = MagicMock()
    redis.__enter__.return_value = redis
    post = Mock(return_value=response(code, body=body, headers={"Content-Type": content_type}))
    with pytest.raises(GeoProviderUnavailable, match="provider_protocol"):
        provider.Reestr54Geocoder(post=post, redis_factory=lambda: redis).search(CAD)
    post.assert_called_once()


def test_worker_resolves_verified_boundary_but_keeps_existing_coordinates(monkeypatch):
    from bankrotai.db import ProcessedLot
    stub_runtime(monkeypatch)
    monkeypatch.setattr(provider._GEOCODER, "search", Mock(return_value=provider.parse_exact_response(CAD, payload(feature()))))
    result = geo.resolve_lot_geo(CAD, ADDRESS, bulk=True, region_code="76")
    assert result and result.source == provider.SOURCE
    assert result.attempts[-1]["valid"]
    lot = ProcessedLot(cadastral_number=CAD, address=ADDRESS, region_code="76")
    assert final_geo_result_allowed(lot, result)
    lot.current_geo_lat, lot.current_geo_lon = (58.04, 38.83)
    assert not final_geo_result_allowed(lot, result)


@pytest.mark.parametrize("enabled, bulk_enabled", [(False, False), (False, True), (True, False)])
def test_bulk_needs_explicit_flags_and_exact_lot_identity(monkeypatch, enabled, bulk_enabled):
    stub_runtime(monkeypatch, enabled=enabled, bulk=bulk_enabled)
    lookup = Mock()
    monkeypatch.setattr(provider._GEOCODER, "search", lookup)
    geo.resolve_lot_geo(CAD, ADDRESS, bulk=True, region_code="76")
    lookup.assert_not_called()


def test_earlier_exact_source_remains_preferred_and_ambiguous_input_never_leaves_worker(monkeypatch):
    stub_runtime(monkeypatch)
    prior = provider.parse_exact_response(CAD, payload(feature()))
    assert prior
    prior.source = "nspd"
    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "_search_nspd_geoportal", Mock(return_value=prior))
    lookup = Mock()
    monkeypatch.setattr(provider._GEOCODER, "search", lookup)
    assert geo.resolve_lot_geo(CAD, ADDRESS, bulk=True) is prior
    assert geo.resolve_lot_geo(CAD, ADDRESS, cadastral_numbers=[BUILDING], bulk=True).error
    lookup.assert_not_called()


def test_provider_boundary_does_not_override_a_conflicting_street_number(monkeypatch):
    stub_runtime(monkeypatch)
    monkeypatch.setattr(provider._GEOCODER, "search", Mock(
        return_value=provider.parse_exact_response(CAD, payload(feature()))))
    result = geo.resolve_lot_geo(CAD, ADDRESS.replace("7б", "8"), bulk=True, region_code="76")
    assert result and result.lat is None
    assert any(step.get("reason") == "exact_address_conflict" for step in result.attempts)


def test_provider_budget_does_not_convert_a_local_miss_into_an_operational_failure(monkeypatch):
    stub_runtime(monkeypatch)
    monkeypatch.setattr(provider._GEOCODER, "search", Mock(
        side_effect=provider.Reestr54Deferred("shared_budget_or_provider_hold")))
    result = geo.resolve_lot_geo(CAD, ADDRESS, bulk=True, region_code="76")
    assert result and result.lat is None
    stages = [step for step in result.attempts if step.get("source") == provider.SOURCE]
    assert stages == [{"source": provider.SOURCE, "valid": False, "reason": "shared_budget_or_provider_hold"}]


def _projected_ring(lat, lon):
    import math
    def to_mercator(a,b):
        return [6378137.0*math.radians(b), 6378137.0*math.asinh(math.tan(math.radians(a)))]
    return [to_mercator(lat+a,lon+b) for a,b in (
        (0,0),(0,0.001),(0.001,0.001),(0.001,0),(0,0),
    )]


@pytest.mark.parametrize("cad,lat,lon,address", [
    ("39:15:130826:130", 54.706, 20.513, "Калининградская область, г. Калининград"),
    ("16:50:320201:503", 55.790, 49.207, "Республика Татарстан, г. Казань"),
    ("66:41:0510069:2231", 56.783, 60.690, "Свердловская область, г. Екатеринбург"),
    ("54:35:101475:10", 55.031, 82.920, "Новосибирская область, г. Новосибирск"),
    ("25:28:010044:1097", 43.121, 131.950, "Приморский край, г. Владивосток"),
    ("87:06:010101:1", 66.051, -169.667, "Чукотский автономный округ"),
])
def test_nationwide_region_validation_and_worker_fallback(monkeypatch, cad, lat, lon, address):
    stub_runtime(monkeypatch)
    feat = feature(cad, geometry={"type":"Polygon", "coordinates":[_projected_ring(lat,lon)]})
    feat["properties"]["options"]["readable_address"] = address
    exact = provider.parse_exact_response(cad, payload(feat))
    assert exact and exact.lat == pytest.approx(lat+0.0005) and exact.lon == pytest.approx(lon+0.0005)
    monkeypatch.setattr(provider._GEOCODER, "search", Mock(return_value=exact))
    got = geo.resolve_lot_geo(cad, address, bulk=True)
    assert got and got.source == provider.SOURCE
    assert got.lat == pytest.approx(lat+0.0005)
    provider._GEOCODER.search.assert_called_once_with(cad)


def test_matching_cadastral_number_does_not_make_another_regions_polygon_valid():
    cad = "25:28:010044:1097"
    result = provider.parse_exact_response(cad, payload(feature(cad)))
    assert result and result.lat is None and not result.has_boundary


def test_split_multipolygon_at_date_line_retains_a_point_in_chukotka():
    cad = "87:06:010101:1"
    west = _projected_ring(66.0,-179.998)
    east = _projected_ring(66.0,179.997)
    feat = feature(cad, geometry={"type":"MultiPolygon", "coordinates":[[west],[east]]})
    feat["properties"]["options"]["readable_address"] = "Чукотский автономный округ"
    result = provider.parse_exact_response(cad,payload(feat))
    assert result and result.lon and abs(result.lon)>179.99 and result.has_boundary
