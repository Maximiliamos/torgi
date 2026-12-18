"""Retire only an exact publication freshly reported closed by its connector."""
from datetime import datetime, timedelta, timezone
import hashlib
import json

from sqlalchemy import select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import log_action
from bankrotai.services.stale_status_review import status_observation
from bankrotai.services.incremental_detail_cache import parse_timestamp


def apply_observed_closure(session, *, source_id, detail, fetched_at, run_id):
    # This is deliberately separate from apply_dates: its default contract
    # remains date-only. Never infer closure from elapsed application dates.
    if status_observation(detail) != "terminal":
        return False
    if fetched_at.tzinfo is None:
        raise ValueError("Closure observation requires an explicit timezone")
    source = session.scalar(select(SourceLot).where(SourceLot.id == source_id).with_for_update())
    if source is None or (source.source_system, source.external_id) != (detail.source_system, detail.external_id):
        raise ValueError("Closure response differs from the exact publication")
    lot = session.scalar(select(ProcessedLot).where(
        ProcessedLot.id == source.processed_lot_id,
        ProcessedLot.source_system == source.source_system,
        ProcessedLot.external_id == source.external_id,
    ).with_for_update())
    if lot is None:
        raise ValueError("Closure target has no exact processed publication")
    raw = dict(source.raw_data or {})
    previous_proofs = dict(raw.get("verified_source_fields") or {})
    previous = previous_proofs.get("auction_status") or {}
    observation_times = [source.last_seen_at, parse_timestamp(raw.get("ingestion_observed_at")),
                         parse_timestamp(previous.get("checked_at_utc"))]
    if any(t is not None and (t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t) > fetched_at
           for t in observation_times):
        raise ValueError("A newer primary observation already exists")
    # Stale replay cannot certify removal, even if the lot's last observation
    # is older. Allow minor wall-clock skew, not future evidence.
    age = datetime.now(timezone.utc) - fetched_at
    if not -timedelta(seconds=5) <= age <= timedelta(hours=12):
        raise ValueError("Closure observation is outside the freshness window")
    if lot.is_archived and source.is_archived and not source.is_active:
        return False
    url = source.source_url or source.lot_url
    if not url:
        raise ValueError("Closure requires the exact stored primary URL")
    evidence = {"source_system": source.source_system, "external_id": source.external_id,
                "source_url": url, "checked_at_utc": fetched_at.isoformat(),
                "value": "closed", "evidence_kind": "parsed_exact_source_closure"}
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    previous_proofs["auction_status"] = {**evidence, "sha256": digest}
    raw["verified_source_fields"] = previous_proofs
    before = {"processed_status": lot.auction_status, "processed_archived": lot.is_archived,
              "processed_archived_at": str(lot.archived_at) if lot.archived_at else None,
              "source_status": source.source_status, "source_active": source.is_active,
              "source_archived": source.is_archived, "source_archive_reason": source.archive_reason,
              "source_archived_at": str(source.archived_at) if source.archived_at else None,
              "status_proof": previous}
    source.raw_data = raw
    lot.auction_status = source.source_status = "closed"
    lot.is_archived = source.is_archived = True
    source.is_active = False
    lot.archived_at = source.archived_at = fetched_at.astimezone(timezone.utc).replace(tzinfo=None)
    source.archive_reason = "source_status"
    # Preserve source-run membership/last_seen: this is a detail observation,
    # never evidence that a complete catalogue pass succeeded.
    log_action(session, "system", "exact_source_closure_refresh", "lot", str(lot.id), {
        **evidence, "sha256": digest, "source_lot_id": source.id, "run_id": run_id,
        "before": before, "changes": {"auction_status": {"before": before["processed_status"], "after": "closed"}},
    })
    session.flush()
    return True
