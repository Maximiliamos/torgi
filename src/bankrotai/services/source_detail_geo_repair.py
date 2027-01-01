from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import select

from bankrotai.db import CanonicalLot, GeoFailure, ProcessedLot, SourceLot, utc_now
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.logic import normalize_region_code


_MAX_DETAIL_REPAIRS = 20


def _cadastral_region(value: str | None) -> str | None:
    text = str(value or "").strip()
    head = text.split(":", 1)[0] if ":" in text else ""
    return normalize_region_code(head) if head.isdigit() else None


def _property_conflict(current: ProcessedLot, detail: NormalizedLot) -> str | None:
    from bankrotai.services.exact_primary_nonproperty import (
        candidate_primary_nonproperty, verified_primary_nonproperty,
    )
    if verified_primary_nonproperty(detail):
        return "source_property_mismatch"
    if candidate_primary_nonproperty(detail):
        return "source_primary_subject_unverified"
    raw = detail.raw_data if isinstance(detail.raw_data, dict) else {}
    detail_numbers = raw.get("cadastral_numbers") or []
    if not isinstance(detail_numbers, (list, tuple)):
        detail_numbers = [detail_numbers]
    stored = set(extract_cadastral_numbers("; ".join(str(x) for x in (
        current.cadastral_number, *(current.cadastral_numbers or []),
    ) if x)))
    fresh = set(extract_cadastral_numbers("; ".join(str(x) for x in (
        detail.cadastral_number, *detail_numbers,
    ) if x)))
    if len(stored | fresh) > 1:
        # Keep a compound or conflicting sale for object-level review. A
        # lot-wide address cannot safely fill an individual object's input.
        return "multiple_or_conflicting_property_identities"
    if detail.cadastral_number and not extract_cadastral_numbers(detail.cadastral_number):
        return "invalid_cadastral_number"
    return None


def _exact_apartment_conflict(session, current, detail, source=None):
    """Recheck primary source identity for this narrow title repair."""
    from bankrotai.services.exact_asset_subject import primary_apartment_cadastre, primary_apartment_claim_agrees
    number = detail.raw_data.get("primary_apartment_cadastre_verified")
    if not number:
        return ("primary_apartment_detail_identity_unverified"
                if primary_apartment_cadastre(detail) else None)
    if source is None:
        source = session.scalar(select(SourceLot).where(
            SourceLot.processed_lot_id == current.id,
            SourceLot.source_system == detail.source_system,
            SourceLot.external_id == detail.external_id,
        ).limit(1))
    if (source is None or source.source_system != detail.source_system
            or source.external_id != detail.external_id or source.is_archived or not source.is_active
            or not primary_apartment_claim_agrees(source, number)
            or not primary_apartment_claim_agrees(current, number)):
        return "primary_apartment_source_identity_unverified"
    region = _cadastral_region(number)
    source_raw = source.raw_data or {}
    evidence = set(extract_cadastral_numbers(f"{source.title} {source.description}"))
    if (not region or evidence != {number}
            or source_raw.get("individual_lot_identity_verified") is not True
            or source_raw.get("per_lot_detail_verified") is not True
            or any(value and value != number for value in (
                source.cadastral_number, *(source_raw.get("cadastral_numbers") or [])))
            or any(value and value != region for value in (source.region_code, current.region_code))):
        return "primary_apartment_source_identity_conflict"
    canonical = session.get(CanonicalLot, source.canonical_lot_id)
    if canonical is not None and (
        (canonical.cadastral_number and canonical.cadastral_number != number)
        or (canonical.region_code and canonical.region_code != region)
    ):
        return "primary_apartment_canonical_identity_conflict"
    return None


def _bounded_pairs(
    details: Iterable[tuple[int, NormalizedLot]],
) -> list[tuple[int, NormalizedLot]]:
    from bankrotai.services.exact_asset_subject import normalize_exact_apartment_detail

    pairs = [(int(lot_id), normalize_exact_apartment_detail(detail)) for lot_id, detail in details]
    if not pairs:
        raise ValueError("At least one exact detail repair is required")
    if len(pairs) > _MAX_DETAIL_REPAIRS:
        raise ValueError(f"Source-detail GEO repair is bounded to {_MAX_DETAIL_REPAIRS} exact lots")
    ids = [lot_id for lot_id, _detail in pairs]
    if any(value <= 0 for value in ids) or len(set(ids)) != len(ids):
        raise ValueError("Processed lot ids must be unique positive integers")
    return pairs


