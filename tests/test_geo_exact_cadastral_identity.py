"""Provider feature ordering must never substitute for cadastral identity."""
from bankrotai.geo import CadastralGeocoder


def test_pkk_matches_requested_number_not_first_feature():
    geocoder = CadastralGeocoder()
    result = geocoder._parse_pkk_feature({
        "features": [
            {"attrs": {"cn": "76:02:022201:39"}, "center": {"x": 39.2, "y": 57.2}},
            {"attrs": {"cn": "76:02:022201:38"}, "center": {"x": 39.8, "y": 57.6}},
        ]
    }, "76:02:022201:38", "land_plot")
    assert result is not None
    assert result.cadastral_number == "76:02:022201:38"
    assert result.lat == 57.6
    assert result.lon == 39.8


def test_pkk_rejects_nonmatching_feature_instead_of_centroid():
    geocoder = CadastralGeocoder()
    result = geocoder._parse_pkk_feature({
        "features": [
            {"attrs": {"cn": "76:02:022201:39"}, "center": {"x": 39.2, "y": 57.2}}
        ]
    }, "76:02:022201:38", "land_plot")
    assert result is None


def test_nspd_rejects_free_text_match_and_missing_identity():
    geocoder = CadastralGeocoder()
    features = [{
        "properties": {
            "options": {"cad_num": "76:02:022201:39"},
            "description": "Adjacent to plot 76:02:022201:38",
        },
        "geometry": {"type": "Point", "coordinates": [39.2, 57.2]},
    }]
    assert geocoder._pick_nspd_feature(features, "76:02:022201:38") is None
    assert geocoder._pick_nspd_feature([{"properties": {}}], "76:02:022201:38") is None


def test_nspd_chooses_second_matching_structured_feature():
    geocoder = CadastralGeocoder()
    wrong = {"properties": {"options": {"cad_num": "76:02:022201:39"}}}
    expected = {"properties": {"options": {"cad_num": "76:02:022201:38"}}}
    assert geocoder._pick_nspd_feature(
        [wrong, expected], "76:02:022201:38"
    ) is expected


def test_scheduled_resolver_does_not_publish_nspd_address_derived_marker(monkeypatch):
    from bankrotai import geo

    cadastre = "76:02:022201:38"
    response = {
        "data": {"features": [{
            "properties": {"options": {
                "cad_number": cadastre, "geocoderObject": True,
                "readable_address": "Ярославская область, г. Ярославль, ул. Свердлова, д. 5",
            }},
            "geometry": {"type": "Point", "coordinates": [39.8828543, 57.6291139]},
        }]},
    }

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return response

    monkeypatch.setattr(geo, "require_provider", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(geo, "record_provider_success", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(geo, "cadastral_get", lambda *_args, **_kwargs: Response())
    monkeypatch.setattr(geo, "CADASTRAL_GEOCODER", CadastralGeocoder())
    monkeypatch.setattr(geo.IK12_GEOCODER, "search_by_cadastral_number", lambda *_args: None)
    monkeypatch.delenv("GEO_BULK_NSPDMPS_FALLBACK", raising=False)
    address_queries = []
    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "search_by_address",
                        lambda address, **_kwargs: address_queries.append(address))
    observed = geo.resolve_lot_geo(cadastre, None, region_code="76", bulk=True)

    assert observed.lat is observed.lon is None
    assert observed.attempts[0]["reason"] == "approximate_provider_point"
    assert not address_queries  # rejected marker must not feed its address into Photon

    feature = response["data"]["features"][0]
    del feature["properties"]["options"]["geocoderObject"]
    point = geo.resolve_lot_geo(cadastre, None, region_code="76", bulk=True)
    assert point.source == "nspd" and point.confidence == "medium"
    assert point.lat == 57.6291139 and not point.has_boundary

    feature["geometry"] = {"type": "Polygon", "coordinates": [[
        [39.88, 57.62], [39.89, 57.62], [39.89, 57.63],
        [39.88, 57.63], [39.88, 57.62],
    ]]}
    bounded = geo.resolve_lot_geo(cadastre, None, region_code="76", bulk=True)
    assert bounded.source == "nspd" and bounded.confidence == "high" and bounded.has_boundary
