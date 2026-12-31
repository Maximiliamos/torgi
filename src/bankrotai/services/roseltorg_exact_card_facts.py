"""Preserve the exact Roseltorg rental exclusion seen in a scheduled detail read."""
from datetime import datetime, timedelta, timezone
import re

from sqlalchemy import select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import log_action
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.sale_evidence import digest
from bankrotai.services.source_eligibility_evidence import FLAG, PROOF


def apply_roseltorg_rental(session, *, source_id, detail, fetched_at, run_id):
    """Exclude only a proven non-sale; never archive, close, or change location."""
    raw = detail.raw_data or {}
    match = re.fullmatch(r"roseltorg\.ru:([0-9]{20})-([1-9][0-9]{0,5})", detail.external_id)
    if (detail.source_system != "roseltorg.ru" or not match or detail.detail_level != "detail"
            or raw.get("detail_identity_verified") is not True
            or raw.get("detail_external_id") != detail.external_id
            or not re.fullmatch(r"[a-f0-9]{64}", str(raw.get("detail_evidence_sha256", "")))
            or raw.get("typeTransaction") != "RENT" or raw.get(FLAG) is not False
            or detail.auction_type != "RENT" or fetched_at.tzinfo is None):
        return False
    url = f"https://www.roseltorg.ru/procedure/{match[1]}/{match[2]}"
    if detail.source_url != url or detail.lot_url != url:
        return False
    if not -timedelta(seconds=5) <= datetime.now(timezone.utc) - fetched_at <= timedelta(hours=12):
        return False
    source = session.scalar(select(SourceLot).where(SourceLot.id == source_id).with_for_update())
    if (source is None or (source.source_system, source.external_id) != (detail.source_system, detail.external_id)
            or (source.source_url or source.lot_url) != url):
        return False
    projection = session.scalar(select(ProcessedLot).where(
        ProcessedLot.id == source.processed_lot_id, ProcessedLot.source_system == source.source_system,
        ProcessedLot.external_id == source.external_id).with_for_update())
    if projection is None:
        return False
    stored = dict(source.raw_data or {})
    previous = stored.get(PROOF) or {}
    if not isinstance(previous, dict):
        return False
    if any(t is not None and (t if t.tzinfo else t.replace(tzinfo=timezone.utc)) > fetched_at
           for t in (source.last_seen_at, parse_timestamp(stored.get("ingestion_observed_at")),
                     parse_timestamp(previous.get("checked_at_utc")))):
        return False
    if stored.get(FLAG) is False:
        return False  # Do not erase an existing scoped exclusion.
    evidence = {"source_system": source.source_system, "external_id": source.external_id,
                "source_url": url, "checked_at_utc": fetched_at.isoformat(),
                "reason": "explicit_rental_transaction", "value": False,
                "detail_evidence_sha256": raw["detail_evidence_sha256"]}
    source.raw_data = {**stored, FLAG: False, PROOF: {**evidence, "sha256": digest(evidence)}}
    log_action(session, "system", "roseltorg_exact_rental_exclusion", "lot", str(projection.id), {
        **evidence, "run_id": run_id, "changes": {FLAG: {"before": stored.get(FLAG), "after": False}},
    })
    session.flush()
    return True


def apply_requested_card_facts(session, *, source_id, detail, fetched_at, run_id):
    """Dispatch only the scheduled card facts supported by each source."""
    if detail.source_system == "bidexpert.ru":
        from bankrotai.services.bidexpert_exact_card_facts import apply_bidexpert_card_facts
        return apply_bidexpert_card_facts(
            session, source_id=source_id, detail=detail, fetched_at=fetched_at, run_id=run_id)
    if detail.source_system == "roseltorg.ru" and apply_roseltorg_rental(
            session, source_id=source_id, detail=detail, fetched_at=fetched_at, run_id=run_id):
        return {FLAG}
    if detail.source_system == "roseltorg.ru" and _update_pause(session, source_id, detail, fetched_at, run_id):
        return {"auction_status"}
    return set()


def _update_pause(session, source_id, detail, fetched_at, run_id):
    from bankrotai.logic import apply_lot_status

    raw = detail.raw_data or {}
    text = str(raw.get("source_status_text") or "").casefold()
    status = {"приостановлена": "paused", "прием заявок": "active", "приём заявок": "active"}.get(text)
    if (not status or detail.auction_status != status or raw.get("detail_identity_verified") is not True
            or raw.get("detail_external_id") != detail.external_id or not fetched_at.tzinfo
            or not timedelta(0) <= datetime.now(timezone.utc) - fetched_at <= timedelta(hours=1)
            or not re.fullmatch(r"[a-f0-9]{64}", str(raw.get("detail_evidence_sha256", "")))):
        return False
    source = session.scalar(select(SourceLot).where(SourceLot.id == source_id).with_for_update())
    if (not source or not source.is_active or source.is_archived or source.source_system != detail.source_system
            or source.external_id != detail.external_id or not detail.lot_url
            or detail.lot_url != (source.lot_url or source.source_url)
            or source.source_status not in {"active", "scheduled", "paused"} or source.source_status == status
            or "paused" not in {source.source_status, status}
            or (source.last_seen_at and source.last_seen_at > fetched_at.replace(tzinfo=None))):
        return False
    lot = session.scalar(select(ProcessedLot).where(
        ProcessedLot.id == source.processed_lot_id, ProcessedLot.external_id == source.external_id,
        ProcessedLot.source_system == source.source_system, ProcessedLot.is_archived.is_(False),
        ProcessedLot.auction_status == source.source_status,
    ).with_for_update())
    if lot is None:
        return False
    log_action(session, "system", "roseltorg_pause_change", "lot", str(lot.id),
               {"run_id": run_id, "before": source.source_status, "after": status,
                "checked_at_utc": fetched_at.isoformat(), "sha256": raw["detail_evidence_sha256"]})
    source.source_status = status
    apply_lot_status(session, lot, status, source.source_system)
    session.flush()
    return True
