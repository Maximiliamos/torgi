from unittest.mock import patch

import pytest

from bankrotai import geo
from bankrotai.services import nspdmps
from bankrotai.services.geo_feature_precision import expected_locality_name

CAD = "60:27:0010323:466"
ADDRESS = "город Псков, улица Советская, дом 29Д, пом. 1.1"
ROW = {"cadnum": CAD, "full_name": ADDRESS, "actual": True, "type": "FLAT"}


def feature(number=CAD, address=ADDRESS):
    return {"properties": {"category": 37163, "categoryName": "Помещения",
                           "options": {"cad_number": number, "readable_address": address,
                                       "parent_cad_number": "60:27:0010323:465"}},
            "geometry": {"type": "Point", "coordinates": [28.33, 57.81]}}


def test_nspd_room_uses_own_number_not_parent():
    room = feature()
    assert geo.pick_nspd_feature([room], CAD) == room
    assert geo.pick_nspd_feature([room], "60:27:0010323:465") is None


def test_select_exact_suggestion_then_confirm_feature():
    bad = {**ROW, "cadnum": "60:27:0010323:467", "full_name": ADDRESS.replace("29Д", "29")}
    with patch.object(nspdmps, "_get", side_effect=[[bad, ROW], [feature()]]) as get:
        result = nspdmps.lookup(None, ADDRESS, "Помещение")
        assert result.source == "nspdmps" and result.cadastral_number == CAD
        assert get.call_args_list[0].args == ("tooltips", {"text": "Псков, Советская улица, 29Д, пом. 1.1"})
        assert get.call_args_list[1].args == ("nspdCadNumData", {"cadNumber": CAD})
        assert result.confidence == "medium" and not result.has_boundary


@pytest.mark.parametrize("rows", [
    [ROW, {**ROW, "cadnum": "60:27:0010323:467"}],
    [{**ROW, "type": "PARCEL"}], [{**ROW, "actual": False}],
    [{**ROW, "full_name": ADDRESS.replace("1.1", "1.2")}],
    [{**ROW, "full_name": ADDRESS.replace("Псков", "Псковский район")}],
])
def test_no_ambiguous_or_unrelated_selection(rows):
    with patch.object(nspdmps, "_get", return_value=rows) as get:
        assert nspdmps.lookup(None, ADDRESS, "") is None
        assert get.call_count == 1


def test_wrong_final_object_never_supplies_coordinates():
    with patch.object(nspdmps, "_get", side_effect=[[ROW], [feature("60:27:0010323:467")]]):
        assert nspdmps.lookup(None, ADDRESS, "") is None


def test_worker_uses_reserve_only_after_primary_miss(monkeypatch):
    monkeypatch.setenv("GEO_BULK_NSPDMPS_FALLBACK", "true")
    with patch.object(geo.CADASTRAL_GEOCODER, "_search_nspd_geoportal", return_value=None), \
            patch.object(nspdmps, "_get", return_value=[feature()]) as get:
        result = geo.resolve_lot_geo(CAD, bulk=True)
        assert result.source == "nspdmps" and result.lat == 57.81
        get.assert_called_once_with("nspdCadNumData", {"cadNumber": CAD})


def test_moscow_is_not_an_apartment_and_pskov_is_not_yuzhny():
    assert "Мос" not in geo.build_geocoding_address_candidates("Москва, ул Тверская, д 13")
    assert expected_locality_name("Псков, Советская улица, 29Д") == "псков"
    bad = {"properties": {"city": "Южный", "street": "Советская улица", "housenumber": "29Д"},
           "geometry": {"type": "Point", "coordinates": [39, 45]}}
    with patch("requests.get") as get:
        get.return_value.json.return_value = {"features": [bad]}
        assert geo.PhotonGeocoder("http://photon:2322").geocode("Псков, Советская улица, 29Д") is None


@pytest.mark.parametrize("missing", [[], {"data": []}])
def test_empty_cadastral_lookup_does_not_block_next_object(monkeypatch, missing):
    from unittest.mock import Mock

    monkeypatch.setattr(nspdmps, "_next", 0)
    response = Mock(status_code=200)
    response.json.side_effect = [missing, missing, missing, {"features": [feature()]}]
    with (patch.object(nspdmps, "require_provider"), patch.object(nspdmps.time, "sleep"),
          patch.object(nspdmps, "cadastral_get", return_value=response),
          patch.object(nspdmps, "record_provider_failure") as failed,
          patch.object(nspdmps, "record_provider_success") as success):
        for _ in range(3):
            assert nspdmps.lookup(CAD, None, "") is None
        assert nspdmps.lookup(CAD, None, "").source == "nspdmps"
        assert success.call_count == 4
        failed.assert_not_called()


