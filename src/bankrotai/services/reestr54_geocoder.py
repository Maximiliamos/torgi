"""Opt-in cadastral fallback for the publicly visible Reestr54 map search.

The browser endpoint is not a documented integration API. Activation is an
operator decision after agreeing the terms/allowance; never send addresses,
account credentials, CAPTCHA solutions, or paid-service requests.
"""
from __future__ import annotations

import json
import math
import re
import time
from typing import TYPE_CHECKING, Any, Callable

import requests
from redis import Redis
from redis.exceptions import RedisError

from bankrotai.core import get_settings
from bankrotai.region_sanity import REGION_SANITY_ENVELOPES
from bankrotai.regions import region_code_from_cadastral_number
from bankrotai.services.fedresurs_request_budget import retry_after_seconds
from bankrotai.services.geo_cadastral_properties import CADASTRAL_RE
from bankrotai.services.geo_geometry import centroid_from_geometry, web_mercator_to_wgs84
from bankrotai.services.geo_resilience import (
    GeoProviderUnavailable, classify_transport_exception, record_provider_failure,
    record_provider_success, require_provider,
)

if TYPE_CHECKING:
    from bankrotai.geo import CadastralObjectResult

SOURCE = "reestr54"
SEARCH_URL = "https://kk.reestr54.ru/api/search"
_REQUEST_SLOT = "bankrotai:geo:reestr54:slot:v1"
_PILOT_INTERVAL_SECONDS = 60
_MAX_BODY = 512 * 1024
_MAX_VERTICES = 5000
_MERCATOR_LIMIT = 20_037_509
_TYPES = {36368: "land_plot", 36369: "building"}
_LIVE_STATUSES = {"ранее учтенный", "учтенный", "актуальный", "актуальные", "внесенный"}


class Reestr54Deferred(RuntimeError):
    """The optional provider was not called; this is not a network failure."""


def _text(value: object, limit: int = 480) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value if value and len(value) <= limit else None


def _cadastre(value: object) -> str | None:
    return re.sub(r"\s+", "", value) if isinstance(value, str) else None


def _cadastral_region(number: str) -> str | None:
    if not number.isascii() or len(number) > 32 or not CADASTRAL_RE.fullmatch(number):
        return None
    code = region_code_from_cadastral_number(number)
    return code if code in REGION_SANITY_ENVELOPES else None


def _boundary(geometry: object, region: str) -> dict | None:
    if not isinstance(geometry, dict) or geometry.get("type") not in ("Polygon", "MultiPolygon"):
        return None
    coordinates = geometry.get("coordinates")
    polygons = [coordinates] if geometry["type"] == "Polygon" else coordinates
    if not isinstance(polygons, list) or not polygons or len(polygons) > 32:
        return None
    vertex_count = 0
    envelope = REGION_SANITY_ENVELOPES[region]
    converted: list[list[list[list[float]]]] = []
    for polygon in polygons:
        if not isinstance(polygon, list) or not polygon or len(polygon) > 64:
            return None
        new_polygon: list[list[list[float]]] = []
        for ring in polygon:
            if (not isinstance(ring, list) or len(ring) < 4 or ring[0] != ring[-1]
                    or vertex_count + len(ring) > _MAX_VERTICES):
                return None
            new_ring: list[list[float]] = []
            for vertex in ring:
                if not isinstance(vertex, list) or len(vertex) != 2 or not all(
                    type(item) in (float, int) and 180 < abs(item) <= _MERCATOR_LIMIT for item in vertex
                ):
                    return None
                x, y = vertex
                lon, lat = web_mercator_to_wgs84(x, y)
                if not envelope.contains(lat, lon):
                    return None
                new_ring.append([lon, lat])
            # An unsplit ring that jumps at the antimeridian cannot be fed
            # directly to the point-in-polygon calculation. Split polygons
            # on either side of the date line remain supported.
            longitudes = [point[0] for point in new_ring]
            if max(longitudes) - min(longitudes) > 180:
                return None
            vertex_count += len(new_ring)
            new_polygon.append(new_ring)
        converted.append(new_polygon)
    return {"type": geometry["type"], "coordinates": converted[0] if geometry["type"] == "Polygon" else converted}


