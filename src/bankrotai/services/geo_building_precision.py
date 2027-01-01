"""Proof-bound, explicit building-only points for genuine unit sales."""
from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from sqlalchemy import String, case, cast, func, select
from sqlalchemy.orm import object_session

from bankrotai.db import SourceLot
from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.regions import normalize_region_code, region_code_from_text
from bankrotai.services.geo_feature_precision import (
    expected_locality_name, normalize_house, property_number, property_street,
)
from bankrotai.services.property_address_evidence import (
    conflicting_asset_address_claims, extract_asset_property_address,
)

BUILDING = "building"
ANCILLARY_BUILDINGS = {"garage", "garages", "shed", "roof", "carport", "barn", "hut", "no"}
_UNIT_SUBJECT = re.compile(
    r"^\s*(?:лот\s*№?\s*\d+\s*[:.]?\s*)?"
    r"(?:квартира|жилое\s+помещение|нежилое\s+помещение|"
    r"недвижимое\s+имущество\s*\((?:одно|двух|тр[её]х|четыр[её]х)комнатная\s+квартира)\b", re.I,
)
_OTHER_ASSET = re.compile(
    r"\b(?:земельн\w*\s+участ\w*|гараж\w*|машино[- ]?мест\w*|"
    r"(?:и|вместе\s+с|также|совместно\s+с)\s+(?:здани\w*|квартир\w*|(?:не)?жил\w*\s+помещени\w*)|"
    r"в\s+состав\s+лота\s+вход\w*|имущественн\w*\s+комплекс|комплект\s+имущества)\b"
    r"|(?:[,;]|\b(?:и|также|совместно\s+с)\s+)\s*(?:\d+[.)]?\s+)?"
    r"(?:квартир\w*|(?:не)?жил\w*\s+помещени\w*|автомобил\w*|оборудовани\w*|мебел\w*)\b",
    re.I,
)
CADASTRAL_PATTERN = r"\b\d{1,2}\s*:\s*\d{1,3}\s*:\s*\d{3,10}\s*:\s*\d+"
_CADASTRAL_MENTION = re.compile(CADASTRAL_PATTERN, re.I)
MAX_RAW_PROOF_TEXT = 128_000
MAX_RAW_PROOF_NODES = 2_048


def unit_subject(lot: object) -> bool:
    return bool(_UNIT_SUBJECT.match(getattr(lot, "title", None) or ""))


def photon_native_feature(feature: dict[str, Any]) -> dict[str, Any]:
    """Retain only the native fields relevant to independent building validation."""
    props = feature.get("properties") or {}
    geometry = feature.get("geometry") or {}
    allowed = ("osm_id", "osm_type", "osm_key", "osm_value", "type", "countrycode",
               "state", "city", "town", "village", "hamlet", "locality", "district",
               "county", "municipality", "street", "housenumber")
    return {"properties": {key: props[key] for key in allowed if key in props},
            "geometry": {"type": geometry.get("type"), "coordinates": geometry.get("coordinates")}}


def _same_building(address: str | None, other: str | None) -> bool:
    locality = expected_locality_name(address)
    street = property_street(address)
    house = property_number(address)
    return bool(locality and street and house and other
                and locality == expected_locality_name(other)
                and street == property_street(other) and house == property_number(other))


def _raw_conflict(raw) -> bool:
    """Bounded inspection of exact retained source data, including nested descriptions."""
    stack = [raw]
    nodes, chars = 0, 0
    while stack:
        current = stack.pop()
        nodes += 1
        if nodes > MAX_RAW_PROOF_NODES:
            return True
        if isinstance(current, dict):
            if 2 * len(current) + nodes + len(stack) > MAX_RAW_PROOF_NODES:
                return True
            stack.extend(current.keys())
            stack.extend(current.values())
        elif isinstance(current, (list, tuple)):
            if len(current) + nodes + len(stack) > MAX_RAW_PROOF_NODES:
                return True
            stack.extend(current)
        elif isinstance(current, str):
            chars += len(current)
            if chars > MAX_RAW_PROOF_TEXT or _CADASTRAL_MENTION.search(current) or _OTHER_ASSET.search(current):
                return True
    return False


