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
        assert get.call_args_list[1].args == ("nspdCadNumData", {"cadNumber": CAD})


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