def _status(value: object) -> str | None:
    status = _text(value, 80)
    return status.casefold().replace("ё", "е") if status else None


def parse_exact_response(cadastral_number: str, payload: Any) -> CadastralObjectResult | None:
    from bankrotai.geo import CadastralObjectResult, validate_geocoding_result

    region = _cadastral_region(cadastral_number)
    if region is None:
        raise ValueError("invalid or unsupported cadastral district")
    if not isinstance(payload, dict) or payload.get("kind") not in ("not_found", "feature", "features"):
        raise ValueError("unexpected Reestr54 search response")
    features = payload.get("features")
    if payload["kind"] == "not_found":
        if features not in (None, []):
            raise ValueError("Reestr54 not-found response includes features")
        return None
    if not isinstance(features, list) or not 1 <= len(features) <= 32:
        raise ValueError("unexpected Reestr54 feature list")

    matches: list[tuple[dict, dict, dict]] = []
    for feature in features:
        props = feature.get("properties") if isinstance(feature, dict) else None
        options = props.get("options") if isinstance(props, dict) else None
        if not isinstance(options, dict) or not isinstance(props, dict):
            raise ValueError("missing Reestr54 feature properties")
        numbers = {_cadastre(options.get(key)) for key in ("cad_num", "cad_number")} - {None, ""}
        if cadastral_number not in numbers:
            continue
        if numbers != {cadastral_number}:
            raise ValueError("contradictory Reestr54 cadastral identities")
        matches.append((feature, props, options))
    if len(matches) != 1:
        raise ValueError("Reestr54 did not uniquely confirm the exact cadastral identity")
    feature, props, options = matches[0]
    category = props.get("category")
    object_type = _TYPES.get(category) if type(category) is int else None
    source_status = _text(options.get("status"), 80)
    address = _text(options.get("readable_address"))
    geometry = _boundary(feature.get("geometry"), region)
    lat, lon = centroid_from_geometry(geometry)
    proof = {
        "provider_endpoint": SEARCH_URL,
        "provider_feature_id": feature.get("id") if type(feature.get("id")) is int else None,
        "category_id": category if object_type else None,
        "response_crs": "EPSG:3857",
        "raw_geometry_type": feature["geometry"].get("type") if isinstance(feature.get("geometry"), dict) else None,
        "provider_geocoder_point": options.get("geocoderObject") is True,
    }
    states = [_status(options.get(field)) for field in ("status", "common_data_status")]
    active = (any(states) and all(state in _LIVE_STATUSES for state in states if state)
              and options.get("cancel_date") in (None, "") and options.get("removed_GCU") in (None, False))
    outcome = ("unsupported_object_type" if object_type is None else "unverified_active_status" if not active
               else "provider_point_not_boundary" if proof["provider_geocoder_point"]
               else "no_verified_boundary" if not geometry or lat is None or lon is None
               else None)
    if outcome is None:
        result = CadastralObjectResult(
            query=cadastral_number, cadastral_number=cadastral_number, object_type=object_type,
            title=_text(options.get("building_name")) or _text(options.get("name")),
            address=address, lat=lat, lon=lon, geometry_json=geometry, has_boundary=True,
            source=SOURCE, confidence="medium", raw=proof, info={"Статус": source_status},
        )
        valid, reason = validate_geocoding_result(
            result, cadastral_number=cadastral_number, address=None, region_name=None, region_code=region,
        )
        if valid:
            return result
        outcome = reason
    return CadastralObjectResult(
        query=cadastral_number, cadastral_number=cadastral_number, object_type=object_type,
        address=address, source=SOURCE, confidence="none", error=outcome,
        status="GEOCODING_FAILED", raw=proof,
    )


