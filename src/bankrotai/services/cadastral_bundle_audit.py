"""Offline compound-lot evidence audit; never selects or persists a lot point."""
from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
from typing import Any

from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason
from bankrotai.regions import normalize_region_code, region_code_from_cadastral_number, region_code_from_text
from bankrotai.services.cadastral_identity import is_nspd_address_point, pick_nspd_feature
from bankrotai.services.geo_cadastral_properties import normalize_nspd_props
from bankrotai.services.geo_feature_precision import address_precision_rejection, expected_locality_name, property_number, whole_locality_match
from bankrotai.services.geo_geometry import centroid_from_geometry, geometry_to_wgs84
from bankrotai.services.lot_location_documents import asset_address

PAUSED = {"tbankrot.ru", "fedresurs.ru", "tbankrot", "fedresurs"}
QUARTER = re.compile(r"(?<![\d:])\d{2}\s*:\s*\d{2}\s*:\s*\d{6,7}(?![\d\s]*:|\d)")
AREA = re.compile(r"(?:общая\s+)?площадь\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*(?:кв\.\s*м\.?|м[²2]|м\.\s*кв\.)", re.I)
_NON_ASSET = re.compile(r"должник|организатор|место ознакомления|адрес приема заявок|правообладател|контакт", re.I)
_NEIGHBOR = re.compile(r"соседн|смежн|кадастровый номер ориентира", re.I)
_ENCUMBRANCE = re.compile(r"обременен|ограничени[ея] прав|сервитут|залог", re.I)
_LINK = re.compile(r"(?:расположен[оа]?)\s+в\s+(?:жилом\s+)?здании", re.I)


@dataclass(frozen=True)
class Mention:
    cadastral_number: str | None
    kind: str
    role: str
    address: str | None
    area_m2: float | None
    share: str | None
    fragment: str
    offset: int
    reason: str | None


def _kind(label: str) -> str:
    kinds = set()
    if re.search(r"квартир", label, re.I):
        kinds.add("apartment")
    elif re.search(r"помещен", label, re.I):
        kinds.add("premise")
    if re.search(r"здани[еяию]|жилой дом|нежилой дом|сооружени[еяию]", label, re.I):
        kinds.add("building")
    if re.search(r"земельн\w*\s+участ\w*|земл[ия]", label, re.I):
        kinds.add("land")
    return next(iter(kinds)) if len(kinds) == 1 else "unknown"


def _area(fragment: str) -> float | None:
    values = {float(value.replace(",", ".")) for value in AREA.findall(fragment)}
    return next(iter(values)) if len(values) == 1 and next(iter(values)) > 0 else None


def _explicit_address(fragment: str) -> str | None:
    # Reuse the asset-only parser. Never use a whole description as a location.
    value = asset_address(fragment)
    if not value or extract_cadastral_numbers(value):
        return None
    return value


def extract_mentions(description: str) -> list[Mention]:
    if len(description) > 32_000:
        raise ValueError("Description exceeds offline audit scope")
    result: list[Mention] = []
    for match in re.finditer(r"[^;\r\n]+", description):
        fragment = match.group().strip()
        numbers = extract_cadastral_numbers(fragment)
        quarters = [re.sub(r"\s+", "", item.group()) for item in QUARTER.finditer(fragment)]
        excluded = (
            "non_asset" if _NON_ASSET.search(fragment) else
            "encumbrance" if _ENCUMBRANCE.search(fragment) else
            "neighbor" if _NEIGHBOR.search(fragment) else None
        )
        # Do not attribute shared labels/areas to individual numbers in an
        # unsplit clause. The original fragment documents the ambiguity.
        ambiguous = len(numbers) > 1 or bool(numbers and quarters)
        for number in dict.fromkeys(quarters):
            result.append(Mention(number, "quarter", "quarter", None, None, None, fragment, match.start(), None))
        for number in numbers:
            # Address may itself mention a room number. Classify the object
            # from the label before its cadastral number, not from that address.
            index = re.search(r"(?<![\d:])" + r"\s*:\s*".join(number.split(":")) + r"(?![\d:])", fragment)
            label = fragment[:index.start()] if index else fragment
            # Legal restrictions mentioned after the asset number are not
            # automatically evidence that the asset number is an encumbrance.
            role_context = ("non_asset" if _NON_ASSET.search(label) else
                            "encumbrance" if _ENCUMBRANCE.search(label) else
                            "neighbor" if _NEIGHBOR.search(label) else None)
            if ambiguous or role_context:
                result.append(Mention(number, "unknown", "unknown" if ambiguous else role_context or "unknown",
                                      None, None, None, fragment, match.start(),
                                      "multiple_numbers_in_clause" if ambiguous else "not_asset"))
                continue
            kind = _kind(label)
            fraction = re.search(r"\b(\d+\s*/\s*\d+)\s*(?:дол[яи]|в\s+праве)", label, re.I)
            share = bool(fraction or re.search(r"\bдол[яиюе]\b|долев", label, re.I))
            role = "share" if share else "asset" if kind != "unknown" else "unknown"
            result.append(Mention(number, kind, role, _explicit_address(fragment), _area(fragment),
                                  fraction.group(1).replace(" ", "") if fraction else None,
                                  fragment, match.start(), None if kind != "unknown" else "object_kind_unproven"))
        if not numbers and not quarters and not excluded:
            kind = _kind(fragment)
            address = _explicit_address(fragment)
            if address:
                result.append(Mention(None, kind, "asset" if kind != "unknown" else "unknown",
                                      address, _area(fragment), None, fragment, match.start(), "cadastral_number_missing"))
    return result


