"""Recover an unknown listing only from a fresh, exact Sistematorg property card."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import log_action
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.stale_status_review import read_status_review, record_status_review


def restore_confirmed_status(session, *, source_id, detail, fetched_at, run_id):
    if detail.source_system != "sistematorg.com" or detail.auction_status not in {"active", "scheduled"}:
        return False
    data = detail.raw_data or {}
    if not all(data.get(field) is True for field in (
        "individual_lot_identity_verified", "per_lot_detail_verified", "detail_status_verified", "is_property_lot"
    )):
        return False
    trade, number = str(data.get("trade_id")), str(data.get("lot_id"))
    url = f"https://sistematorg.com/trade_view.php?trade_nid={trade}"
    if (not trade.isdecimal() or not number.isdecimal() or detail.source_url != url
            or detail.external_id != f"sistematorg.com:{trade}:{number}"):
        return False
    now = datetime.now(timezone.utc)
    if not fetched_at.tzinfo or not timedelta(0) <= now - fetched_at <= timedelta(hours=1):
        return False
    row = session.scalar(select(SourceLot).where(SourceLot.id == source_id).with_for_update())
    if (not row or row.source_system != detail.source_system or row.external_id != detail.external_id
            or row.source_url != url or row.is_active or row.is_archived or row.source_status != "unknown"
            or row.archive_reason != "source_status_unverified" or row.archived_at is not None):
        return False
    raw = row.raw_data or {}
    if raw.get("source_sale_eligibility") is False:
        return False
    proof = (raw.get("verified_source_fields") or {}).get("auction_status") or {}
    _, checked = read_status_review(row, now)
    times = (row.last_seen_at, checked, parse_timestamp(raw.get("ingestion_observed_at")),
             parse_timestamp(proof.get("checked_at_utc")))
    if any((t if t.tzinfo else t.replace(tzinfo=timezone.utc)) >= fetched_at for t in times if t):
        return False
    lot = session.scalar(select(ProcessedLot).where(
        ProcessedLot.id == row.processed_lot_id, ProcessedLot.source_system == row.source_system,
        ProcessedLot.external_id == row.external_id).with_for_update())
    if (not lot or lot.is_archived or lot.duplicate_of_id is not None or lot.auction_status != "unknown"
            or lot.archived_at is not None):
        return False
    record_status_review(row, fetched_at=fetched_at, outcome="open", detail=detail, run_id=run_id)
    row.source_status = lot.auction_status = detail.auction_status
    row.is_active, row.archive_reason = True, None
    log_action(session, "system", "exact_source_status_recovered", "lot", str(lot.id), {
        "source_lot_id": row.id, "run_id": run_id, "source_url": url,
        "external_id": row.external_id, "checked_at_utc": fetched_at.isoformat(),
        "changes": {"auction_status": {"before": "unknown", "after": detail.auction_status}},
    })
    session.flush()
    return True
