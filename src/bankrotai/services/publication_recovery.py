"""Resolve status conflicts only using fresh, exact primary observations."""
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import urlsplit

from sqlalchemy import and_, or_, select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import log_action
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.stale_status_review import read_status_review, record_status_review


def restore_confirmed_status(session, *, source_id, detail, fetched_at, run_id):
    if detail.source_system == "torgi-russia.ru":
        return _restore_projection(session, source_id, detail, fetched_at, run_id)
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


def conflicting_ids(session, external_ids=None):
    """Only revisit exact active publications whose own projection is archived."""
    from bankrotai.services.stale_status_review import read_status_review

    query = select(SourceLot).join(ProcessedLot, ProcessedLot.id == SourceLot.processed_lot_id).where(
        SourceLot.source_system == "torgi-russia.ru", SourceLot.source_system == ProcessedLot.source_system,
        SourceLot.external_id == ProcessedLot.external_id,
        SourceLot.is_archived.is_(False), ProcessedLot.is_archived.is_(True),
        ProcessedLot.duplicate_of_id.is_(None),
        or_(and_(SourceLot.is_active.is_(True), SourceLot.source_status.in_(("active", "scheduled"))),
            and_(SourceLot.is_active.is_(False), SourceLot.source_status == "unknown",
                 SourceLot.archive_reason == "projection_status_unverified")),
        ProcessedLot.auction_status.in_(("active", "scheduled")),
    ).order_by(SourceLot.id)
    if external_ids is not None:
        query = query.where(SourceLot.external_id.in_(external_ids))
    now = datetime.now(timezone.utc)
    result = []
    for row in session.scalars(query):
        _, checked = read_status_review(row, now)
        if checked is None or now - checked >= timedelta(hours=12):
            result.append(row.id)
    return result


def _restore_projection(session, source_id, detail, fetched_at, run_id):
    from bankrotai.logic import apply_lot_status
    from bankrotai.services.stale_status_review import status_observation

    if (detail.auction_status not in {"active", "scheduled"} or status_observation(detail) != "open"
            or not fetched_at.tzinfo or not timedelta(0) <= datetime.now(timezone.utc)-fetched_at <= timedelta(hours=1)
            or not _torgi_russia_url_matches(detail.raw_data.get("torgi_russia_url"), detail.external_id)):
        return False
    source = session.scalar(select(SourceLot).where(SourceLot.id == source_id).with_for_update())
    held = (source and not source.is_active and source.source_status == "unknown"
            and source.archive_reason == "projection_status_unverified")
    if (not source or source.is_archived or source.source_system != detail.source_system
            or source.external_id != detail.external_id
            or not (held or (source.is_active and source.source_status in {"active", "scheduled"}))
            or not _torgi_russia_url_matches(source.source_url or source.lot_url, source.external_id)):
        return False
    lot = session.scalar(select(ProcessedLot).where(
        ProcessedLot.id == source.processed_lot_id, ProcessedLot.external_id == source.external_id,
        ProcessedLot.source_system == source.source_system, ProcessedLot.is_archived.is_(True),
        ProcessedLot.duplicate_of_id.is_(None), ProcessedLot.auction_status.in_(("active", "scheduled")),
    ).with_for_update())
    observed = fetched_at.astimezone(timezone.utc).replace(tzinfo=None)
    if not lot or any(t and t > observed for t in (source.last_seen_at, lot.closed_at, lot.archived_at)):
        return False
    old = str(lot.archived_at)
    apply_lot_status(session, lot, detail.auction_status, source.source_system)
    lot.closed_at = None
    source.is_active, source.archive_reason = True, None
    source.source_status = detail.auction_status
    record_status_review(source, fetched_at=fetched_at, outcome="open", detail=detail, run_id=run_id)
    log_action(session, "system", "verified_projection_reactivation", "lot", str(lot.id),
               {"run_id": run_id, "archived_at": old, "external_id": source.external_id})
    session.flush()
    return True


def hold_unconfirmed_projection(session, row, run_id):
    # The source itself was read successfully but could not confirm the stale
    # active label. Keep the archived projection intact and retry separately.
    if (row.source_system != "torgi-russia.ru" or not row.is_active or row.is_archived
            or row.source_status not in {"active", "scheduled"}):
        return False
    now = datetime.now(timezone.utc)
    outcome, checked = read_status_review(row, now)
    receipt = (row.raw_data or {}).get("exact_publication_status_review") or {}
    if (outcome != "unknown" or receipt.get("run_id") != run_id or not checked
            or now - checked > timedelta(hours=1) or receipt.get("observed_status") != "unknown"):
        return False
    lot = session.scalar(select(ProcessedLot).where(
        ProcessedLot.id == row.processed_lot_id, ProcessedLot.external_id == row.external_id,
        ProcessedLot.source_system == row.source_system, ProcessedLot.is_archived.is_(True),
        ProcessedLot.duplicate_of_id.is_(None), ProcessedLot.auction_status.in_(("active", "scheduled")),
    ).with_for_update())
    if not lot or not row.last_seen_at or row.last_seen_at >= checked.replace(tzinfo=None):
        return False
    log_action(session, "system", "projection_status_unverified", "lot", str(lot.id),
               {"run_id": run_id, "before": row.source_status, "external_id": row.external_id})
    row.source_status, row.is_active, row.archive_reason = "unknown", False, "projection_status_unverified"
    return True


def _torgi_russia_url_matches(url: object, external_id: str) -> bool:
    match = re.fullmatch(r"torgi-russia:(\d+)", external_id)
    if match is None or not isinstance(url, str) or not url:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == "xn----etbpba5admdlad.xn--p1ai"
        and parsed.path.rstrip("/") == f"/lot/{match.group(1)}"
    )