def _saved_feature(receipt: dict | None, number: str, now: datetime) -> tuple[str, dict | None, str]:
    """Validate the existing nspd_evidence receipt format, including no-geometry metadata."""
    if not receipt:
        return "evidence_missing", None, "saved_nspd_receipt_missing"
    if receipt.get("provider") != "nspd" or receipt.get("http_status") != 200 or receipt.get("cadastral_number") != number:
        return "ambiguous", None, "receipt_identity_or_provider_mismatch"
    try:
        checked = datetime.fromisoformat(receipt["checked_at_utc"])
        if checked.tzinfo is None or now.tzinfo is None or checked > now:
            return "ambiguous", None, "receipt_timestamp_invalid"
        encoded = receipt["response_base64"]
        if not isinstance(encoded, str) or len(encoded) > 12_000_000:
            return "ambiguous", None, "receipt_size_limit"
        body = base64.b64decode(encoded, validate=True)
        if len(body) > 8_000_000 or hashlib.sha256(body).hexdigest() != receipt["response_sha256"]:
            return "ambiguous", None, "receipt_digest_or_size_invalid"
        payload = json.loads(body)
        if not isinstance(payload, dict):
            return "ambiguous", None, "receipt_schema_invalid"
        nested = payload.get("data")
        features = nested.get("features") if isinstance(nested, dict) else None
        if not features:
            features = payload.get("features")
        if not isinstance(features, list):
            return "ambiguous", None, "receipt_schema_invalid"
        # Existing exact matcher is intentionally called on every singleton:
        # two exact features are not resolved by selecting the first.
        matches = [feature for feature in features if pick_nspd_feature([feature], number) is not None]
        if len(matches) != 1:
            return "ambiguous", None, "exact_feature_missing_or_multiple"
        if now - checked > timedelta(hours=24):
            return "stale", matches[0], "receipt_older_than_24h"
        # The validated response may specify one CRS at its envelope level.
        feature = {**matches[0], "_bundle_crs_declarations": [
            obj["crs"] for obj in (payload, nested) if isinstance(obj, dict) and "crs" in obj]}
        return "usable", feature, "exact_feature_observed"
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return "ambiguous", None, "receipt_invalid"


def _metadata(feature: dict) -> dict:
    info = normalize_nspd_props(feature.get("properties") or {}, "")
    address = info.get("Адрес")
    area = info.get("Площадь общая")
    try:
        area = float(str(area).replace(",", "."))
        if not math.isfinite(area) or area <= 0:
            area = None
    except (ValueError, TypeError, OverflowError):
        area = None
    return {"kind": _kind(str(info.get("Вид объекта недвижимости") or "")),
            "address": address if isinstance(address, str) else None, "area_m2": area}


def _point(feature: dict, region: str | None, kind: str) -> tuple[tuple[float, float] | None, str]:
    if is_nspd_address_point(feature):
        return None, "approximate_provider_point"
    try:
        geometry = geometry_to_wgs84(feature.get("geometry"))
        if not geometry or geometry.get("type") not in {"Point", "Polygon", "MultiPolygon"}:
            return None, "object_geometry_missing"
        if kind in {"premise", "apartment"} and geometry.get("type") == "Point":
            return None, "premise_boundary_unproven"
        lat, lon = centroid_from_geometry(geometry)
        if lat is None or lon is None or not math.isfinite(lat) or not math.isfinite(lon):
            return None, "object_geometry_invalid"
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None, "object_geometry_invalid"
        if reason := coordinate_region_sanity_rejection_reason(lat, lon, region):
            return None, reason
        return (lat, lon), "exact_object_geometry"
    except (TypeError, ValueError, OverflowError, KeyError, IndexError):
        return None, "object_geometry_invalid"