def _has_cadastre_or_mixed(lot, raw=None):
    text = f"{lot.title or ''} {lot.description or ''} {lot.address or ''}"
    if (getattr(lot, "cadastral_number", None) or getattr(lot, "cadastral_numbers", None)
            or extract_cadastral_numbers(text) or _CADASTRAL_MENTION.search(text)
            or _OTHER_ASSET.search(text)):
        return True
    if raw:
        if _raw_conflict(raw):
            return True
        for card in (raw, raw.get("raw")):
            if isinstance(card, dict) and any(card.get(k) for k in (
                    "cadastral_numbers", "cadastral_number", "cadastralNumber", "cadastrals", "cadNumber")):
                return True
    return False


def _exact_source_detail(owner, raw):
    if (raw.get("detail_identity_verified") is True
            and raw.get("detail_external_id") == owner.external_id):
        return True
    if (owner.source_system == "sistematorg.com"
            and raw.get("individual_lot_identity_verified") is True
            and raw.get("per_lot_detail_verified") is True
            and raw.get("is_property_lot") is True):
        return owner.external_id == f"sistematorg.com:{raw.get('trade_id')}:{raw.get('lot_id')}"
    return False


def _locality_key(value):
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def unique_native_building(scored, selected, address, expected_region):
    """Refuse a building proof when returned exact features disagree."""
    from types import SimpleNamespace
    def identity(feature):
        record = photon_native_feature(feature)
        coordinates = record["geometry"].get("coordinates") or []
        if not isinstance(coordinates, (tuple, list)) or len(coordinates) != 2:
            return None
        props = record["properties"]
        region = expected_region or normalize_region_code(str(props.get("state") or ""))
        lot = SimpleNamespace(address=address, region_code=region, region_name=None)
        result = SimpleNamespace(lat=coordinates[1], lon=coordinates[0])
        if _feature_matches(lot, result, record):
            return props["osm_type"], props["osm_id"], tuple(coordinates)
        return None
    chosen = identity(selected)
    if chosen is None:
        return False
    return {value for _score, _rank, feature in scored if (value := identity(feature)) is not None} == {chosen}


def _feature_matches(lot, result, feature):
    if not isinstance(feature, dict):
        return False
    props, geometry = feature.get("properties"), feature.get("geometry")
    if not isinstance(props, dict) or not isinstance(geometry, dict):
        return False
    osm_id = props.get("osm_id")
    osm_value = props.get("osm_value")
    if (not isinstance(osm_id, int) or isinstance(osm_id, bool) or osm_id <= 0
            or props.get("osm_type") not in {"N", "W", "R"}
            or props.get("osm_key") != "building" or props.get("type") != "house" or not isinstance(osm_value, str) or not osm_value.strip()
            or osm_value.casefold().strip() in ANCILLARY_BUILDINGS
            or str(props.get("countrycode") or "").upper() != "RU"
            or geometry.get("type") != "Point"
            or geometry.get("coordinates") != [result.lon, result.lat]):
        return False
    region = normalize_region_code(lot.region_code)
    if (not region or normalize_region_code(str(props.get("state") or "")) != region
            or any(value and value != region for value in (
                region_code_from_text(lot.address), normalize_region_code(lot.region_name),
            ))):
        return False
    locality = expected_locality_name(lot.address)
    street = property_street(lot.address)
    house = property_number(lot.address)
    observed_locality = next((props.get(key) for key in ("city", "town", "village", "hamlet", "locality") if props.get(key)), None)
    return bool(locality and street and house
                and _locality_key(locality) == _locality_key(observed_locality)
                and property_street(str(props.get("street") or "")) == street
                and normalize_house(str(props.get("housenumber") or "")) == house)


