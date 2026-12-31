"""Exact individual asset points for a compound publication, never a lot centroid."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.regions import normalize_region_code, region_code_from_cadastral_number
from bankrotai.services.cadastral_bundle_audit import PAUSED, audit_bundle
from bankrotai.services.geo_bundle_review import numbers


def build_asset_canary(row: Any, source: Any, receipts: dict[str, dict],
                       *, now: datetime) -> dict[str, Any]:
    """Bind distinct object proofs to a still-current native publication."""
    result: dict[str, Any] = {"lot_id": row.id, "status": "blocked", "objects": [],
                              "publication_point": None, "queue_tasks_created": 0}
    if (row.source_system in PAUSED or not row.source_system or not row.external_id
            or source.processed_lot_id != row.id or source.source_system != row.source_system
            or source.external_id != row.external_id or row.is_archived or row.duplicate_of_id
            or row.auction_status not in {"active", "scheduled"} or not source.is_active
            or source.is_archived or row.address or source.address or row.cadastral_number
            or source.cadastral_number or row.current_geo_lat is not None
            or row.current_geo_lon is not None):
        return {**result, "reason": "current_publication_identity_or_input_changed"}
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    cadastres = numbers(row.cadastral_numbers)
    if len(cadastres) < 2 or cadastres != numbers(raw.get("cadastral_numbers")):
        return {**result, "reason": "source_projection_array_mismatch"}
    region = normalize_region_code(source.region_code or row.region_code)
    if (not region or (row.region_code and normalize_region_code(row.region_code) != region)
            or any(region_code_from_cadastral_number(number) != region for number in cadastres)):
        return {**result, "reason": "source_projection_region_mismatch"}
    # First establish all native roles independently of any registry result.
    # A provider response must never make an ambiguous source role eligible.
    native = audit_bundle(source=source.source_system, external_id=source.external_id,
                          description=source.description or "", region_code=region,
                          receipts={}, now=now)
    candidates = {candidate["cadastral_number"]: candidate for candidate in native["candidates"]}
    if set(candidates) != cadastres or any(c["role"] != "asset"
            or c["kind"] not in {"land", "building"}
            or c["reason"] != "saved_nspd_receipt_missing" for c in candidates.values()):
        return {**result, "reason": "individual_asset_roles_unverified"}
    # Then evaluate time-bounded independent registry geometry per exact object.
    audited = audit_bundle(source=source.source_system, external_id=source.external_id,
                           description=source.description or "", region_code=region,
                           receipts=receipts, now=now)
    candidates = {candidate["cadastral_number"]: candidate for candidate in audited["candidates"]}
    objects = []
    for number in sorted(cadastres):
        candidate = candidates[number]
        verified = (candidate["status"] == "usable" and candidate["precision"] == "OBJECT"
                    and candidate["geometry_cadastral_number"] == number)
        objects.append({"cadastral_number": number, "kind": candidate["kind"],
                        "status": candidate["status"], "reason": candidate["reason"],
                        "precision": "OBJECT" if verified else None,
                        "point": candidate["point"] if verified else None,
                        "receipt_sha256": candidate["provider_evidence_sha256"] if verified else None,
                        "checked_at": candidate["provider_checked_at"] if verified else None})
    count = sum(item["point"] is not None for item in objects)
    return {**result, "status": "all_objects_verified" if count == len(objects)
            else "partial_objects_verified" if count else "awaiting_object_evidence",
            "source_system": source.source_system, "external_id": source.external_id,
            "source_lot_id": source.id, "source_seen_at": str(source.last_seen_at),
            "source_description_sha256": audited["input_sha256"],
            "objects": objects, "verified_objects": count}


def selected_asset_canaries(session: Any, lot_ids: list[int], receipts: dict[str, dict],
                            *, now: datetime) -> list[dict[str, Any]]:
    """Bounded exact-ID read-only entrypoint. No network, no pending queue writes."""
    if not lot_ids or len(lot_ids) > 10 or min(lot_ids) < 1 or len(set(lot_ids)) != len(lot_ids):
        raise ValueError("Expected 1..10 distinct lot IDs")
    output = []
    for lot_id in sorted(lot_ids):
        row = session.get(ProcessedLot, lot_id)
        if row is None or row.source_system in PAUSED:
            output.append({"lot_id": lot_id, "status": "blocked", "reason": "source_unavailable"})
            continue
        sources = list(session.scalars(select(SourceLot).where(
            SourceLot.processed_lot_id == lot_id, SourceLot.source_system == row.source_system,
            SourceLot.external_id == row.external_id,
        )))
        if len(sources) != 1:
            output.append({"lot_id": lot_id, "status": "blocked", "reason": "source_identity_unverified"})
            continue
        output.append(build_asset_canary(row, sources[0], receipts, now=now))
    return output
