"""Offline publication-to-publication cadastral GEO reuse proof predicates.

A donor point is not an independent authority. This module distinguishes a
stock-cache replay candidate from a donor with insufficient evidence; it
never selects, persists or schedules a coordinate.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from typing import Any

from bankrotai.regions import region_code_from_cadastral_number
from bankrotai.services.geo_cache_contract import CACHE_CONTRACT

_HEX = re.compile(r"^[0-9a-f]{64}$", re.I)
_ALLOWED_ROLES = {"land", "building"}


def _stamp(value: Any) -> datetime | None:
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    # Database observations are UTC-naive by schema; portable receipt stamps
    # are normally aware. Convert without using the machine's local timezone.
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def _point(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, list) or len(value) != 2:
        return None
    lat, lon = value
    if any(type(x) not in (float, int) or not math.isfinite(x) for x in (lat, lon)):
        return None
    return (float(lat), float(lon)) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def _sha(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


def _single_role(record: dict, cadastre: str) -> str | None:
    if (record.get("primary_cadastre") != cadastre or record.get("cadastres") != [cadastre]
            or record.get("source_cadastres") != [cadastre]):
        return None
    roles = {r.get("role") for r in record.get("source_role_receipts", [])
             if isinstance(r, dict) and r.get("kn") == cadastre
             and _sha(r.get("evidence_fragment_sha256"))}
    return next(iter(roles)) if len(roles) == 1 else None


def _source_ok(record: dict) -> bool:
    return bool(record.get("exact_source_identity") and record.get("native_identity_verified")
                and record.get("source_active") and not record.get("source_archived")
                and record.get("active") and not record.get("archived")
                and record.get("duplicate_of_id") is None
                and record.get("source_sale_eligible") is not False
                and not record.get("region_conflict")
                and not record.get("primary_asset_conflict")
                and record.get("source_address_conflict") is False)


def assess_reuse(target: dict, donor: dict, cache_rows: list[dict], *, now: datetime) -> str:
    """Return a conservative review reason, not permission to copy a point."""
    number = target.get("primary_cadastre")
    if not isinstance(number, str) or not region_code_from_cadastral_number(number):
        return "target_cadastre_unverified"
    if (target.get("current_point") is not None or target.get("partial_point")
            or not _source_ok(target) or not _source_ok(donor)):
        return "publication_or_native_identity_unverified"
    if target.get("source_system") == donor.get("source_system"):
        return "not_cross_source"
    target_role = _single_role(target, number)
    donor_role = _single_role(donor, number)
    if target_role not in _ALLOWED_ROLES or target_role != donor_role:
        return "exact_single_asset_role_unverified"
    region = region_code_from_cadastral_number(number)
    if any(r.get("region_code") != region or r.get("source_region_code") != region
           for r in (target, donor)):
        return "region_unverified"
    if (number in target.get("conflict_kn", []) or
            not (target.get("unique_point_flags") or {}).get("priority_same_region_unflagged_unique_point")):
        return "same_cadastre_conflicting_or_unproven_point_group"
    point = _point(donor.get("current_point"))
    if (point is None or donor.get("needs_geo_check") is not False
            or donor.get("current_geo_source") != "nspd" or donor.get("current_geo_confidence") != "high"
            or not donor.get("geo_input_hash_matches")):
        return "donor_current_point_unverified"
    snap = donor.get("snapshot")
    if (not isinstance(snap, dict) or donor.get("current_snapshot_match_count") != 1
            or snap.get("source") != "nspd" or snap.get("method") != "cadastral"
            or snap.get("confidence") != "high" or snap.get("cadastral_number") != number
            or not snap.get("query_is_exact_cadastre") or not snap.get("current_point_matches")
            or not snap.get("source_identity_matches") or not snap.get("source_lot_id_matches")
            or not snap.get("source_input_hash_matches") or _point(snap.get("point")) != point):
        return "exact_current_snapshot_unverified"
    field_matches = snap.get("current_source_field_matches")
    if not isinstance(field_matches, dict) or not field_matches.get("cadastral_number") or not all(field_matches.values()):
        return "donor_native_field_drift_or_unproven"
    # A cadastral address-derived point or an apartment building centroid is
    # not an exact parcel/building contour. This review never changes precision.
    if (snap.get("type") not in {"Polygon", "MultiPolygon"}
            or snap.get("has_boundary") is not True or not _sha(snap.get("geometry_sha256"))):
        return "donor_exact_object_boundary_unproven"
    valid = []
    current = _stamp(now)
    for entry in cache_rows:
        if (entry.get("kn") != number or entry.get("contract") != CACHE_CONTRACT
                or entry.get("source") != "nspd" or entry.get("confidence") != "high"
                or not entry.get("exact_returned_kn")):
            continue
        observed,expires = _stamp(entry.get("observed_at")), _stamp(entry.get("expires_at"))
        if not observed or not expires or current is None or not observed <= current < expires:
            continue
        valid.append(entry)
    if not valid:
        return "fresh_exact_stock_cache_missing"
    # A differing fresh cache entry is a conflict, even if one entry matches.
    if any(_point(entry.get("point")) != point
           or entry.get("geometry_type") != snap.get("type")
           or entry.get("geometry_sha256") != snap.get("geometry_sha256") for entry in valid):
        return "fresh_cache_point_or_boundary_conflict"
    return "candidate_for_stock_cache_replay_with_independent_final_validation"
