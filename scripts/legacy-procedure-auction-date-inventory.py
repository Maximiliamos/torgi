"""Audit zero-clock legacy procedure rows without assuming a successor lot.

Run through stdin in the installed Home image; no provider requests, writes,
row IDs, URLs, or descriptions. Same-procedure rows are not alias evidence.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import re
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import and_, func, select, text

from bankrotai.db import ProcessedLot, SessionLocal, SourceLot
from bankrotai.services.ingestion import ACTIVE_STATUSES

SOURCES = ("aukcioncenter.ru", "sistematorg.com")
TRADE = {
    "aukcioncenter.ru": r"[1-9][0-9]{5,12}",
    "sistematorg.com": r"[1-9][0-9]{0,11}",
}
LOT = r"[1-9][0-9]{0,4}"
RAW_KEYS = (
    "procedure_provider_id", "trade_id", "lot_id", "lot_number", "procedure_id",
    "individual_lot_identity_verified", "individual_lot_section_verified",
    "per_lot_detail_verified", "detail_endpoint", "detail_external_id",
)


def _legacy_trade(source: str, external_id: str) -> str | None:
    match = re.fullmatch(rf"(?:{re.escape(source)}:)?({TRADE[source]})", external_id)
    return match[1] if match else None


def _native_key(source: str, external_id: str) -> tuple[str, str] | None:
    match = re.fullmatch(rf"{re.escape(source)}:({TRADE[source]}):({LOT})", external_id)
    return (match[1], match[2]) if match else None


def _checked_url(value, *, source):
    if not isinstance(value, str) or len(value) > 1024:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or parts.netloc != source or parts.fragment:
            return None
        return parts.path, parse_qs(parts.query, keep_blank_values=True, max_num_fields=16)
    except ValueError:
        return None


def retained_native_identity(source, trade, raw, urls):
    """Distinguish a retained exact receipt from a partial/unbound old marker.

    A positive result is historical evidence for finding the correct card
    today, not authorization to rewrite the old row or reuse its old dates.
    """
    raw_trade, raw_lot = (
        (raw.get("procedure_provider_id"), raw.get("lot_number"))
        if source == "aukcioncenter.ru" else (raw.get("trade_id"), raw.get("lot_id"))
    )
    if raw_trade is not None and str(raw_trade) != trade:
        return "conflicting_evidence", None
    if raw_lot is None:
        return "needs_fresh_individual_evidence", None
    number = str(raw_lot)
    if not re.fullmatch(LOT, number):
        return "conflicting_evidence", None
    candidate = f"{source}:{trade}:{number}"
    explicit = raw.get("detail_external_id")
    if explicit and explicit != candidate:
        return "conflicting_evidence", None
    if raw_trade is None or raw.get("individual_lot_identity_verified") is not True:
        return "needs_fresh_individual_evidence", None

    paths = [checked for url in urls if (checked := _checked_url(url, source=source))]
    verified = False
    if source == "aukcioncenter.ru":
        from bankrotai.connectors.etp_sources.aukcioncenter import detail_request_url

        exact_path, exact_query = _checked_url(detail_request_url(candidate), source=source)
        for path, query in paths:
            if path not in {exact_path, "/trade/view/purchase/general.html"}:
                continue
            if ("id" in query and query["id"] != [trade]
                    or "lotNumber" in query and query["lotNumber"] not in ([number], [""])):
                return "conflicting_evidence", None
            if path == exact_path and query == exact_query:
                verified = True
        verified = (verified and raw.get("individual_lot_section_verified") is True
                    and raw.get("detail_endpoint") == exact_path)
    else:
        for path, query in paths:
            if path != "/trade_view.php":
                continue
            if query.get("trade_nid") != [trade]:
                return "conflicting_evidence", None
            verified = True
        verified = verified and raw.get("per_lot_detail_verified") is True

    if verified:
        return "retained_native_identity", candidate
    return "needs_fresh_individual_evidence", None


def _source_projection_link():
    return and_(
        ProcessedLot.id == SourceLot.processed_lot_id,
        ProcessedLot.source_system == SourceLot.source_system,
        ProcessedLot.external_id == SourceLot.external_id,
    )


def build_legacy_inventory(session):
    """Aggregate only the two source namespaces and exact bound primary rows."""
    source = SourceLot.source_system
    external = SourceLot.external_id
    clock_columns = (SourceLot.application_start_at, SourceLot.application_deadline, SourceLot.auction_at)
    date_missing = and_(*(value.is_(None) for value in clock_columns))
    projection_active = and_(
        ProcessedLot.auction_status.in_(ACTIVE_STATUSES), ProcessedLot.duplicate_of_id.is_(None),
        ProcessedLot.is_archived.is_(False),
    )
    source_active = and_(SourceLot.is_active.is_(True), SourceLot.is_archived.is_(False))
    columns = (source, external, SourceLot.source_url, SourceLot.lot_url)
    sqlite = session.get_bind().dialect.name == "sqlite"
    raw_columns = [
        (func.json_type(SourceLot.raw_data, f"$.{key}") == "true").label(key)
        if sqlite and key.endswith("_verified") else SourceLot.raw_data[key].label(key)
        for key in RAW_KEYS
    ]
    rows = session.execute(select(
        *columns, *raw_columns,
    ).join(ProcessedLot, _source_projection_link()).where(
        source.in_(SOURCES),
        external.regexp_match(r"^((aukcioncenter[.]ru|sistematorg[.]com):)?[0-9]+$"),
        projection_active, source_active, date_missing,
    ).execution_options(yield_per=200))

    counters = {name: Counter() for name in SOURCES}
    by_procedure: dict[tuple[str, str], list[str | None]] = defaultdict(list)
    for row in rows:
        system = row.source_system
        counts = counters[system]
        counts["legacy_without_stored_clocks"] += 1
        raw = {key: getattr(row, key) for key in RAW_KEYS}
        counts["unbound_marker_seen"] += int(raw["individual_lot_identity_verified"] is True)
        trade = _legacy_trade(system, row.external_id)
        if trade is None:
            counts["legacy_procedure_id_outside_native_contract"] += 1
            continue
        result, native = retained_native_identity(system, trade, raw, (row.source_url, row.lot_url))
        counts[result] += 1
        by_procedure[(system, trade)].append(native)

    native_rows = session.execute(select(
        source, external, and_(projection_active, source_active).label("exact_primary_active"),
        (~date_missing).label("any_stored_clock"),
    ).outerjoin(ProcessedLot, _source_projection_link()).where(
        source.in_(SOURCES),
        external.regexp_match(r"^(aukcioncenter[.]ru|sistematorg[.]com):[0-9]+:[0-9]+$"),
    ).execution_options(yield_per=500))
    siblings = defaultdict(list)
    for row in native_rows:
        native = _native_key(row.source_system, row.external_id)
        if native is None:
            continue
        key = (row.source_system, native[0])
        if key in by_procedure:
            siblings[key].append((row.external_id, bool(row.exact_primary_active), bool(row.any_stored_clock)))
    for key, legacy_rows in by_procedure.items():
        counts = counters[key[0]]
        options = siblings[key]
        active = [entry for entry in options if entry[1]]
        counts["procedures_with_scoped_rows"] += int(bool(options))
        counts["procedures_with_multiple_scoped_rows"] += int(len(options) > 1)
        counts["procedures_without_any_scoped_row"] += int(not options)
        counts["scoped_rows_same_procedure"] += len(options)
        counts["scoped_active_primary_same_procedure"] += len(active)
        counts["scoped_active_primary_with_stored_clock_same_procedure"] += sum(row[2] for row in active)
        counts["retained_identity_with_matching_scoped_row"] += sum(
            identity is not None and any(identity == row[0] for row in options) for identity in legacy_rows
        )
    keys = (
        "legacy_without_stored_clocks", "unbound_marker_seen", "legacy_procedure_id_outside_native_contract",
        "needs_fresh_individual_evidence", "conflicting_evidence", "retained_native_identity",
        "procedures_with_scoped_rows", "procedures_with_multiple_scoped_rows",
        "procedures_without_any_scoped_row", "scoped_rows_same_procedure", "scoped_active_primary_same_procedure",
        "scoped_active_primary_with_stored_clock_same_procedure", "retained_identity_with_matching_scoped_row",
    )
    return {
        "read_only": True, "source_requests": 0, "observed_at": datetime.now(timezone.utc).isoformat(),
        "scope": "exact_source_link_active_primary_legacy_procedure_ids_zero_stored_clocks",
        "sources": {name: {key: counts[key] for key in keys} for name, counts in counters.items()},
        "same_procedure_is_not_same_lot": True,
    }


def main():
    with SessionLocal() as session:
        dialect = session.get_bind().dialect.name
        if dialect == "postgresql":
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            session.execute(text("SET LOCAL statement_timeout = '15s'"))
        elif dialect == "sqlite":
            session.execute(text("PRAGMA query_only=ON"))
            session.execute(text("BEGIN"))
        else:
            raise RuntimeError("Read-only database transaction guard is not available")
        try:
            result = build_legacy_inventory(session)
        finally:
            session.rollback()
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
