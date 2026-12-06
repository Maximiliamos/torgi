"""Repair exact saved EFRSB facts without making provider requests."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector
from bankrotai.db import CanonicalLot, GeoFailure, ProcessedLot, SessionLocal, SourceLot, utc_now
from bankrotai.logic import log_action, normalize_status
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot


def repair_saved_fedresurs(
    session: Session, *, apply: bool = False, expected_plan_sha256: str | None = None,
) -> dict[str, Any]:
    """Preview first; a stale plan cannot overwrite newly observed/user facts.

    Existing addresses, financial/manual facts, GEO, raw evidence and source
    observation times are preserved. No new lots or successful crawl are created.
    """
    query = select(ProcessedLot, SourceLot).join(
        SourceLot, (SourceLot.processed_lot_id == ProcessedLot.id)
        & (SourceLot.external_id == ProcessedLot.external_id)
        & (SourceLot.source_system == ProcessedLot.source_system),
    ).where(SourceLot.source_system == "fedresurs.ru").order_by(SourceLot.id).limit(2001)
    if apply:
        session.flush()
        session.expire_all()
        query = query.with_for_update()
    rows = session.execute(query).all()
    if len(rows) > 2000:
        raise ValueError("Saved Fedresurs repair is bounded to 2000 records")
    planned = []
    report: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    for lot, source in rows:
        raw = source.raw_data or {}
        if lot.review_status is not None or lot.duplicate_of_id is not None:
            counts["skipped_reviewed_or_duplicate"] += 1
            continue
        try:
            normalized = FedresursBiddingsConnector._normalize(
                source.external_id.rsplit(":", 1)[0], raw["bidding"], raw["card"], raw["lot"],
            )
            if normalized.external_id != source.external_id:
                raise ValueError("Saved lot identity differs")
        except (KeyError, TypeError, ValueError, RuntimeError, AttributeError):
            counts["invalid_saved_payload"] += 1
            continue
        eligible = is_sale_real_estate_lot(normalized)
        changes: dict[str, Any] = {}
        if eligible and not lot.address and not source.address and normalized.address:
            changes["address"] = normalized.address
        if eligible and lot.category == source.category and lot.category != normalized.category:
            changes["category"] = normalized.category
        if (lot.auction_status == source.source_status == "unknown"
                and normalize_status(normalized.auction_status) == "closed"):
            changes["status"] = normalized.auction_status
        if not eligible and raw.get("source_sale_eligibility") is not False:
            changes["sale_eligibility"] = False
        if not changes:
            continue
        for field in changes:
            counts[field] += 1
        state = {"processed": {key: getattr(lot, key) for key in (
            "title", "description", "address", "category", "auction_status", "is_archived", "review_status",
            "current_geo_lat", "current_geo_lon", "current_geo_source",
        )}, "source": {key: getattr(source, key) for key in (
            "address", "category", "source_status", "is_archived", "last_seen_at", "raw_data",
        )}}
        state_hash = hashlib.sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()
        item = {"lot_id": lot.id, "source_lot_id": source.id, "state_sha256": state_hash,
                "before": {"address": lot.address, "category": lot.category, "status": lot.auction_status,
                           "is_archived": lot.is_archived, "source_status": source.source_status},
                "changes": changes}
        report.append(item)
        planned.append((lot, source, item))
    digest = hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()
    if apply and digest != expected_plan_sha256:
        raise ValueError("Saved Fedresurs repair preview is stale")
    if apply:
        now = utc_now()
        for lot, source, item in planned:
            changes = item["changes"]
            canonical = session.get(CanonicalLot, source.canonical_lot_id)
            if "address" in changes:
                lot.address = source.address = changes["address"]
                if canonical is not None and not canonical.address:
                    canonical.address = lot.address
                # Missing GEO only: verified coordinates are never cleared.
                if lot.current_geo_lat is None and lot.current_geo_lon is None:
                    lot.needs_geo_check, lot.geo_input_hash = True, None
                    failure = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == lot.id))
                    if failure is not None:
                        failure.status, failure.attempt_count = "queued", 0
                        failure.next_retry_at, failure.resolved_at = now, None
            if "category" in changes:
                previous = lot.category
                lot.category = source.category = changes["category"]
                if canonical is not None and canonical.category == previous:
                    canonical.category = lot.category
            if "status" in changes:
                lot.auction_status = source.source_status = changes["status"]
                lot.is_archived = source.is_archived = True
                lot.archived_at = source.archived_at = now
                lot.closed_at = lot.closed_at or now
                source.is_active, source.archive_reason = False, "saved_explicit_source_status"
            if "sale_eligibility" in changes:
                source.raw_data = {**source.raw_data, "source_sale_eligibility": False,
                    "saved_normalization_repair": {"reason": "no_real_estate_evidence", "at": now.isoformat()}}
                lot.needs_human_review = True
            log_action(session, "operator", "fedresurs_saved_normalization_repair", "lot", str(lot.id), item)
        session.flush()
    return {"selected": len(rows), "planned": len(report), "applied": len(report) if apply else 0,
            "counts": dict(counts), "plan_sha256": digest, "items": report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-plan-sha256")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.apply and not args.expected_plan_sha256:
        parser.error("--apply requires the reviewed --expected-plan-sha256")
    if args.output.exists():
        parser.error("output file already exists; preserve the previous report")
    with SessionLocal() as session:
        report = repair_saved_fedresurs(session, apply=args.apply,
            expected_plan_sha256=args.expected_plan_sha256)
        # Preserve evidence before committing. A failed write rolls back edits.
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
        session.commit()
    print(json.dumps({key:value for key,value in report.items() if key != "items"},ensure_ascii=False))


if __name__ == "__main__":
    main()
