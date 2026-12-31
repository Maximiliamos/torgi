"""Read the public nspdmps.su suggestions, then look up one verified object."""
from __future__ import annotations

import json
import logging
import re
import threading
import time

import requests

from bankrotai.services.geo_transport import cadastral_get
from bankrotai.services.cadastral_identity import pick_nspd_feature
from bankrotai.services.geo_cadastral_properties import CADASTRAL_RE, normalize_nspd_props
from bankrotai.services.geo_feature_precision import (
    address_precision_rejection, expected_locality_name, property_number, property_street,
    whole_locality_match,
)
from bankrotai.services.geo_geometry import centroid_from_geometry, geometry_to_wgs84
from bankrotai.services.geo_resilience import (
    GeoProviderUnavailable, classify_transport_exception, record_provider_failure,
    record_provider_success, require_provider,
)

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_next = 0.0
_TYPES = {"PARCEL": 36368, "BUILDING": 36369, "FLAT": 37163}
_UNIT = re.compile(r"(?<!\w)(квартира|кв\.?|помещение|пом\.?)\s*№?\s*(\d+[\w./-]*)", re.I)
_HOUSE_HOMOGLYPHS = str.maketrans("abcexkmhopt", "авсехкмнорт")
APPROXIMATE_POINT = "approximate_provider_point"



# Diagnostic only: a JSON string might be a serialized array, an error
# message, or an interstitial. Do not interpret it as provider data or
# change circuit/retry policy until the interface contract is verified.
_MAX_DIAGNOSTIC_STRING = 131_072
_TOOLTIP_KEYS = {"cadnum", "full_name", "actual", "type"}


def _tooltip_string_shape(value: str) -> str:
    if len(value) > _MAX_DIAGNOSTIC_STRING:
        return "oversize"
    value = value.strip()
    if not value:
        return "empty"
    if not value.startswith(("[", "{")):
        return "html_like" if value.startswith("<") else "non_json_text"
    try:
        decoded = json.loads(value)
    except (ValueError, RecursionError):
        return "invalid_nested_json"
    if isinstance(decoded, dict):
        return "nested_object"
    if not isinstance(decoded, list):
        return "nested_other"
    if not decoded:
        return "nested_empty_list"
    if all(isinstance(row, dict) and _TOOLTIP_KEYS <= row.keys()
           and isinstance(row["cadnum"], str) and isinstance(row["full_name"], str)
           and type(row["actual"]) is bool and isinstance(row["type"], str)
           for row in decoded):
        return "nested_tooltip_shape"
    return "nested_unknown_list"


def _get(path, params, *, retry_dns=True):
    global _next
    # Suggestions and object details have independent schemas but share the host quota.
    provider = "nspdmps_tooltips" if path == "tooltips" else "nspdmps"
    require_provider(provider, external=True)
    # Queue local workers. Only the provider can return HTTP 429.
    with _LOCK:
        require_provider(provider, external=True)
        if _next - time.monotonic() > 2:
            raise GeoProviderUnavailable(provider, "circuit_open", retry_at=time.time() + max(0, _next - time.monotonic()))
        time.sleep(max(0, _next - time.monotonic()))
        _next = time.monotonic() + 1.1
    response = None
    payload_shape = "unread"
    inner_shape = None
    try:
        response = cadastral_get("https://nspdmps.su/api/" + path, params=params,
                                timeout=(2, 6), allow_redirects=False)
        if response.status_code == 429:
            delay = response.headers.get("Retry-After", "")
            with _LOCK:
                _next = max(_next, time.monotonic() + max(300, int(delay) if delay.isdigit() else 300))
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("unexpected status")
        payload = response.json()
        payload_shape = type(payload).__name__ if type(payload) in (list, dict, str, int, float, bool, type(None)) else "other"
        if path == "tooltips":
            if not isinstance(payload, list):
                if isinstance(payload, str):
                    inner_shape = _tooltip_string_shape(payload)
                raise ValueError("invalid suggestions")
        else:
            if isinstance(payload, dict):
                payload = payload.get("data", payload)
            # nspdCadNumData returns HTTP 200 with [] for an absent object.
            # A query miss must not open the provider circuit for other lots.
            if path == "nspdCadNumData" and payload == []:
                payload = {"features": []}
            if isinstance(payload, dict) and "properties" in payload:
                payload = {"features": [payload]}
            if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
                raise ValueError("invalid feature collection")
            payload = payload["features"]
        record_provider_success(provider)
        return payload
    except (requests.RequestException, ValueError) as exc:
        reason = classify_transport_exception(exc) if isinstance(exc, requests.RequestException) else "provider_protocol"
        if reason == "dns_error" and retry_dns:
            # No connection was made. Retry once through the same paced queue.
            return _get(path, params, retry_dns=False)
        if reason == "rate_limited":
            record_provider_failure("nspdmps" if provider == "nspdmps_tooltips" else "nspdmps_tooltips", reason)
        record_provider_failure(provider, reason)
        if provider == "nspdmps_tooltips" and reason == "provider_protocol":
            # Diagnose the response contract without including URL parameters,
            # addresses, response text, or exception text (which may echo them).
            status = response.status_code if response is not None else None
            status = status if isinstance(status, int) else None
            logger.warning("NSPDMPS tooltips protocol failure: http_status=%s payload_shape=%s", status, payload_shape)
            diagnostic = f"http_status={status}; payload_shape={payload_shape}"
            if inner_shape is not None:
                logger.warning("NSPDMPS tooltips string structure: inner_shape=%s", inner_shape)
                diagnostic += f"; inner_shape={inner_shape}"
            raise GeoProviderUnavailable(provider, reason,
                f"{provider} unavailable: {reason}; {diagnostic}") from None
        raise GeoProviderUnavailable(provider, reason) from exc