def source_detail_geo_repair_plan(
    session: Any,
    *,
    details: Iterable[tuple[int, NormalizedLot]],
) -> dict[str, Any]:
    """Validate exact source detail against persisted identity without writes."""
    pairs = _bounded_pairs(details)
    ids = [lot_id for lot_id, _detail in pairs]
    rows = {
        int(row.id): row
        for row in session.scalars(
            select(ProcessedLot).where(
                ProcessedLot.id.in_(ids),
                ProcessedLot.duplicate_of_id.is_(None),
                ProcessedLot.is_archived.is_(False),
                ProcessedLot.auction_status.in_(("active", "scheduled")),
                ProcessedLot.current_geo_lat.is_(None),
                ProcessedLot.current_geo_lon.is_(None),
                ProcessedLot.review_status.is_(None),
            )
        ).all()
    }
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for lot_id, detail in pairs:
        current = rows.get(lot_id)
        reason = None
        if current is None:
            reason = "persisted_lot_not_eligible"
        elif str(current.source_system or "") != str(detail.source_system or ""):
            reason = "source_system_mismatch"
        elif str(current.external_id or "") != str(detail.external_id or ""):
            reason = "external_id_mismatch"
        elif not detail.address and not detail.cadastral_number:
            reason = "detail_has_no_geo_input"
        elif conflict := _property_conflict(current, detail):
            reason = conflict
        elif exact_conflict := _exact_apartment_conflict(session, current, detail):
            reason = exact_conflict
        else:
            current_region = normalize_region_code(str(current.region_code or ""))
            detail_cad_region = _cadastral_region(detail.cadastral_number)
            if current_region and detail_cad_region and current_region != detail_cad_region:
                reason = "cadastral_region_mismatch"

        if reason:
            rejected.append({"lot_id": lot_id, "reason": reason})
            continue
        assert current is not None
        accepted.append({
            "lot_id": lot_id,
            "fill_address": not bool((current.address or "").strip()) and bool(detail.address),
            "fill_cadastral": not bool((current.cadastral_number or "").strip())
            and bool(detail.cadastral_number),
            "_detail": detail,
        })

    return {
        "selected": len(pairs),
        "eligible": len(accepted),
        "rejected": len(rejected),
        "lot_ids": [item["lot_id"] for item in accepted],
        "rejections": rejected,
        "_accepted": accepted,
    }