def test_malformed_response_still_trips_protocol_guard(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(nspdmps, "_next", 0)
    response = Mock(status_code=200)
    response.json.return_value = [{"unrecognized": True}]
    with (patch.object(nspdmps, "require_provider"),
          patch.object(nspdmps, "cadastral_get", return_value=response),
          patch.object(nspdmps, "record_provider_failure") as failed,
          pytest.raises(nspdmps.GeoProviderUnavailable)):
        nspdmps.lookup(CAD, None, "")
    failed.assert_called_once_with("nspdmps", "provider_protocol")


def test_suggestion_schema_failure_does_not_disable_exact_lookup(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(nspdmps, "_next", 0)
    response = Mock(status_code=200)
    response.json.side_effect = [{"unexpected": True}, {"features": [feature()]}]
    with (patch.object(nspdmps, "require_provider") as gate, patch.object(nspdmps.time, "sleep"),
          patch.object(nspdmps, "cadastral_get", return_value=response),
          patch.object(nspdmps, "record_provider_failure") as failed,
          patch.object(nspdmps, "record_provider_success") as success):
        with pytest.raises(nspdmps.GeoProviderUnavailable) as error:
            nspdmps._get("tooltips", {"text": "example"})
        assert error.value.provider == "nspdmps_tooltips"
        gate.assert_called_with("nspdmps_tooltips", external=True)
        failed.assert_called_once_with("nspdmps_tooltips", "provider_protocol")
        assert nspdmps.lookup(CAD, None, "").source == "nspdmps"
        gate.assert_called_with("nspdmps", external=True)
        success.assert_called_once_with("nspdmps")


def test_apartment_query_keeps_its_label_and_number_without_a_house_only_retry():
    apt = "город Псков, улица Советская, дом 29Д, квартира № 18A"
    with patch.object(nspdmps, "_get", return_value=[]) as get:
        assert nspdmps.lookup(None, apt, "Квартира") is None
        get.assert_called_once_with("tooltips", {"text": "Псков, Советская улица, 29Д, кв. 18А"})


def test_building_query_remains_unchanged():
    address = "город Псков, улица Советская, дом 29Д"
    with patch.object(nspdmps, "_get", return_value=[]) as get:
        assert nspdmps.lookup(None, address, "Здание") is None
        get.assert_called_once_with("tooltips", {"text": "Псков, Советская улица, 29Д"})


@pytest.mark.parametrize("by_cadastral_number", [True, False])
@pytest.mark.parametrize("marker_location,value", [("options", True), ("properties", "true"), ("root", 1)])
def test_address_derived_point_is_not_returned_as_geo_evidence(by_cadastral_number, marker_location, value):
    card = feature()
    sections = {"options": card["properties"]["options"], "properties": card["properties"], "root": card}
    sections[marker_location]["geocoderObject"] = value
    payloads = [[card]] if by_cadastral_number else [[ROW], [card]]
    with patch.object(nspdmps, "_get", side_effect=payloads):
        got = nspdmps.lookup(CAD if by_cadastral_number else None, ADDRESS, "Помещение")
    assert got and got.cadastral_number == CAD
    assert (got.lat, got.lon, got.geometry_json, got.has_boundary) == (None, None, None, False)
    assert got.confidence == "none" and got.error == nspdmps.APPROXIMATE_POINT


def test_scheduled_resolver_does_not_save_marked_point_and_records_reason(monkeypatch):
    monkeypatch.setenv("GEO_BULK_NSPDMPS_FALLBACK", "true")
    card = feature()
    card["properties"]["options"]["geocoderObject"] = True
    with (
        patch.object(geo.CADASTRAL_GEOCODER, "_search_nspd_geoportal", return_value=None),
        patch.object(geo.CADASTRAL_GEOCODER, "search_by_address", return_value=None),
        patch.object(nspdmps, "_get", side_effect=[[ROW], [card]]) as get,
    ):
        result = geo.resolve_lot_geo(address=ADDRESS, title="Помещение", region_code="60", bulk=True)
    assert result and result.lat is None and result.lon is None
    assert result.attempts[-1] == {
        "source": "nspdmps", "valid": False, "reason": nspdmps.APPROXIMATE_POINT,
    }
    assert get.call_args_list[0].args[1]["text"].endswith("пом. 1.1")


def test_exact_registry_polygon_keeps_high_confidence():
    card = feature()
    card["properties"]["category"] = 36368
    card["geometry"] = {"type": "Polygon", "coordinates": [[
        [28.33, 57.81], [28.34, 57.81], [28.34, 57.82], [28.33, 57.82], [28.33, 57.81],
    ]]}
    with patch.object(nspdmps, "_get", return_value=[card]):
        result = nspdmps.lookup(CAD, None, None)
    assert result and result.has_boundary and result.confidence == "high"
    assert 28.33 < result.lon < 28.34 and 57.81 < result.lat < 57.82


@pytest.mark.parametrize("status,payload,shape", [(200, {"private": "secret address"}, "dict"), (200, None, "NoneType"), (400, None, "unread")])
def test_tooltips_protocol_diagnostic_does_not_echo_address_or_body(monkeypatch, status, payload, shape):
    from unittest.mock import Mock
    from requests.exceptions import HTTPError
    monkeypatch.setattr(nspdmps, "_next", 0)
    response = Mock(status_code=status)
    response.json.return_value = payload
    if status == 400:
        response.raise_for_status.side_effect = HTTPError("secret address raw body", response=response)
    with (patch.object(nspdmps, "require_provider"),
          patch.object(nspdmps, "cadastral_get", return_value=response),
          patch.object(nspdmps, "record_provider_failure") as failed,
          patch.object(nspdmps.logger, "warning") as warning):
        with pytest.raises(nspdmps.GeoProviderUnavailable) as error:
            nspdmps._get("tooltips", {"text": "secret address"})
        failed.assert_called_once_with("nspdmps_tooltips", "provider_protocol")
    warning.assert_called_once_with("NSPDMPS tooltips protocol failure: http_status=%s payload_shape=%s", status, shape)
    log_text = warning.call_args.args[0] % warning.call_args.args[1:]
    assert f"http_status={status}" in log_text and f"payload_shape={shape}" in log_text
    assert f"http_status={status}" in str(error.value) and f"payload_shape={shape}" in str(error.value)
    assert "secret address" not in log_text and "secret address" not in str(error.value)