def building_precision_rejection(lot, result) -> str | None:
    """Validate and mark a fresh/cached native Photon building result at save time.

    Never add a building-only claim to an existing mapped point, a cadastral
    object, or a source whose exact offer and address cannot be reverified.
    """
    if result.source != "photon":
        return "building_provider_unverified" if result.confidence == BUILDING else None
    if not unit_subject(lot):
        return "building_unit_subject_unverified" if result.confidence == BUILDING else None
    if result.cadastral_number or result.geometry_json or result.has_boundary or _has_cadastre_or_mixed(lot):
        return "building_cadastral_or_mixed"
    if (lot.auction_status not in {"active", "scheduled"} or lot.is_archived or lot.duplicate_of_id is not None):
        return "building_source_not_current"
    if lot.current_geo_lat is not None or lot.current_geo_lon is not None:
        return "building_existing_point"
    session = object_session(lot)
    if session is None:
        return "building_source_unverified"
    from bankrotai.services.geo_building_projection import SourceRawProofDigest

    # Read the raw SQL value and its digest in the same locked row. Do not
    # derive a proof from a potentially stale identity-map or dirty ORM value.
    raw_column = SourceLot.raw_data
    digest = case((func.length(cast(raw_column, String)) <= MAX_RAW_PROOF_TEXT,
                   SourceRawProofDigest(raw_column)), else_=None)
    found = session.execute(select(SourceLot, raw_column, digest).where(
        SourceLot.processed_lot_id == lot.id, SourceLot.source_system == lot.source_system,
        SourceLot.external_id == lot.external_id, SourceLot.is_active.is_(True), SourceLot.is_archived.is_(False),
    ).with_for_update()).one_or_none()
    owner, raw, raw_digest = found if found is not None else (None, {}, None)
    if (not owner or owner.source_status not in {"active", "scheduled"}
            or not isinstance(raw, dict) or not _exact_source_detail(owner, raw)
            or raw.get("source_sale_eligibility") is False
            or lot.category not in {"apartment", "living", "commercial_room", "real_estate"}
            or owner.title != lot.title or owner.description != lot.description
            or owner.address != lot.address or owner.region_code != lot.region_code
            or (owner.region_name and normalize_region_code(owner.region_name) != normalize_region_code(lot.region_code))
            or _has_cadastre_or_mixed(owner, raw)
            or conflicting_asset_address_claims(title=owner.title, description=owner.description)):
        return "building_source_unverified"
    from bankrotai.services.map_property_eligibility import map_property_eligible
    nested_raw = raw.get("raw")
    original = nested_raw if isinstance(nested_raw, dict) else {}
    if not map_property_eligible({"identity_source_system": owner.source_system,
            "identity_external_id": owner.external_id, "title": owner.title, "description": owner.description,
            "category": owner.category, "address": owner.address, "auction_type": owner.auction_type,
            "source_transaction": raw.get("typeTransaction"), "official_transaction": original.get("typeTransaction"),
            "source_sale_eligible": raw.get("source_sale_eligibility")}):
        return "building_source_not_sale_property"
    native_address = extract_asset_property_address(title=owner.title, description=owner.description)
    region = normalize_region_code(lot.region_code)
    if (not _same_building(lot.address, native_address) or not _same_building(lot.address, result.query)
            or any(value and value != region for value in (
                region_code_from_text(native_address), region_code_from_text(result.query)))):
        return "building_asset_address_unverified"
    info = result.info if isinstance(result.info, dict) else {}
    confidence = info.get("provider_confidence") if result.confidence == BUILDING else result.confidence
    feature = info.get("photon_native_feature")
    if (confidence not in {"high", "medium"} or info.get("photon_building_unique") is not True
            or not _feature_matches(lot, result, feature)):
        return "building_native_feature_unverified"
    from bankrotai.services.geo_backfill import geo_input_hash

    # Only the digest is stored; changed raw evidence needs revalidation.
    if not isinstance(raw_digest, str) or len(raw_digest) != 64:
        return "building_source_raw_unverified"

    result.info = {**info, "precision": BUILDING, "provider_confidence": confidence,
                   "building_geo_input_hash": geo_input_hash(lot),
                   "building_source_raw_sha256": raw_digest,
                   "building_validated_native": deepcopy(feature),
                   "building_category": lot.category, "building_source_category": owner.category,
                   "building_source_region_name": owner.region_name,
                   "building_source_auction_type": owner.auction_type,
                   "building_source_transaction": raw.get("typeTransaction"),
                   "building_official_transaction": original.get("typeTransaction"),
                   "building_source_external_id": owner.external_id, "building_source_lot_id": owner.id}
    result.confidence = BUILDING
    return None
