"""Opt-in, licensed, house-level Yandex geocoding. Never uses the browser key."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import re
import time
from typing import Any
from uuid import uuid4

import requests
from sqlalchemy import select, update

from bankrotai.db import AppSetting, session_scope
from bankrotai.regions import normalize_region_code, region_code_from_text
from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason
from bankrotai.services.geo_feature_precision import (
    address_precision_rejection, expected_locality_name, explicit_municipal_district,
    normalize_house, property_number, property_street,
)
from bankrotai.services.geo_resilience import (
    GeoProviderUnavailable, classify_transport_exception, record_provider_failure,
    record_provider_success, require_provider,
)

SOURCE = "yandex"
URL = "https://geocode-maps.yandex.ru/v1/"
LEDGER_KEY = "yandex_geocoder_quota_v1"
INITIAL_LEDGER = '{"attempts":[],"cooldown_until":0,"owner":null,"lease_until":0}'
MAX_DAILY = 1000
MAX_RESULTS = 5
MAX_BODY = 512 * 1024
BUILDING_CATEGORIES = frozenset({"real_estate", "apartment", "house", "commercial", "building", "room", "garage",
                                 "commercial_building", "commercial_room", "living"})

@dataclass(frozen=True)
class Policy:
    daily_limit: int
    expires_at: datetime
    scope_hash: str


def policy() -> Policy | None:
    """Storage permission must explicitly cover published map copies/backups.

    Ordinary JS API entitlement, a standard geocoder key, and a time-only
    extended license do not establish this right. This flag is configured
    only after an operator checks the actual contract, not on one's behalf.
    """
    if os.getenv("GEO_YANDEX_ENABLED", "").lower() != "true":
        return None
    if os.getenv("GEO_YANDEX_PERSISTENT_MAP_STORAGE_AUTHORIZED", "").lower() != "true":
        return None
    key = os.getenv("YANDEX_GEOCODER_API_KEY", "").strip()
    reference = os.getenv("GEO_YANDEX_STORAGE_AGREEMENT", "").strip()
    try:
        until = datetime.fromisoformat(os.getenv("GEO_YANDEX_LICENSE_EXPIRES_AT", "").replace("Z", "+00:00"))
        limit = int(os.getenv("GEO_YANDEX_DAILY_LIMIT", "100"))
    except (ValueError, OverflowError):
        return None
    if not key or not reference or until.tzinfo is None or (until - datetime.now(timezone.utc)).total_seconds() <= 90 or not 1 <= limit <= MAX_DAILY:
        return None
    # Keep secrets and agreement text out of result data and cache keys.
    scope = hashlib.sha256(f"{reference}|{until.isoformat()}|{limit}".encode()).hexdigest()
    return Policy(limit, until, scope)


def _fold(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def prepare_query(address: str | None, region_name: str | None, region_code: str | None,
                  category: str | None) -> tuple[str | None, str]:
    if category not in BUILDING_CATEGORIES:
        return None, "building_category_required"
    if not isinstance(address, str) or not address.strip() or len(address) > 400:
        return None, "property_address_required"
    if re.search(r"(?<!\d)\d{1,2}:\d{1,2}:\d{3,9}:\d+(?!\d)", address) or re.search(
        r"\b(?:земельный\s+участок|участ(?:ок|ка)|з/у|в\s+районе|ориентир|собственник|должник|правообладатель|телефон|кадастровым\s+номером|и\s+дом)\b",
        address, re.I,
    ):
        return None, "non_house_or_compound_address"
    if len(re.findall(r"(?<!\w)(?:д\.?|дом|вл\.?|владение)\s*(?:№\s*)?\d", address, re.I)) > 1:
        return None, "non_house_or_compound_address"
    if not (property_number(address) and property_street(address) and expected_locality_name(address)):
        return None, "property_locator_missing"
    explicit = region_code_from_text(address)
    named = region_code_from_text(region_name)
    coded = normalize_region_code(region_code)
    if region_code and not coded:
        return None, "unsupported_region_code"
    if region_name and not named:
        return None, "unverified_region_name"
    if len({v for v in (explicit, named, coded) if v}) > 1:
        return None, "source_region_mismatch"
    # Only the public building address is sent. No descriptions, cadastral
    # identifiers, phone numbers, apartment/room identifiers or names.
    query = re.sub(r",\s*(?:кв\.?|квартира|пом\.?|помещение|комната|офис)\s*(?:№\s*)?[\w/-]+\s*$", "", address, flags=re.I)
    if re.search(r"\b(?:кв\.?|квартира|пом\.?|помещение|комната|офис)\s*(?:№\s*)?\d", query, re.I):
        return None, "unit_address_not_safely_removed"
    if re.search(r"[\r\n@]|https?://", query, re.I):
        return None, "unstructured_address"
    return " ".join(query.strip().split()), "eligible"


def _components(meta: dict) -> dict[str, list[str]] | None:
    addr = meta.get("Address")
    if not isinstance(addr, dict) or addr.get("country_code") != "RU":
        return None
    entries = addr.get("Components")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 24:
        return None
    result: dict[str, list[str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        kind, name = entry.get("kind"), entry.get("name")
        if not isinstance(kind, str) or not isinstance(name, str) or not name.strip() or len(name) > 160:
            return None
        result.setdefault(kind, []).append(name)
    return result


def proof_rejection(result, *, address: str | None, region_name: str | None,
                    region_code: str | None, cadastral_number: str | None) -> str | None:
    if cadastral_number or result.cadastral_number or result.has_boundary or result.geometry_json is not None:
        return "yandex_not_cadastral_evidence"
    if result.source != SOURCE or result.confidence != "medium" or result.object_type != "building":
        return "yandex_result_type_mismatch"
    query, reason = prepare_query(address, region_name, region_code, "building")
    if query is None:
        return reason
    if result.query != query:
        return "yandex_source_address_mismatch"
    proof = result.info.get("yandex_address_proof") if isinstance(result.info, dict) else None
    if not isinstance(proof, dict) or proof.get("precision") != "exact" or proof.get("kind") != "house":
        return "yandex_exact_house_required"
    components = proof.get("components")
    if not isinstance(components, dict):
        return "yandex_components_missing"
    def only(kind):
        values = components.get(kind)
        return values[0] if isinstance(values, list) and len(values) == 1 and isinstance(values[0], str) else None
    house, street, locality = only("house"), only("street"), only("locality")
    if not house or normalize_house(house) != property_number(query):
        return "yandex_house_mismatch"
    if not street or property_street(street) != property_street(query):
        return "yandex_street_mismatch"
    expected_place = expected_locality_name(query)
    if not locality or _fold(locality) != _fold(expected_place):
        return "yandex_locality_mismatch"
    provinces = components.get("province", [])
    if not isinstance(provinces, list) or not all(isinstance(v, str) for v in provinces):
        return "yandex_region_unverified"
    observed_regions = {c for v in provinces if (c := region_code_from_text(v))}
    if len(observed_regions) != 1:
        return "yandex_region_unverified"
    observed_region = next(iter(observed_regions))
    claims = {v for v in (region_code_from_text(query), region_code_from_text(region_name), normalize_region_code(region_code)) if v}
    if claims and claims != {observed_region}:
        return "yandex_region_mismatch"
    district = explicit_municipal_district(query)
    if re.search(r"\bм\.?\s*р-н\b", query, re.I) and not district:
        return "yandex_district_unverified"
    if district:
        areas = components.get("area", [])
        if not isinstance(areas, list) or district not in {
            explicit_municipal_district(v) for v in areas if isinstance(v, str)
        }:
            return "yandex_district_mismatch"
    if (not isinstance(result.address, str) or not result.address or address_precision_rejection(query, result.address)
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in (result.lat, result.lon))):
        return "yandex_display_address_mismatch"
    displayed_region = region_code_from_text(result.address)
    if displayed_region and displayed_region != observed_region:
        return "yandex_region_mismatch"
    if coordinate_region_sanity_rejection_reason(result.lat, result.lon, observed_region):
        return "yandex_coordinate_region_mismatch"
    return None


def parse_response(payload: Any, *, query: str, source_address: str,
                   region_name: str | None, region_code: str | None):
    """Treat ambiguous, truncated, approximate or structurally changed results as misses."""
    from bankrotai.geo import CadastralObjectResult
    try:
        collection = payload["response"]["GeoObjectCollection"]
        meta = collection["metaDataProperty"]["GeocoderResponseMetaData"]
        found = int(meta["found"])
        members = collection["featureMember"]
        if meta["request"] != query or not isinstance(members, list) or found < 0:
            raise ValueError()
        if found != len(members) or found > MAX_RESULTS:
            return None, "yandex_ambiguous_or_truncated"
    except (KeyError, TypeError, ValueError, OverflowError):
        raise GeoProviderUnavailable(SOURCE, "provider_protocol") from None
    matches, last_reason = [], "no_coordinates"
    for member in members:
        try:
            geo = member["GeoObject"]
            data = geo["metaDataProperty"]["GeocoderMetaData"]
            if data.get("kind") != "house" or data.get("precision") != "exact":
                last_reason = "yandex_exact_house_required"
                continue
            components = _components(data)
            if components is None:
                last_reason = "yandex_components_missing"
                continue
            lon, lat = map(float, geo["Point"]["pos"].split())
            match = CadastralObjectResult(query=query, address=data["text"], lat=lat, lon=lon,
                         source=SOURCE, confidence="medium", object_type="building",
                         info={"yandex_address_proof": {"kind": "house", "precision": "exact",
                                                         "components": components}})
            reason = proof_rejection(match, address=source_address, region_name=region_name,
                                     region_code=region_code, cadastral_number=None)
            if reason:
                last_reason = reason
            else:
                matches.append(match)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            last_reason = "yandex_malformed_result"
    if len(matches) == 1:
        return matches[0], "validated"
    return None, "yandex_ambiguous_house" if matches else last_reason


class BudgetWait(RuntimeError):
    pass


def _ledger(raw: str, now: float) -> dict:
    try:
        state = json.loads(raw)
        if set(state) != {"attempts", "cooldown_until", "owner", "lease_until"}:
            raise ValueError()
        attempts = state["attempts"]
        if (not isinstance(attempts, list) or len(attempts) > MAX_DAILY
                or attempts != sorted(attempts)
                or any(type(t) not in (int, float) or not math.isfinite(t) or not 0 <= t <= now for t in attempts)
                or any(type(state[k]) not in (int, float) or not math.isfinite(state[k]) or state[k] < 0
                       for k in ("cooldown_until", "lease_until"))
                or (state["owner"] is not None and not isinstance(state["owner"], str))):
            raise ValueError()
        return state
    except (ValueError, TypeError, KeyError):
        raise BudgetWait("yandex_quota_unavailable") from None


def _update_budget(token: str, *, reserve: bool, daily_limit: int = 0, cooldown: int = 0) -> None:
    """Postgres durable single flight, rolling daily cap, one second minimum spacing."""
    try:
        with session_scope() as session:
            row = session.execute(select(AppSetting.id, AppSetting.value)
                                  .where(AppSetting.key == LEDGER_KEY).with_for_update()).one_or_none()
            if row is None:
                raise BudgetWait("yandex_quota_unavailable")
            now = time.time()
            state = _ledger(row.value, now)
            if reserve:
                attempts = [t for t in state["attempts"] if t > now - 86400]
                if state["cooldown_until"] > now or len(attempts) >= daily_limit:
                    raise BudgetWait("yandex_quota_wait")
                if state["lease_until"] > now or (attempts and now - attempts[-1] < 1):
                    raise BudgetWait("yandex_slot_busy")
                state.update(attempts=attempts + [now], owner=token, lease_until=now + 90)
            else:
                if state["owner"] != token:
                    raise BudgetWait("yandex_quota_unavailable")
                state.update(owner=None, lease_until=0, cooldown_until=max(state["cooldown_until"], now + cooldown))
            updated = session.execute(update(AppSetting).where(AppSetting.id == row.id,
                    AppSetting.value == row.value).values(value=json.dumps(state, separators=(",", ":"), sort_keys=True)))
            if updated.rowcount != 1:
                raise BudgetWait("yandex_quota_unavailable")
    except BudgetWait:
        raise
    except Exception:
        raise BudgetWait("yandex_quota_unavailable") from None


def lookup(query: str, *, source_address: str, region_name: str | None,
           region_code: str | None, active_policy: Policy):
    if policy() != active_policy:
        raise BudgetWait("yandex_license_not_active")
    require_provider(SOURCE, external=True)
    token = uuid4().hex
    deadline = time.monotonic() + 6
    while True:
        try:
            _update_budget(token, reserve=True, daily_limit=active_policy.daily_limit)
            break
        except BudgetWait as exc:
            if str(exc) != "yandex_slot_busy" or time.monotonic() >= deadline:
                raise
            time.sleep(0.5)
    cooldown = 0
    started = time.monotonic()
    try:
        # Fixed HTTPS endpoint, no redirects, no logged URL or exception text.
        with requests.get(URL, params={"apikey": os.environ["YANDEX_GEOCODER_API_KEY"].strip(),
                "geocode": query, "format": "json", "lang": "ru_RU", "results": str(MAX_RESULTS)},
                timeout=(2, 5), allow_redirects=False, stream=True) as response:
            if response.status_code in (401, 403, 429):
                from bankrotai.services.fedresurs_request_budget import retry_after_seconds
                cooldown = max(86400, retry_after_seconds(response.headers.get("Retry-After")) or 0)
                raise GeoProviderUnavailable(SOURCE, "rate_limited" if response.status_code == 429 else "provider_protocol")
            if response.status_code != 200:
                raise GeoProviderUnavailable(SOURCE, "provider_5xx" if response.status_code >= 500 else "provider_protocol")
            body = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                body.extend(chunk)
                if len(body) > MAX_BODY or time.monotonic() - started > 15:
                    raise GeoProviderUnavailable(SOURCE, "provider_protocol")
            result, reason = parse_response(json.loads(body), query=query, source_address=source_address,
                                            region_name=region_name, region_code=region_code)
    except (requests.RequestException, ValueError, RecursionError, GeoProviderUnavailable) as exc:
        category = exc.category if isinstance(exc, GeoProviderUnavailable) else classify_transport_exception(exc)
        record_provider_failure(SOURCE, category, latency_ms=(time.monotonic()-started)*1000)
        raise GeoProviderUnavailable(SOURCE, category) from None
    finally:
        _update_budget(token, reserve=False, cooldown=cooldown)
    record_provider_success(SOURCE, latency_ms=(time.monotonic()-started)*1000)
    return result, reason


def try_yandex(*, address, region_name, region_code, cadastral_number, category, accept, attempts):
    enabled = policy()
    if enabled is None or cadastral_number:
        return None
    query, reason = prepare_query(address, region_name, region_code, category)
    if query is None:
        attempts.append({"source": SOURCE, "valid": False, "reason": reason})
        return None
    try:
        result, reason = lookup(query, source_address=address, region_name=region_name,
                                region_code=region_code, active_policy=enabled)
    except BudgetWait as exc:
        attempts.append({"source": SOURCE, "valid": False, "reason": str(exc), "operational": True})
        return None
    except GeoProviderUnavailable as exc:
        attempts.append({"source": SOURCE, "provider": SOURCE, "valid": False, "reason": exc.category, "operational": True})
        return None
    if result is None:
        attempts.append({"source": SOURCE, "valid": False, "reason": reason})
        return None
    return accept(result, SOURCE)