def _explicit_building_link(fragment: str, premise: str, building: str) -> bool:
    parts = _LINK.split(fragment, maxsplit=1)
    return len(parts) == 2 and extract_cadastral_numbers(parts[0]) == [premise] and extract_cadastral_numbers(parts[1]) == [building]


def _candidate(mentions: list[Mention], receipts: dict[str, dict], now: datetime,
               region_code: str | None) -> dict[str, Any]:
    first = mentions[0]
    number = first.cadastral_number
    receipt = receipts.get(number or "")
    row: dict[str, Any] = {
        "cadastral_number": number, "kind": first.kind, "role": first.role,
        "address": first.address, "area_m2": first.area_m2, "share": first.share,
        "evidence": [asdict(mention) for mention in mentions],
        "provider": "nspd" if receipt else None,
        "provider_checked_at": receipt.get("checked_at_utc") if receipt else None,
        "provider_evidence_sha256": receipt.get("response_sha256") if receipt else None,
        "provider_metadata": None, "precision": None, "point": None, "geometry_cadastral_number": None,
    }
    def done(status, reason):
        return {**row, "status": status, "reason": reason}

    signatures = {(m.kind, m.role, m.address, m.area_m2, m.share) for m in mentions}
    if len(signatures) != 1:
        return done("ambiguous", "conflicting_mentions")
    if first.role in {"quarter", "neighbor", "encumbrance", "non_asset"}:
        return done("excluded", first.role)
    if first.role == "unknown":
        return done("ambiguous", first.reason or "object_role_unproven")
    if first.role == "share":
        return done("ambiguous", "shared_interest_not_individual_geometry")
    if not number:
        return done("evidence_missing", "cadastral_number_missing")
    cad_region = region_code_from_cadastral_number(number)
    explicit_codes = {r for r in (normalize_region_code(region_code), region_code_from_text(first.address)) if r}
    if not cad_region or (region_code and not normalize_region_code(region_code)) or any(code != cad_region for code in explicit_codes):
        return done("ambiguous", "cadastral_region_conflict")
    status, feature, reason = _saved_feature(receipt, number, now)
    if feature is not None:
        row["provider_metadata"] = _metadata(feature)
    if status != "usable" or feature is None:
        return done(status, reason)
    meta = row["provider_metadata"]
    if meta["kind"] != first.kind and not (first.kind == "apartment" and meta["kind"] == "premise"):
        return done("ambiguous", "provider_object_kind_conflict_or_unknown")
    if region_code_from_text(meta["address"]) not in (None, cad_region):
        return done("ambiguous", "provider_address_region_conflict")
    # Explicit different house/street/locality is not the same object.
    if first.address and meta["address"]:
        locality = expected_locality_name(first.address)
        if (locality and not whole_locality_match(locality, meta["address"])) or (
            property_number(first.address) and address_precision_rejection(first.address, meta["address"])
        ):
            return done("ambiguous", "provider_address_mismatch")
    if first.area_m2 is not None and meta["area_m2"] is not None and abs(first.area_m2 - meta["area_m2"]) > max(1, first.area_m2 * 0.05):
        return done("ambiguous", "provider_area_differs_review")
    if first.kind == "land":
        from bankrotai.services.geo_exact_parcel_boundary import exact_parcel_point
        point, reason = exact_parcel_point(feature, number, region=cad_region)
    else:
        point, reason = _point(feature, cad_region, first.kind)
    if point is None:
        return done("evidence_missing", reason)
    row.update(precision="OBJECT", point=point, geometry_cadastral_number=number)
    return done("usable", reason)


