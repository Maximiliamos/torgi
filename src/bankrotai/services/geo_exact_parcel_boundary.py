"""Offline parcel-boundary proof. Inputs are already SHA-verified native feature receipts."""
from __future__ import annotations

import math
import re
from typing import Any

from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason
from bankrotai.regions import region_code_from_cadastral_number
from bankrotai.services.geo_cadastral_properties import CADASTRAL_RE
from bankrotai.services.geo_geometry import centroid_from_geometry, web_mercator_to_wgs84

_MAX_VERTICES = 1024
_ID_KEYS = ("cad_num", "cad_number", "cadnum", "cadNum", "cadastralNumber", "cadastral_number", "cn")


def _crs(value: Any) -> int | None:
    if isinstance(value, dict):
        if value.get("type") != "name":
            return None
        value = (value.get("properties") or {}).get("name") if isinstance(value.get("properties"), dict) else None
    if isinstance(value, int):
        return value if value in (4326, 3857) else None
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(?:EPSG:|urn:ogc:def:crs:EPSG::)(4326|3857)", value, re.I)
    return int(match[1]) if match else 4326 if value in ("OGC:CRS84", "urn:ogc:def:crs:OGC:1.3:CRS84") else None


def _orientation(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _touch(a, b, c, d):
    def on(x, y, z):
        return (min(x[0], y[0]) <= z[0] <= max(x[0], y[0])
                and min(x[1], y[1]) <= z[1] <= max(x[1], y[1]))
    ab, ac = _orientation(a, b, c), _orientation(a, b, d)
    ca, cb = _orientation(c, d, a), _orientation(c, d, b)
    return ((ab > 0) != (ac > 0) and (ca > 0) != (cb > 0)
            or ab == 0 and on(a, b, c) or ac == 0 and on(a, b, d)
            or ca == 0 and on(c, d, a) or cb == 0 and on(c, d, b))


def _inside(point, ring):
    x, y = point
    return sum((a[1] > y) != (b[1] > y) and x < a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1])
               for a, b in zip(ring, ring[1:])) % 2 == 1


def _cross_ring(first, second):
    return any(_touch(a, b, c, d) for a, b in zip(first, first[1:]) for c, d in zip(second, second[1:]))


def _valid_ring(ring):
    if len(ring) < 4 or ring[0] != ring[-1] or len(set(ring[:-1])) != len(ring) - 1:
        return False
    # No antimeridian-spanning edge in one ring. A split multipolygon may
    # legitimately have separate polygons either side of the meridian.
    edges = list(zip(ring, ring[1:]))
    if any(abs(a[0] - b[0]) > 180 for a, b in edges):
        return False
    for i, (a, b) in enumerate(edges):
        for j in range(i + 2, len(edges)):
            if i == 0 and j == len(edges) - 1:
                continue
            if _touch(a, b, *edges[j]):
                return False
    return True


def exact_parcel_point(feature: dict, number: str, *, region: str) -> tuple[tuple[float, float] | None, str]:
    """Only individual cadastral parcel boundaries qualify as OBJECT precision.

    A missing CRS uses GeoJSON's degree-coordinate convention strictly; no
    per-vertex fallback guessing. Explicit projected CRS applies uniformly.
    Source role, exact publication, timestamp and digest are caller gates.
    """
    if not isinstance(number, str) or not CADASTRAL_RE.fullmatch(number) or region_code_from_cadastral_number(number) != region:
        return None, "parcel_identity_or_region_unverified"
    props = feature.get("properties")
    geometry = feature.get("geometry")
    if not isinstance(props, dict) or not isinstance(geometry, dict):
        return None, "parcel_boundary_unverified"
    options = props.get("options")
    options = options if isinstance(options, dict) else {}
    raw = (feature, props, options)
    ids = {str(obj[key]).replace(" ", "") for obj in (props, options) for key in _ID_KEYS if obj.get(key)}
    if ids != {number}:
        return None, "parcel_identity_or_region_unverified"
    if any(str(obj.get(key, "")).strip().casefold() in {"true", "1", "да"} for obj in raw
           for key in ("geocoderObject", "no_coords")):
        return None, "parcel_boundary_unverified"
    if any(re.search(r"архив|аннулир|снят|historical|archived|cancelled", str(obj.get(key, "")), re.I)
           for obj in raw for key in ("status", "state", "cadRecordStatus", "cad_record_status", "readableStatus")):
        return None, "parcel_historical_object"
    kind = geometry.get("type")
    if kind not in {"Polygon", "MultiPolygon"}:
        return None, "parcel_boundary_unverified"
    declarations = [obj["crs"] for obj in (feature, geometry) if "crs" in obj]
    declarations.extend(feature.get("_bundle_crs_declarations", []))
    crs_values = {_crs(value) for value in declarations}
    if None in crs_values or len(crs_values) > 1:
        return None, "parcel_crs_unverified"
    crs = next(iter(crs_values), 4326)
    try:
        polygons = [geometry["coordinates"]] if kind == "Polygon" else geometry["coordinates"]
        if not isinstance(polygons, list) or not polygons:
            return None, "parcel_geometry_invalid"
        converted: list[list[list[tuple[float, float]]]] = []
        count = 0
        for polygon in polygons:
            if not isinstance(polygon, list) or not polygon:
                return None, "parcel_geometry_invalid"
            rings: list[list[tuple[float, float]]] = []
            for positions in polygon:
                if not isinstance(positions, list):
                    return None, "parcel_geometry_invalid"
                count += len(positions)
                if count > _MAX_VERTICES:
                    return None, "parcel_boundary_budget_exceeded"
                ring: list[tuple[float, float]] = []
                for pos in positions:
                    if not isinstance(pos, list) or len(pos) != 2 or not all(
                            type(value) in (int, float) and math.isfinite(value) for value in pos):
                        return None, "parcel_geometry_invalid"
                    x, y = pos
                    if crs == 3857:
                        if abs(x) > 20037508.35 or abs(y) > 20037508.35:
                            return None, "parcel_crs_unverified"
                        x, y = web_mercator_to_wgs84(x, y)
                    if not (-180 <= x <= 180 and -90 <= y <= 90):
                        return None, "parcel_crs_unverified"
                    if coordinate_region_sanity_rejection_reason(y, x, region):
                        return None, "parcel_region_bounds_mismatch"
                    ring.append((x, y))
                if not _valid_ring(ring):
                    return None, "parcel_geometry_invalid"
                if rings and (not _inside(ring[0], rings[0]) or any(_cross_ring(ring, previous)
                             for previous in rings) or any(_inside(ring[0], previous)
                             or _inside(previous[0], ring) for previous in rings[1:])):
                    return None, "parcel_geometry_invalid"
                rings.append(ring)
            if any(_cross_ring(rings[0], old[0]) or _inside(rings[0][0], old[0]) or _inside(old[0][0], rings[0])
                   for old in converted):
                return None, "parcel_geometry_invalid"
            converted.append(rings)
        lat, lon = centroid_from_geometry({"type": "MultiPolygon",
                                            "coordinates": converted})
        if lat is None or lon is None or not any(_inside((lon, lat), rings[0]) and not any(
                _inside((lon, lat), hole) for hole in rings[1:]) for rings in converted):
            return None, "parcel_geometry_invalid"
        return (lat, lon), "exact_object_geometry"
    except (KeyError, TypeError, ValueError, OverflowError, IndexError):
        return None, "parcel_geometry_invalid"