def _unit(text):
    match = _UNIT.search(text or "")
    return match[2].casefold().translate(_HOUSE_HOMOGLYPHS).rstrip(".") if match else ""


def _suggestion_query(address, city, street, house):
    query = f"{city.capitalize()}, {street[1].capitalize()} {street[0]}, {house.upper()}"
    unit = _UNIT.search(address)
    if unit and _unit(address):
        label = "кв." if unit[1].casefold().startswith("кв") else "пом."
        query += f", {label} {_unit(address).upper()}"
    return query


def _matches(query, observed):
    city = expected_locality_name(query)
    return bool(city and whole_locality_match(city, observed)
                and not address_precision_rejection(query, observed)
                and _unit(query) == _unit(observed))


def _kind(title, address):
    if _unit(address):
        return "FLAT"
    if re.search(r"\b(?:квартир|помещени)", title, re.I):
        return None
    if re.search(r"\bземельн\w*\s+участ", title, re.I):
        return "PARCEL" if not re.search(r"\b(?:дом|здани)", title, re.I) else None
    if re.search(r"\b(?:дом|здани)", title, re.I):
        return "BUILDING"
    return None


def address_skip_reason(address, title):
    if not address or not property_number(address):
        return "missing_property_number"
    street = property_street(address)
    if not street:
        return "missing_street"
    if len(address) > 240:
        return "address_too_long"
    if not _kind(title or "", address):
        return "uncertain_object_type"
    city = expected_locality_name(address)
    if not re.fullmatch(r"[а-яё -]{2,64}", city) or not re.fullmatch(r"[а-яё0-9 .-]{1,80}", street[1]):
        return "incomplete_locality_or_street"
    return None


def lookup(cad, address, title):
    from bankrotai.geo import CadastralObjectResult

    kind = None
    if cad:
        if not CADASTRAL_RE.fullmatch(cad):
            return None
    else:
        if address_skip_reason(address, title):
            return None
        kind = _kind(title or "", address)
        choices = set()
        street = property_street(address)
        assert street is not None
        city = expected_locality_name(address)
        house = property_number(address).translate(_HOUSE_HOMOGLYPHS)
        search = _suggestion_query(address, city, street, house)
        for row in _get("tooltips", {"text": search}):
            if not isinstance(row, dict) or row.get("actual") is not True or row.get("type") != kind:
                continue
            number = str(row.get("cadnum") or "")
            if CADASTRAL_RE.fullmatch(number) and _matches(address, str(row.get("full_name") or "")):
                choices.add(number)
        if len(choices) != 1:
            return None
        cad = choices.pop()
    features = _get("nspdCadNumData", {"cadNumber": cad})
    feature = pick_nspd_feature(features, cad)
    if not feature:
        return None
    props = feature["properties"]
    info = normalize_nspd_props(props, "")
    observed = str(info.get("Адрес") or "")
    if kind and (props.get("category") != _TYPES[kind] or not _matches(address, observed)
                 or "ориентир" in observed.casefold()):
        return None
    raw_geometry = feature.get("geometry")
    if not isinstance(raw_geometry, dict) or raw_geometry.get("type") not in {"Point", "Polygon", "MultiPolygon"}:
        return None
    options = props.get("options")
    options = options if isinstance(options, dict) else {}
    if raw_geometry["type"] == "Point" and any(
        str(value).strip().casefold() in {"true", "1"} for value in
        (feature.get("geocoderObject"), props.get("geocoderObject"), options.get("geocoderObject"))
    ):
        # An address-derived marker is not a registry-backed object location.
        # Keep the identity but do not expose coordinates to the save path.
        return CadastralObjectResult(query=address if kind else cad, cadastral_number=cad,
            address=observed, object_type=info.get("Вид объекта недвижимости"), source="nspdmps",
            confidence="none", error=APPROXIMATE_POINT, status="GEOCODING_FAILED", info=info)
    geometry = geometry_to_wgs84(raw_geometry)
    lat, lon = centroid_from_geometry(geometry)
    if lat is None or lon is None:
        return None
    boundary = geometry if geometry and geometry.get("type") != "Point" else None
    return CadastralObjectResult(query=address if kind else cad, cadastral_number=cad,
        address=observed, object_type=info.get("Вид объекта недвижимости"), source="nspdmps",
        lat=lat, lon=lon, confidence="high" if boundary else "medium", geometry_json=boundary,
        has_boundary=bool(boundary),
        info=info, raw=feature)
