"""Count data-quality gaps on retained Тorgi Russia run cohorts without writes.

Run on the authorized Home database:
  PYTHONPATH=src python scripts/torgi-russia-runs-readonly.py --runs 3

SourceLot.last_sync_run_id is mutable. Older cohorts omit rows seen again later,
and field values reflect current storage, not a historical point-in-time copy.
A discrepancy is not independent proof of a wrong address or cadastral number.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import re
import sys

from sqlalchemy import select, text

from bankrotai.db import LotSyncRun, LotSyncSourceRun, SessionLocal, SourceLot
from bankrotai.regions import normalize_region_code, region_code_from_cadastral_number, region_code_from_text
from bankrotai.services.source_auction_facts import AUCTION_DATE_FIELDS, auction_timing_kind, source_auction_date
from bankrotai.torgi_russia import CADASTRAL_RE, normalize_cadastral_number

SOURCE = "torgi-russia.ru"
HOUSE_NUMBER = re.compile(r"\b(?:д\.|дом|вл\.|владение)\s*[№#]?\s*\d", re.I)
HOUSE_CATEGORIES = {"apartment", "house", "commercial_building", "commercial_room", "office", "retail"}
NO_AUCTION = {"public_offer", "minimum_price", "sealed_bids", "notice"}
METRICS = (
    "retained_rows", "missing_any_applicable_date", "unresolved_only_unknown_auction_type",
    "missing_application_start_at", "missing_application_deadline", "missing_auction_at_known_auction",
    "auction_at_not_applicable", "auction_type_unknown", "stored_date_not_displayed",
    "explicit_date_conflict", "exact_detail_identity", "missing_address",
    "house_category_address_without_explicit_house_marker", "address_region_disagrees_with_record",
    "missing_single_cadastral_number", "multiple_valid_cadastral_candidates",
    "malformed_stored_cadastral_number", "cadastral_region_disagrees_with_record",
    "cadastral_region_disagrees_with_address",
)


def count_fields(counts: Counter, row: SourceLot) -> None:
    counts["retained_rows"] += 1
    kind = auction_timing_kind(row)
    dates = {field: source_auction_date(row, field) for field in AUCTION_DATE_FIELDS}
    missing_application = any(dates[field] is None for field in AUCTION_DATE_FIELDS[:2])
    for field in AUCTION_DATE_FIELDS[:2]:
        if dates[field] is None:
            counts[f"missing_{field}"] += 1
    if kind in NO_AUCTION:
        counts["auction_at_not_applicable"] += 1
    elif kind != "auction":
        counts["auction_type_unknown"] += 1
        if not missing_application and dates["auction_at"] is None:
            counts["unresolved_only_unknown_auction_type"] += 1
    missing_auction = kind == "auction" and dates["auction_at"] is None
    if missing_auction:
        counts["missing_auction_at_known_auction"] += 1
    if missing_application or missing_auction:
        counts["missing_any_applicable_date"] += 1
    if any(dates[field] is None and getattr(row, field) is not None for field in AUCTION_DATE_FIELDS):
        counts["stored_date_not_displayed"] += 1

    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    if raw.get("detail_identity_verified") is True and raw.get("detail_external_id") == row.external_id:
        counts["exact_detail_identity"] += 1
        if raw.get("date_conflicts"):
            counts["explicit_date_conflict"] += 1
    address = str(row.address or "").strip()
    if not address:
        counts["missing_address"] += 1
    elif row.category in HOUSE_CATEGORIES and not HOUSE_NUMBER.search(address):
        counts["house_category_address_without_explicit_house_marker"] += 1
    region = normalize_region_code(row.region_code) or normalize_region_code(row.region_name)
    address_region = region_code_from_text(address)
    if region and address_region and region != address_region:
        counts["address_region_disagrees_with_record"] += 1

    candidates = raw.get("cadastral_numbers")
    if isinstance(candidates, list) and len({
        normalize_cadastral_number(value) for value in candidates
        if isinstance(value, str) and CADASTRAL_RE.fullmatch(value.strip())
    }) > 1:
        counts["multiple_valid_cadastral_candidates"] += 1
    cadastre = str(row.cadastral_number or "").strip()
    if not cadastre:
        counts["missing_single_cadastral_number"] += 1
        return
    if not CADASTRAL_RE.fullmatch(cadastre):
        counts["malformed_stored_cadastral_number"] += 1
        return
    cadastre_region = region_code_from_cadastral_number(normalize_cadastral_number(cadastre))
    if region and cadastre_region and region != cadastre_region:
        counts["cadastral_region_disagrees_with_record"] += 1
    if address_region and cadastre_region and address_region != cadastre_region:
        counts["cadastral_region_disagrees_with_address"] += 1


def build_report(session, *, runs: int) -> dict:
    if not 1 <= runs <= 10:
        raise ValueError("runs must be between 1 and 10")
    recent = session.execute(
        select(LotSyncSourceRun, LotSyncRun.trigger_type).join(
            LotSyncRun, LotSyncRun.id == LotSyncSourceRun.sync_run_id,
        ).where(
            LotSyncSourceRun.source_system == SOURCE,
            LotSyncSourceRun.finished_at.is_not(None),
            LotSyncRun.trigger_type != "auction_dates",
        ).order_by(LotSyncSourceRun.finished_at.desc(), LotSyncSourceRun.id.desc()).limit(runs)
    ).all()
    counts = {run.sync_run_id: Counter(dict.fromkeys(METRICS, 0)) for run, _ in recent}
    if counts:
        for row in session.scalars(
            select(SourceLot).where(SourceLot.source_system == SOURCE, SourceLot.last_sync_run_id.in_(counts))
            .execution_options(yield_per=300)
        ):
            count_fields(counts[row.last_sync_run_id], row)
    return {
        "source": SOURCE,
        "cohort": "current_rows_last_seen_in_each_run_not_historic_snapshot",
        "location_checks": "stored_signals_not_independently_verified_wrong",
        "provider_requests": 0,
        "database_writes": 0,
        "runs": [
            {
                "id": run.sync_run_id,
                "finished_at_utc": run.finished_at.isoformat(),
                "trigger_type": trigger,
                "status": run.status,
                "pages_scanned": run.pages_scanned,
                "items_seen_by_run": run.items_seen,
                "items_failed_by_run": run.items_failed,
                "items_archived_by_run": run.items_archived,
                "metrics": dict(counts[run.sync_run_id]),
            }
            for run, trigger in recent
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3, choices=range(1, 11))
    args = parser.parse_args()
    try:
        with SessionLocal() as session:
            dialect = session.get_bind().dialect.name
            if dialect == "postgresql":
                session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            elif dialect == "sqlite":
                session.execute(text("PRAGMA query_only = ON"))
            else:
                raise RuntimeError("Unsupported read-only dialect")
            try:
                print(json.dumps(build_report(session, runs=args.runs), ensure_ascii=False))
            finally:
                session.rollback()
                if dialect == "sqlite":
                    session.execute(text("PRAGMA query_only = OFF"))
                    session.rollback()
    except Exception as error:
        print(json.dumps({"source": SOURCE, "error_type": type(error).__name__, "database_writes": 0}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
