"""Offline publication-to-publication cadastral GEO reuse proof predicates.

A donor point is not an independent authority. This module distinguishes a
stock-cache replay candidate from a donor with insufficient evidence; it
never selects, persists or schedules a coordinate.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from bankrotai.regions import region_code_from_cadastral_number, region_code_from_text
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

def plan_native_parcel_handoff(
    target: dict, donor: dict, cache_rows: list[dict], receipt: dict | None, *, now: datetime,
) -> dict[str, Any]:
    """Bind a future retained native receipt; still not permission to save.

    Only read-only evidence from the trusted current source/donor/cache
    snapshot is accepted. Historic normalized cache geometry cannot become
    a native response receipt. This planner has no access to the database,
    network, queues or a geometry transformation. The resulting fingerprint
    binds the exact inputs for a subsequent independent, stock dry-run.
    """
    candidate = assess_reuse(target, donor, cache_rows, now=now)
    if candidate != "candidate_for_stock_cache_replay_with_independent_final_validation":
        return {"status": "blocked", "reason": candidate}
    number = target["primary_cadastre"]
    if _single_role(target, number) != "land" or _single_role(donor, number) != "land":
        return {"status": "blocked", "reason": "handoff_only_exact_parcel"}
    snapshots = donor.get("snapshot")
    if not isinstance(snapshots, dict) or not isinstance(receipt, dict):
        return {"status": "blocked", "reason": "native_response_receipt_missing"}
    for row in (target, donor):
        if (
            type(row.get("processed_id")) is not int or type(row.get("source_id")) is not int
            or not _sha(row.get("source_input_sha256")) or not _sha(row.get("geo_input_hash"))
            or row.get("geo_input_hash") != row.get("recomputed_geo_input_hash")
            or not row.get("geo_input_hash_matches") or not _sha(row.get("external_id_sha256"))
        ):
            return {"status": "blocked", "reason": "frozen_source_or_projection_identity_missing"}
    if target["processed_id"] == donor["processed_id"] or target["source_id"] == donor["source_id"]:
        return {"status": "blocked", "reason": "distinct_publications_required"}
    if snapshots.get("source_input_sha256") != donor["source_input_sha256"]:
        return {"status": "blocked", "reason": "native_donor_snapshot_source_input_mismatch"}
    if type(snapshots.get("id")) is not int:
        return {"status": "blocked", "reason": "exact_snapshot_id_missing"}
    digest = receipt.get("response_sha256")
    if not _sha(digest) or snapshots.get("verified_response_sha256") != digest:
        return {"status": "blocked", "reason": "native_response_digest_not_bound_to_donor"}
    if (
        not isinstance(receipt.get("response_base64"), str)
        or len(receipt["response_base64"]) > 12_000_000
    ):
        return {"status": "blocked", "reason": "native_response_size_or_body_missing"}
    checked = receipt.get("checked_at_utc")
    source_url = receipt.get("source_url")
    if (
        not isinstance(source_url, str) or len(source_url) > 2048
        or source_url != snapshots.get("primary_source_url")
        or not isinstance(checked, str) or checked != snapshots.get("primary_checked_at_utc")
    ):
        return {"status": "blocked", "reason": "native_response_provenance_not_bound_to_donor"}
    try:
        endpoint = urlsplit(source_url)
        query = parse_qs(endpoint.query)
        if (
            endpoint.scheme != "https" or endpoint.hostname != "nspd.gov.ru"
            or endpoint.username or endpoint.password or endpoint.port not in (None, 443)
            or endpoint.fragment or endpoint.path != "/api/geoportal/v2/search/geoportal"
            or query.get("query") != [number] or query.get("thematicSearchId") != ["1"]
        ):
            return {"status": "blocked", "reason": "native_response_endpoint_mismatch"}
    except ValueError:
        return {"status": "blocked", "reason": "native_response_endpoint_invalid"}
    # Reuse the existing exact receipt checker; it checks time, SHA of the raw
    # response and exactly one matching feature. Never reconstruct receipt bytes
    # from cache geometry. A parcel role/geometry isn't proven by this alone.
    from bankrotai.services.cadastral_bundle_audit import _metadata, _saved_feature
    from bankrotai.services.cadastral_identity import is_nspd_address_point

    state, feature, reason = _saved_feature(receipt, number, now)
    if state != "usable" or not isinstance(feature, dict):
        return {"status": "blocked", "reason": reason}
    meta = _metadata(feature)
    if is_nspd_address_point(feature) or meta.get("kind") != "land":
        return {"status": "blocked", "reason": "native_response_parcel_role_unproven"}
    if region_code_from_text(meta.get("address")) not in (None, target["region_code"]):
        return {"status": "blocked", "reason": "native_response_region_conflict"}
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict) or geometry.get("type") not in {"Polygon", "MultiPolygon"}:
        return {"status": "blocked", "reason": "native_response_parcel_boundary_missing"}
    # Bind the exact normalized cache candidates, not a selected first row.
    relevant = [entry for entry in cache_rows if entry.get("kn") == number]
    if not relevant or any(not _sha(entry.get("cache_key_sha256")) for entry in relevant):
        return {"status": "blocked", "reason": "cache_identity_not_retained"}
    keys = sorted(entry["cache_key_sha256"] for entry in relevant)
    if len(keys) != len(set(keys)):
        return {"status": "blocked", "reason": "duplicate_cache_identity"}
    # Bind freshness, content and every peer entry, without exposing coords.
    # A recycled cache key or revised observation must invalidate the plan.
    cache_evidence = sorted(
        ({"cache_key_sha256": entry["cache_key_sha256"],
          "content_sha256": hashlib.sha256(json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}
         for entry in relevant), key=lambda e: e["cache_key_sha256"])
    def identity(row: dict) -> dict:
        return {key: row[key] for key in (
            "processed_id", "source_id", "source_system", "external_id_sha256",
            "source_input_sha256", "geo_input_hash",
        )}
    binding = {
        "contract": "native-parcel-handoff-v1",
        "kn": number,
        "target": identity(target),
        "donor": identity(donor),
        "donor_snapshot_id": snapshots["id"],
        "donor_normalized_geometry_sha256": snapshots["geometry_sha256"],
        "primary_response_sha256": digest,
        "primary_checked_at_utc": checked,
        "primary_source_url_sha256": hashlib.sha256(source_url.encode()).hexdigest(),
        "cache_key_sha256s": keys,
        "cache_evidence": cache_evidence,
    }
    return {
        "status": "native_receipt_bound_pending_independent_validation",
        "binding_sha256": hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "binding": binding,
        "required_validations": [
            "independent_exact_source_single_asset_scope",
            "independent_parcel_geometry_crs_and_interior_point",
            "exact_normalized_geometry_and_point_match",
            "stock_cache_input_and_final_save_guard_dry_run",
            "live_input_and_provenance_revalidation_under_existing_lock",
        ],
        "points_written": 0,
        "network_requests": 0,
        "queue_tasks_created": 0,
    }