def audit_bundle(*, source: str, external_id: str, description: str, region_code: str | None,
                 receipts: dict[str, dict], now: datetime,
                 building_links: dict[str, dict[str, str]] | None = None) -> dict:
    """Return separate candidates, never a selected/averaged publication point."""
    if source in PAUSED:
        raise ValueError("Paused source excluded from audit")
    if not source or not external_id or now.tzinfo is None:
        raise ValueError("Exact publication identity and aware audit timestamp required")
    mentions = extract_mentions(description)
    groups: dict[str, list[Mention]] = {}
    for i, mention in enumerate(mentions):
        key = mention.cadastral_number or f"address-only:{i}"
        groups.setdefault(key, []).append(mention)
    candidates = [_candidate(group, receipts, now, region_code) for group in groups.values()]
    for candidate in candidates:
        number = candidate["cadastral_number"]
        if (candidate["kind"] not in {"apartment", "premise"} or candidate["status"] != "evidence_missing"
                or candidate["reason"] not in {"object_geometry_missing", "premise_boundary_unproven"}):
            continue
        link = (building_links or {}).get(number)
        if not isinstance(link, dict):
            continue
        building, fragment = link.get("building"), link.get("fragment")
        if not isinstance(building, str) or not isinstance(fragment, str) or not _explicit_building_link(fragment, number, building):
            continue
        status, feature, _ = _saved_feature(receipts.get(building), building, now)
        if status != "usable" or feature is None:
            continue
        meta = _metadata(feature)
        if meta["kind"] != "building" or region_code_from_cadastral_number(building) != region_code_from_cadastral_number(number):
            continue
        if not candidate["address"] or not meta["address"] or address_precision_rejection(candidate["address"], meta["address"]):
            continue
        if not whole_locality_match(expected_locality_name(candidate["address"]), meta["address"]):
            continue
        point, _ = _point(feature, region_code_from_cadastral_number(building), "building")
        if point:
            candidate.update(status="usable", reason="explicit_building_link_only", precision="BUILDING",
                             point=point, geometry_cadastral_number=building, building_link_evidence=fragment, building_link_sha256=hashlib.sha256(fragment.encode()).hexdigest(),
                             building_provider_checked_at=receipts[building].get("checked_at_utc"),
                             building_provider_evidence_sha256=receipts[building].get("response_sha256"))
    return {
        "audited_at": now.astimezone(timezone.utc).isoformat(), "source": source, "external_id": external_id,
        "input_field": "description", "input_sha256": hashlib.sha256(description.encode()).hexdigest(),
        "method": "offline_compound_role_and_saved_nspd_receipt", "publication_count": 1,
        "object_candidates": sum(c["role"] not in {"quarter", "neighbor", "encumbrance", "non_asset"} for c in candidates),
        "status_counts": dict(Counter(c["status"] for c in candidates)),
        "candidates": candidates, "selected_point": None,
    }

def trace_processed_cadastres(*, processed_numbers: list[str], source_description: str,
                              processed_description: str, source_structured_fields: dict[str, Any]) -> dict:
    """Trace derived numbers to retained evidence, without declaring them valid GEO.

    source_structured_fields is a caller-whitelisted set of exact source-card
    fields, not arbitrary nested recommendation/document data. Returned rows
    include hashes and roles, never description fragments or addresses.
    """
    normalized = extract_cadastral_numbers("; ".join(str(item) for item in processed_numbers))
    source_mentions = extract_mentions(source_description)
    processed_mentions = extract_mentions(processed_description)
    rows = []
    for number in normalized:
        source_matches = [m for m in source_mentions if m.cadastral_number == number]
        processed_matches = [m for m in processed_mentions if m.cadastral_number == number]
        structured = sorted(key for key, val in source_structured_fields.items()
                            if number in extract_cadastral_numbers(str(val or "")))
        sources = [m for m in source_matches if m.role in {"asset", "share"} and m.reason is None]
        signatures = {(m.kind, m.role, m.address, m.area_m2, m.share) for m in source_matches}
        if sources and len(signatures) == 1:
            origin = "source_role_clause_retained"
        elif source_matches:
            origin = "source_description_contains_unbound_or_excluded_number"
        elif structured:
            origin = "source_structured_value_without_role"
        elif processed_matches:
            origin = "processed_description_only"
        else:
            origin = "legacy_source_evidence_missing"
        rows.append({
            "number_sha256": hashlib.sha256(number.encode()).hexdigest(),
            "origin": origin,
            "source_mentions": [
                {"role": m.role, "kind": m.kind, "address_present": bool(m.address), "area_present": m.area_m2 is not None,
                 "fragment_sha256": hashlib.sha256(m.fragment.encode()).hexdigest(), "reason": m.reason}
                for m in source_matches
            ],
            "source_structured_fields": structured,
            "processed_mention_count": len(processed_matches),
            "verified_geometry": False,
        })
    return {"processed_number_links": len(normalized), "counts": dict(Counter(row["origin"] for row in rows)),
            "source_description_sha256": hashlib.sha256(source_description.encode()).hexdigest(),
            "processed_description_sha256": hashlib.sha256(processed_description.encode()).hexdigest(),
            "rows": rows}