class Reestr54Geocoder:
    def __init__(self, *, post: Callable[..., Any] | None = None,
                 redis_factory: Callable[[], Any] | None = None) -> None:
        self._post = post or requests.post
        self._redis_factory = redis_factory or (lambda: Redis.from_url(
            get_settings().redis_url, socket_connect_timeout=0.4, socket_timeout=0.4,
        ))

    def _reserve(self) -> None:
        try:
            with self._redis_factory() as redis:
                granted = redis.set(_REQUEST_SLOT, "in_use", nx=True, ex=_PILOT_INTERVAL_SECONDS)
        except (RedisError, OSError) as exc:
            raise Reestr54Deferred("shared_budget_unavailable") from exc
        if not granted:
            raise Reestr54Deferred("shared_budget_or_provider_hold")

    def _hold(self, seconds: int) -> None:
        try:
            with self._redis_factory() as redis:
                # The holder is the only caller during its 60-second lease.
                redis.set(_REQUEST_SLOT, "provider_hold", ex=seconds)
        except (RedisError, OSError):
            # The reserved slot already blocks calls; provider failure is
            # recorded independently below.
            return

    def search(self, cadastral_number: str) -> CadastralObjectResult | None:
        if _cadastral_region(cadastral_number) is None:
            return None
        require_provider(SOURCE, external=True)
        self._reserve()
        started = time.monotonic()
        try:
            with self._post(SEARCH_URL, json={"query": cadastral_number, "zoom": 12},
                            headers={"Accept": "application/json", "User-Agent": "BankrotAI/0.3 (cadastral lookup)"},
                            timeout=(1.0, 3.0), allow_redirects=False, stream=True) as response:
                if response.status_code in {401, 403, 429, 451, 503}:
                    access_denied = response.status_code in {401, 403, 451}
                    retry_after = retry_after_seconds(response.headers.get("Retry-After"),
                                                      reference_date=response.headers.get("Date"))
                    hold = max(retry_after or 0, 86_400 if access_denied else 600)
                    self._hold(hold)
                    raise GeoProviderUnavailable(SOURCE, "rate_limited" if response.status_code == 429
                                                 else "provider_5xx" if response.status_code == 503
                                                 else "provider_access_refused")
                response.raise_for_status()
                if response.status_code != 200 or response.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                    self._hold(900)
                    raise ValueError("unexpected Reestr54 status or media type")
                body = bytearray()
                for chunk in response.iter_content(chunk_size=8192):
                    body.extend(chunk)
                    if len(body) > _MAX_BODY or time.monotonic() - started > 5.0:
                        raise ValueError("Reestr54 response exceeded the compatibility budget")
                result = parse_exact_response(cadastral_number, json.loads(body))
        except (requests.RequestException, ValueError, RecursionError, GeoProviderUnavailable) as exc:
            category = exc.category if isinstance(exc, GeoProviderUnavailable) else classify_transport_exception(exc)
            record_provider_failure(SOURCE, category, latency_ms=(time.monotonic() - started) * 1000)
            raise GeoProviderUnavailable(SOURCE, category) from exc
        record_provider_success(SOURCE, latency_ms=(time.monotonic() - started) * 1000)
        return result


_GEOCODER = Reestr54Geocoder()


def try_reestr54(candidate: str, *, bulk: bool, address: str | None,
                 accept: Callable[..., CadastralObjectResult | None],
                 attempts: list[dict[str, Any]]) -> CadastralObjectResult | None:
    settings = get_settings()
    if (not settings.geo_reestr54_enabled or (bulk and not settings.geo_bulk_reestr54_fallback)
            or _cadastral_region(candidate) is None):
        return None
    from bankrotai.services.geo_feature_precision import property_number, property_street

    try:
        result = _GEOCODER.search(candidate)
    except Reestr54Deferred as exc:
        attempts.append({"source": SOURCE, "valid": False, "reason": str(exc)})
        return None
    except GeoProviderUnavailable as exc:
        # An optional endpoint must not turn a completed local-address miss
        # into nationwide network_wait; health is recorded separately.
        attempts.append({"source": SOURCE, "valid": False, "reason": "optional_provider_unavailable",
                         "provider_reason": exc.category})
        return None
    if result is None or result.error:
        attempts.append({"source": SOURCE, "valid": False, "reason": (
            result.error if result is not None else "exact_not_found")})
        return None
    if any(left and right and left != right for left, right in (
        (property_number(address), property_number(result.address)),
        (property_street(address), property_street(result.address)),
    )):
        attempts.append({"source": SOURCE, "valid": False, "reason": "exact_address_conflict"})
        return None
    return accept(result, SOURCE, expected_cadastral_number=candidate)
