"""Read-only P16 production baseline on the *currently running* Home DB.

Only aggregate counts and numeric ProcessedLot IDs are emitted. No raw titles,
addresses, documents, cookies, secrets or arbitrary SourceLot details.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from bankrotai.db import (
    AppSetting, CanonicalLot, LotSyncRun, LotSyncSourceRun, MapDataset,
    ProcessedLot, SessionLocal, SourceLot,
)
from bankrotai.services.ingestion import default_source_specs
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.map_date_repair_queue import read_postdeploy_date_repair_status
from bankrotai.services.map_auction_dates import (
    MAX_AGE, RECEIPT, VERSION, has_public_offer_period, needs_date_refresh,
    published_map_lot_ids, source_access_error,
)
from bankrotai.services.source_resilience import source_resilience_status
from bankrotai.services.source_auction_facts import AUCTION_DATE_FIELDS, auction_timing_kind, source_auction_date

ACTIVE = {"active", "open", "scheduled", "published", "applications_submission"}
PROPERTY = {
    "land", "real_estate", "apartment", "house", "commercial", "commercial_room",
    "commercial_building", "commercial_building_with_land", "parking", "unfinished",
    "complex", "office", "retail", "living",
}
MOVABLE = ("moped", "motorcycle", "car", "vehicle", "transport", "movable")
AUTO = {"torgi.gov.ru", "lot-online.ru", "bidexpert.ru", "torgi-russia.ru"}


def date_repair_queue_status(session) -> dict | None:
    """Read the postdeploy marker and Celery result metadata without enqueueing."""
    def lookup(task_id: str):
        from bankrotai.tasks import celery_app

        result = celery_app.AsyncResult(task_id)
        state = result.state
        return state, result.result if state == "SUCCESS" else None

    try:
        return read_postdeploy_date_repair_status(session, task_status_lookup=lookup)
    except Exception as exc:
        return {"status": "unavailable", "error_type": type(exc).__name__}


def build_date_report(session, *, now=None) -> dict:
    """Count the same exact publications and visible dates as the map refresh.

    No provider calls, credentials, raw payloads or error text leave this report.
    Counts of journal attempts are deliberately separate from unique map IDs.
    """
    now = now or datetime.now(timezone.utc)
    current = session.scalar(select(MapDataset).where(MapDataset.is_current.is_(True)))
    ids = sorted(published_map_lot_ids(session))
    by_source = defaultdict(Counter)
    matched = 0
    for offset in range(0, len(ids), 500):
        rows = session.execute(
            select(ProcessedLot.source_system, ProcessedLot.is_archived, SourceLot)
            .outerjoin(SourceLot, (ProcessedLot.id == SourceLot.processed_lot_id)
                       & (ProcessedLot.source_system == SourceLot.source_system)
                       & (ProcessedLot.external_id == SourceLot.external_id))
            .where(ProcessedLot.id.in_(ids[offset:offset + 500]))
        )
        for system, archived, row in rows:
            matched += 1
            counts = by_source[system]
            counts["map_lots"] += 1
            counts["archived_projection"] += int(archived)
            if row is None:
                counts["no_exact_source_row"] += 1
                counts["missing_deadline_or_auction"] += 1
                counts["unresolved_applicable_timing"] += 1
                continue
            dates = {field: source_auction_date(row, field) for field in AUCTION_DATE_FIELDS}
            for field, value in dates.items():
                counts[f"missing_{field}"] += int(value is None)
                counts[f"hidden_{field}"] += int(value is None and getattr(row, field) is not None)
            missing = dates["application_deadline"] is None or dates["auction_at"] is None
            counts["missing_deadline_or_auction"] += int(missing)
            counts["both_deadline_and_auction"] += int(not missing)
            offer = auction_timing_kind(row) == "public_offer"
            counts["public_offer"] += int(offer)
            counts["public_offer_period_without_auction"] += int(
                has_public_offer_period(row) and dates["auction_at"] is None
            )
            unresolved = needs_date_refresh(row)
            counts["unresolved_applicable_timing"] += int(unresolved)
            counts["applicable_timing_complete"] += int(not unresolved)
            raw = row.raw_data if isinstance(row.raw_data, dict) else {}
            receipt = raw.get(RECEIPT)
            valid = (isinstance(receipt, dict) and receipt.get("version") == VERSION
                     and receipt.get("source_system") == system
                     and receipt.get("external_id") == row.external_id)
            checked = parse_timestamp(receipt.get("checked_at_utc")) if valid else None
            recent = checked is not None and timedelta(0) <= now - checked < MAX_AGE
            if unresolved:
                # Separate missing core timing by evidence, without asserting
                # that an empty/partial parser observation proves nonpublication.
                if not valid or checked is None:
                    counts["unresolved_no_exact_receipt"] += 1
                elif receipt.get("status") == "error":
                    counts["unresolved_error_receipt"] += 1
                elif receipt.get("observed_fields"):
                    counts["unresolved_partial_observation"] += 1
                else:
                    counts["unresolved_empty_observation"] += 1
            counts["candidate_missing_start_only_not_recently_checked"] += int(
                not unresolved and dates["application_start_at"] is None and not archived and not recent
            )
            if valid and checked is not None:
                counts["refresh_receipt"] += 1
                if receipt.get("status") == "error":
                    counts["refresh_error_receipt"] += 1
                else:
                    counts["refresh_success_receipt"] += 1
                    observed = receipt.get("observed_fields")
                    if isinstance(observed, list) and any(f in observed for f in AUCTION_DATE_FIELDS):
                        counts["refresh_observed_dates"] += 1
            counts["candidate_missing_dates_not_recently_checked"] += int(
                unresolved and not archived and not recent
            )
    configured = {spec.source_id for spec in default_source_specs()}
    settings = {key.removeprefix("source_paused:"): (value, changed)
                for key, value, changed in session.execute(
                    select(AppSetting.key, AppSetting.value, AppSetting.updated_at)
                    .where(AppSetting.key.like("source_paused:%")))}
    paused = {}
    for system in sorted(configured | set(by_source)):
        value, changed = settings.get(system, ("true" if system == "tbankrot.ru" else "false", None))
        if str(value).strip().casefold() in {"1", "true", "yes", "on"}:
            paused[system] = changed.isoformat() if changed else None
    gates = {}
    for system in sorted(configured | set(by_source)):
        state = source_resilience_status(session, system, now=now)
        blocked = source_access_error(session, system)
        gates[system] = {
            "circuit_state": state["circuit_state"],
            "last_error_category": state["last_error_category"],
            "next_retry_at_utc": state["next_retry_at"].isoformat() if state["next_retry_at"] else None,
            "date_refresh_blocked": blocked is not None,
            "manual_pause": system in paused,
        }
    cutoff = (now - timedelta(hours=72)).replace(tzinfo=None)
    runs = list(session.scalars(select(LotSyncRun).where(
        LotSyncRun.trigger_type == "auction_dates", LotSyncRun.created_at >= cutoff
    ).order_by(LotSyncRun.created_at.desc())))
    journal = defaultdict(Counter)
    for offset in range(0, len(runs), 500):
        for row in session.scalars(select(LotSyncSourceRun).where(
            LotSyncSourceRun.sync_run_id.in_([run.id for run in runs[offset:offset + 500]])
        )):
            counts = journal[row.source_system]
            for field in ("items_seen", "items_updated", "items_unchanged", "items_failed"):
                counts[field] += getattr(row, field) or 0
            counts["source_attempts"] += 1
    active = session.scalar(select(LotSyncRun).where(LotSyncRun.status.in_(("queued", "running"))))
    totals = Counter()
    for counts in by_source.values():
        totals.update(counts)
    return {
        "map_version": current.version if current else None,
        "declared_map_points": current.point_count if current else 0,
        "unique_z12_lot_ids": len(ids),
        "missing_projection_rows": len(ids) - matched,
        "totals": dict(totals),
        "sources": {key: dict(value) for key, value in sorted(by_source.items())},
        "configured_sources": sorted(configured),
        "paused_sources_utc": paused,
        "source_gates": gates,
        "journal_window_hours": 72,
        "date_runs_by_status": dict(Counter(run.status for run in runs)),
        "journal_attempt_counts_by_source": {key: dict(value) for key, value in sorted(journal.items())},
        "latest_date_runs": [
            {"id": run.id, "status": run.status,
             "created_at_utc": run.created_at.isoformat(),
             "finished_at_utc": run.finished_at.isoformat() if run.finished_at else None}
            for run in runs[:10]
        ],
        "date_repair_queue": date_repair_queue_status(session),
        "active_ingestion": {
            "id": active.id, "status": active.status, "trigger_type": active.trigger_type,
            "heartbeat_at_utc": active.heartbeat_at.isoformat() if active.heartbeat_at else None,
        } if active else None,
    }


def build_report(session) -> dict:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(hours=72)
    active_provenance_ids = set(
        session.scalars(
            select(CanonicalLot.legacy_processed_lot_id)
            .join(SourceLot, SourceLot.canonical_lot_id == CanonicalLot.id)
            .where(
                CanonicalLot.legacy_processed_lot_id.isnot(None),
                SourceLot.source_system.in_(AUTO),
                SourceLot.is_active.is_(True),
                SourceLot.is_archived.is_(False),
                SourceLot.last_seen_at >= cutoff,
            )
        ).all()
    )
    totals = Counter()
    samples = defaultdict(list)
    rows = session.execute(
        select(
            ProcessedLot.id, ProcessedLot.title, ProcessedLot.description,
            ProcessedLot.category, ProcessedLot.auction_status, ProcessedLot.vin,
            ProcessedLot.source_system, ProcessedLot.cadastral_number,
            ProcessedLot.current_geo_source, ProcessedLot.current_geo_confidence,
            ProcessedLot.needs_geo_check,
        ).where(
            ProcessedLot.is_archived.is_(False),
            ProcessedLot.duplicate_of_id.is_(None),
            ProcessedLot.current_geo_lat.isnot(None),
            ProcessedLot.current_geo_lon.isnot(None),
        ).order_by(ProcessedLot.id)
    ).yield_per(500)
    for row in rows:
        totals["nonarchived_mapped_primary"] += 1
        title = (row.title or "").casefold()
        desc = (row.description or "").casefold()
        issues = set()
        if ("\u0430\u0440\u0435\u043d\u0434" in title or
            "\u0432\u0438\u0434 \u0442\u043e\u0440\u0433\u043e\u0432 : \u0430\u0440\u0435\u043d\u0434" in desc or
            "\u0432\u0438\u0434 \u0442\u043e\u0440\u0433\u043e\u0432: \u0430\u0440\u0435\u043d\u0434" in desc):
            issues.add("rental")
        if row.vin or row.category in MOVABLE or any(
            term in title for term in ("\u043c\u043e\u043f\u0435\u0434", "\u0430\u0432\u0442\u043e\u043c\u043e\u0431\u0438\u043b", "\u043c\u043e\u0442\u043e\u0446\u0438\u043a\u043b")
        ):
            issues.add("transport_movable")
        if row.auction_status not in ACTIVE:
            issues.add("closed_or_unknown")
        if row.category not in PROPERTY:
            issues.add("invalid_category")
        if row.id not in active_provenance_ids:
            issues.add("no_fresh_source_proof")
        if row.source_system in ("tbankrot", "tbankrot.ru") and row.id not in active_provenance_ids:
            issues.add("stale_tbankrot_only")
        if row.cadastral_number and row.current_geo_source not in ("nspd", "pkk", "ik12_cadastral"):
            issues.add("cadastral_unverified_geo")
        if row.needs_geo_check or row.current_geo_confidence in ("none", "low", "unknown"):
            issues.add("low_geo_quality")
        for name in sorted(issues):
            totals[name] += 1
            if len(samples[name]) < 20:
                samples[name].append(row.id)
        if issues:
            totals["candidate_problem_rows"] += 1
    return {
        "read_only": True,
        "observed_at": now.isoformat() + "Z",
        "source_proof_hours": 72,
        "counts": dict(sorted(totals.items())),
        "sample_ids": dict(sorted(samples.items())),
        "auction_dates": build_date_report(session),
        "no_mutations": True,
    }


def main() -> None:
    with SessionLocal() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            session.execute(text("SET LOCAL statement_timeout = '120s'"))
        report = build_report(session)
        session.rollback()
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
