"""Synthetic exact and rejected parcel evidence; no provider calls."""
import base64
import hashlib
import json
import math

import pytest

from test_cadastral_bundle_audit import A, ADDR1, NOW, POLYGON, audit, receipt
from bankrotai.services.geo_exact_parcel_boundary import exact_parcel_point


def feature(geometry, **options):
    return {"type": "Feature", "properties": {
        "categoryName": "Земельный участок",
        "options": {"cad_num": A, **options},
    }, "geometry": geometry}


@pytest.mark.parametrize("geometry", [
    {"type": "Point", "coordinates": [39.8, 57.6]},
    {"type": "Polygon", "coordinates": [[[39.8, 57.6], [39.81, 57.6], [39.81, 57.61]]]},
    {"type": "Polygon", "coordinates": [[[39.8, 57.6], [39.81, 57.61], [39.81, 57.6],
                                       [39.8, 57.61], [39.8, 57.6]]]},
    {"type": "Polygon", "coordinates": [[[39.8, 57.6], [110.81, 57.6], [39.81, 57.61], [39.8, 57.6]]]},
    {"type": "Polygon", "coordinates": [[[-39.8, 57.6], [-39.81, 57.6], [-39.81, 57.61], [-39.8, 57.6]]]},
])
def test_uncertain_shapes_do_not_create_parcel_points(geometry):
    assert exact_parcel_point(feature(geometry), A, region="76")[0] is None


@pytest.mark.parametrize("options", [
    {"geocoderObject": True}, {"no_coords": True}, {"cadRecordStatus": "Архивный"},
    {"cad_num": "76:23:010101:1002"}, {"cad_number": "76:23:010101:1003"},
])
def test_conflicting_or_unverified_parcel_identity(options):
    assert exact_parcel_point(feature(POLYGON, **options), A, region="76")[0] is None


def test_same_polygon_cadastral_number_and_explicit_crs():
    degrees = POLYGON["coordinates"][0]
    projected = [[6378137 * math.radians(x), 6378137 * math.asinh(math.tan(math.radians(y)))] for x, y in degrees]
    shape = {"type": "Polygon", "coordinates": [projected]}
    assert exact_parcel_point(feature(shape), A, region="76")[0] is None
    shape["crs"] = "EPSG:3857"
    point, _ = exact_parcel_point(feature(shape), A, region="76")
    expected, _ = exact_parcel_point(feature(POLYGON), A, region="76")
    assert point == pytest.approx(expected)
    shape["coordinates"][0][1] = degrees[1]
    assert exact_parcel_point(feature(shape), A, region="76")[0] is None


def test_interior_point_not_in_parcel_hole():
    shape = {"type": "Polygon", "coordinates": [
        POLYGON["coordinates"][0],
        [[39.803, 57.603], [39.807, 57.603], [39.807, 57.607], [39.803, 57.607], [39.803, 57.603]],
    ]}
    point, reason = exact_parcel_point(feature(shape), A, region="76")
    assert reason == "exact_object_geometry" and point is not None
    lat, lon = point
    assert not (39.803 < lon < 39.807 and 57.603 < lat < 57.607)


def test_exact_bundle_rejects_bare_parcel_point_and_quarter_not_approx_success():
    description = f"Земельный участок, кадастровый номер {A}; кадастровый квартал 76:23:010101"
    result = audit(description, {A: receipt(A, "Земельный участок", None,
                                          {"type": "Point", "coordinates": [39.8, 57.6]})})
    assert all(candidate["point"] is None for candidate in result["candidates"])
    assert result["selected_point"] is None


def test_complete_receipt_recovers_no_address_parcel_only_with_geometry():
    description = f"Земельный участок, кадастровый номер {A}"
    proof = receipt(A, "Земельный участок", None)
    payload = json.loads(base64.b64decode(proof["response_base64"]))
    payload["crs"] = "EPSG:4326"
    body = json.dumps(payload).encode()
    proof.update(response_base64=base64.b64encode(body).decode(), response_sha256=hashlib.sha256(body).hexdigest())
    result = audit(description, {A: proof})
    assert result["candidates"][0]["status"] == "usable"
    assert result["candidates"][0]["precision"] == "OBJECT"
    assert result["selected_point"] is None
    assert NOW.tzinfo is not None


def test_missing_k_number_garden_address_does_not_borrow_parcel():
    result = audit(f"Земельный участок, адрес объекта: {ADDR1}, СНТ Тест", {A: receipt(A, "Земельный участок", ADDR1)})
    assert all(candidate["point"] is None for candidate in result["candidates"])
