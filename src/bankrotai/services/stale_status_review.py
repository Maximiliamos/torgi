"""Plan exact status checks; a stored clock can never prove a closure."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from bankrotai.business_time import to_moscow_datetime
from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.services.incremental_detail_cache import parse_timestamp

RECEIPT = "exact_publication_status_review"
REVIEW_INTERVAL = timedelta(hours=12)
STALE_GRACE = timedelta(hours=24)
EXPLICIT_TERMINAL = frozenset({
    "closed", "completed", "finished", "cancelled", "canceled", "failed", "annulled", "archived", "archive",
})
_GIS_OPEN = frozenset({"PUBLISHED", "APPLICATIONS_SUBMISSION", "APPLICATIONS_ACCEPTANCE",
                       "BIDDING", "DETERMINING_WINNER", "APPLICATIONS_SUBMISSION_SUSPENDED"})
_GIS_TERMINAL = frozenset({"COMPLETED", "SUCCEED", "CANCELED", "CANCELLED", "FAILED", "ANNULLED", "ARCHIVE"})
_OPERATIONAL = frozenset({
    "source_access_error", "parser_error", "schema_mismatch", "detail_empty", "publication_unavailable",
})


def stale_clock(row, now: datetime) -> datetime | None:
    # These are intentionally stored clocks, not evidence of actual closure.
    # Do not flag when a later application deadline or auction clock exists.
    times = [t for f in ("application_deadline", "auction_at")
             if (t := to_moscow_datetime(getattr(row, f, None))) is not None]
    local_now = to_moscow_datetime(now)
    if times and local_now is not None and max(times) <= local_now - STALE_GRACE:
        return max(times)
    return None


def _native_gis_status(detail) -> str:
    if detail.source_system != "torgi.gov.ru" or not isinstance(detail.raw_data, dict):
        return ""
    data = detail.raw_data.get("raw")
    if detail.raw_data.get("source") != "torgi_gov_detail_json" or not isinstance(data, dict):
        return ""
    return str(data.get("lotStatus") or "").strip().upper()


def status_observation(detail) -> str:
    status = str(detail.auction_status or "").strip().casefold()
    raw = detail.raw_data if isinstance(detail.raw_data, dict) else {}
    if detail.source_system == "torgi.gov.ru":
        code = _native_gis_status(detail)
        if code in _GIS_OPEN and status in {"active", "scheduled", "paused"}:
            return "open"
        if code in _GIS_TERMINAL and status in EXPLICIT_TERMINAL:
            return "terminal"
        return "unknown"
    if status in {"active", "scheduled", "paused"}:
        if detail.source_system == "torgi-russia.ru":
            # An enrichment template may retain a catalogue label. Only a
            # scoped explicit detail state can resolve a stale-active review.
            if (raw.get("detail_identity_verified") is not True
                    or raw.get("detail_external_id") != detail.external_id
                    or str(raw.get("auction_status") or "").casefold() not in {"active", "scheduled", "paused"}):
                return "unknown"
        return "open"
    if status not in EXPLICIT_TERMINAL:
        # A stored or inferred 'expired' is not an observation of closure.
        return "unknown"
    if detail.source_system == "torgi-russia.ru":
        if (raw.get("detail_identity_verified") is not True
                or raw.get("detail_external_id") != detail.external_id
                or str(raw.get("auction_status") or "").casefold() not in EXPLICIT_TERMINAL):
            return "unknown"
    return "terminal"


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _binding(row) -> dict:
    return {
        "source_system": row.source_system,
        "external_id": row.external_id,
        "source_lot_id": row.id,
        "processed_lot_id": row.processed_lot_id,
        "source_url": row.source_url or row.lot_url,
    }


def read_status_review(row, now: datetime) -> tuple[str, datetime | None]:
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    receipt = raw.get(RECEIPT)
    if not isinstance(receipt, dict) or receipt.get("version") != 1:
        return "not_checked", None
    if any(receipt.get(k) != v for k, v in _binding(row).items()):
        return "not_checked", None
    checked = parse_timestamp(receipt.get("checked_at_utc"))
    if checked is None or checked > now:
        return "not_checked", None
    evidence = {k: v for k, v in receipt.items() if k != "sha256"}
    try:
        valid = _digest(evidence) == receipt.get("sha256")
    except (ValueError, TypeError):
        valid = False
    outcome = receipt.get("outcome")
    if not valid or not isinstance(outcome, str) or outcome not in {"open", "terminal", "unknown"} | _OPERATIONAL:
        return "not_checked", None
    return outcome, checked



def status_review_indicator(row, *, now: datetime | None = None) -> dict | None:
    """Qualify an overdue stored open status without changing the status."""
    now = now or datetime.now(timezone.utc)
    if (row is None or getattr(row, "is_archived", False) or getattr(row, "is_active", True) is False
            or str(getattr(row, "source_status", "") or "").strip().casefold() not in {
                "active", "scheduled", "paused",
            } or stale_clock(row, now) is None):
        return None
    outcome, checked = read_status_review(row, now)
    fresh = checked is not None and now - checked < REVIEW_INTERVAL
    state = {"open": "verified_open", "terminal": "terminal_pending",
             "source_access_error": "source_access_error"}.get(outcome, "needs_review") if fresh else "needs_review"
    return {"state": state, "reason": "elapsed_stored_clock",
            "checked_at_utc": checked.isoformat() if checked else None}


def status_needs_recheck(row, *, now: datetime | None = None) -> bool:
    indicator = status_review_indicator(row, now=now)
    return indicator is not None and indicator["state"] != "verified_open"


def record_status_review(row, *, fetched_at: datetime, outcome: str, detail=None, run_id=None) -> None:
    """Persist only a receipt; no lot/status/GEO/map update is performed here."""
    if fetched_at.tzinfo is None or not row.source_url and not row.lot_url:
        return
    if detail is not None and (detail.source_system, detail.external_id) != (row.source_system, row.external_id):
        raise ValueError("Status response identity differs from exact publication")
    if detail is not None and outcome != status_observation(detail):
        raise ValueError("Status receipt outcome disagrees with the exact observation")
    if detail is None and outcome not in _OPERATIONAL:
        raise ValueError("Successful status receipt requires an exact observation")
    now = datetime.now(timezone.utc)
    _, previous = read_status_review(row, max(now, fetched_at))
    if previous is not None and previous >= fetched_at:
        return
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    evidence = {"version": 1, **_binding(row), "checked_at_utc": fetched_at.isoformat(),
                "outcome": outcome, "run_id": run_id}
    if detail is not None:
        evidence["observed_status"] = str(detail.auction_status or "unknown")[:40]
        code = _native_gis_status(detail)
        if code in _GIS_OPEN | _GIS_TERMINAL:
            evidence["provider_status_code"] = code
    row.raw_data = {**raw, RECEIPT: {**evidence, "sha256": _digest(evidence)}}


def plan_stale_status_reviews(session, *, source: str | None = None, after: int = 0,
                              scan_limit: int = 250, limit: int = 50, now: datetime | None = None) -> dict:
    """Read-only keyset scan over at most one bounded window of source rows."""
    if after < 0 or not 1 <= scan_limit <= 1000 or not 1 <= limit <= scan_limit:
        raise ValueError("Invalid status review bounds")
    if source is not None and not source.strip():
        raise ValueError("Invalid source")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("Status review requires a timezone-aware current time")
    from bankrotai.services.individual_lot_identity import unscoped_procedure_identity

    with session.no_autoflush:
        indexes = select(SourceLot.id).where(SourceLot.id > after)
        if source is not None:
            indexes = indexes.where(SourceLot.source_system == source)
        ids = session.scalars(indexes.order_by(SourceLot.id).limit(scan_limit + 1)).all()
        scan = ids[:scan_limit]
        rows = session.execute(
            select(SourceLot, ProcessedLot.auction_status)
            .join(ProcessedLot, (SourceLot.processed_lot_id == ProcessedLot.id)
                  & (SourceLot.source_system == ProcessedLot.source_system)
                  & (SourceLot.external_id == ProcessedLot.external_id))
            .where(SourceLot.id.in_(scan), SourceLot.is_active.is_(True), SourceLot.is_archived.is_(False),
                   ProcessedLot.is_archived.is_(False), ProcessedLot.duplicate_of_id.is_(None),
                   SourceLot.source_status.in_(("active", "scheduled", "paused")),
                   ProcessedLot.auction_status.in_(("active", "scheduled", "paused")))
            .order_by(SourceLot.id)).all() if scan else []

    items = []
    next_after = scan[-1] if len(ids) > scan_limit else None
    for row, _ in rows:
        anchor = stale_clock(row, now)
        if anchor is None or unscoped_procedure_identity(row.source_system, row.external_id):
            continue
        outcome, checked = read_status_review(row, now)
        fresh = checked is not None and now - checked < REVIEW_INTERVAL
        items.append({"source_lot_id": row.id, "processed_lot_id": row.processed_lot_id,
                      "source_system": row.source_system, "external_id": row.external_id,
                      "stored_clock_moscow": anchor.isoformat(), "last_outcome": outcome,
                      "last_checked_at_utc": checked.isoformat() if checked else None,
                      "due": not fresh, "needs_manual_review": fresh and outcome == "terminal"})
        if len(items) == limit:
            # Do not skip later qualifying IDs from this snapshot window.
            if row.id < scan[-1]:
                next_after = row.id
            break
    return {"read_only": True, "database_writes": 0, "window_size": len(scan),
            "next_after": next_after, "review_only": True, "items": items}