def repair_source_details_for_geo(
    session: Any,
    *,
    details: Iterable[tuple[int, NormalizedLot]],
    apply: bool = False,
) -> dict[str, Any]:
    """Fill missing GEO inputs from exact verified source details only."""
    plan = source_detail_geo_repair_plan(session, details=details)
    accepted = list(plan.pop("_accepted"))
    result = {
        **plan,
        "updated": 0,
        "addresses_filled": 0,
        "cadastres_filled": 0,
        "geo_requeued": 0,
    }
    if not apply or not accepted:
        return result

    session.expire_all()
    now = utc_now()
    ids = [int(item["lot_id"]) for item in accepted]
    processed = {
        int(row.id): row
        for row in session.scalars(select(ProcessedLot).where(ProcessedLot.id.in_(ids)).with_for_update()).all()
    }
    source_rows = {
        int(row.processed_lot_id): row
        for row in session.scalars(
            select(SourceLot).where(SourceLot.processed_lot_id.in_(ids))
        ).all()
        if row.processed_lot_id is not None
    }
    failures = {
        int(row.lot_id): row
        for row in session.scalars(select(GeoFailure).where(GeoFailure.lot_id.in_(ids))).all()
    }

    for item in accepted:
        lot_id = int(item["lot_id"])
        detail: NormalizedLot = item["_detail"]
        current = processed[lot_id]
        # Revalidate immutable identity in the write transaction.
        if (
            current.review_status is not None
            or current.is_archived
            or current.duplicate_of_id is not None
            or current.auction_status not in {"active", "scheduled"}
            or current.current_geo_lat is not None or current.current_geo_lon is not None
            or current.source_system != detail.source_system
            or current.external_id != detail.external_id
            or _property_conflict(current, detail) is not None
            or _exact_apartment_conflict(session, current, detail, source_rows.get(lot_id)) is not None
        ):
            continue

        before = {"address": current.address, "cadastral_number": current.cadastral_number,
                  "cadastral_numbers": list(current.cadastral_numbers or []),
                  "geo_input_hash": current.geo_input_hash, "needs_geo_check": current.needs_geo_check}
        changed = False
        if item["fill_address"] and not (current.address or "").strip() and detail.address:
            current.address = detail.address
            result["addresses_filled"] += 1
            changed = True
        if (
            item["fill_cadastral"]
            and not (current.cadastral_number or "").strip()
            and detail.cadastral_number
        ):
            current.cadastral_number = detail.cadastral_number
            if detail.cadastral_number not in (current.cadastral_numbers or []):
                current.cadastral_numbers = [
                    *(current.cadastral_numbers or []),
                    detail.cadastral_number,
                ]
            result["cadastres_filled"] += 1
            changed = True
            if (detail.raw_data.get("primary_apartment_cadastre_verified") == detail.cadastral_number
                    and not current.region_code):
                from bankrotai.regions import region_code_from_cadastral_number
                current.region_code = region_code_from_cadastral_number(detail.cadastral_number)
        if not changed:
            continue

        from bankrotai.logic import log_action
        log_action(session, "system", "source_detail_geo_inputs_refresh", "lot", str(lot_id), {
            "source_system": detail.source_system, "external_id": detail.external_id,
            "source_url": detail.source_url or detail.lot_url, "checked_at_utc": now.isoformat(),
            "before": before, "after": {"address": current.address,
                "cadastral_number": current.cadastral_number, "cadastral_numbers": current.cadastral_numbers},
        })

        current.needs_geo_check = True
        current.geo_input_hash = None
        current.last_update = now

        source = source_rows.get(lot_id)
        if (
            source is not None
            and source.source_system == detail.source_system
            and source.external_id == detail.external_id
        ):
            if not (source.address or "").strip() and detail.address:
                source.address = detail.address
            if not (source.cadastral_number or "").strip() and detail.cadastral_number:
                source.cadastral_number = detail.cadastral_number
            previous_raw = source.raw_data if isinstance(source.raw_data, dict) else {}
            detail_raw = detail.raw_data if isinstance(detail.raw_data, dict) else {}
            # A GEO-input repair must not replace newer date/status/price
            # receipts with the detail parser's whole metadata dictionary.
            source.raw_data = {**previous_raw, "geo_input_detail_refresh": {
                "source_system": detail.source_system, "external_id": detail.external_id,
                "source_url": detail.source_url or detail.lot_url,
                "checked_at_utc": now.isoformat(),
                "fields_filled": [name for name, enabled in (
                    ("address", item["fill_address"]), ("cadastral_number", item["fill_cadastral"])) if enabled],
                "detail_identity_verified": bool(detail_raw.get("detail_identity_verified")
                    or detail_raw.get("individual_lot_identity_verified")),
            }}
            if (detail.cadastral_number and
                    detail.raw_data.get("primary_apartment_cadastre_verified") == detail.cadastral_number):
                if item["fill_cadastral"] and not previous_raw.get("cadastral_numbers"):
                    source.raw_data = {**source.raw_data, "cadastral_numbers": [detail.cadastral_number]}
                if not source.region_code and current.region_code:
                    source.region_code = current.region_code
            canonical = session.get(CanonicalLot, source.canonical_lot_id)
            if canonical is not None:
                if not (canonical.address or "").strip() and detail.address:
                    canonical.address = detail.address
                if not (canonical.cadastral_number or "").strip() and detail.cadastral_number:
                    canonical.cadastral_number = detail.cadastral_number
                if (detail.cadastral_number and not canonical.region_code and current.region_code
                        and detail.raw_data.get("primary_apartment_cadastre_verified") == detail.cadastral_number):
                    canonical.region_code = current.region_code
                canonical.updated_at = now

        failure = failures.get(lot_id)
        if failure is not None and failure.status != "resolved":
            failure.status = "queued"
            failure.attempt_count = 0
            failure.next_retry_at = now
            failure.resolved_at = None
            result["geo_requeued"] += 1
        result["updated"] += 1

    return result
