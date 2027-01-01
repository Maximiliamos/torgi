"""One read-only background scan per API process, independent of dashboard polling."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import hashlib
import json
import logging
import threading
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bankrotai.connectors.etp_sources.profiles import PROFILES
from bankrotai.core import get_settings
from bankrotai.db import GeoFailure, LotSyncRun, LotSyncSourceRun, ProcessedLot, SessionLocal, SourceLot, utc_now
from bankrotai.services.geo_building_projection import public_geo_projection_condition
from bankrotai.services.map_lifecycle import active_map_condition
from bankrotai.services.map_property_eligibility import (
    map_property_eligible, map_property_evidence_columns, map_source_join_condition,
)
from bankrotai.services.scheduled_ingestion_modes import SCHEDULED_SOURCE_IDS
from bankrotai.services.source_auction_facts import (
    AUCTION_DATE_FIELDS, auction_timing_kind, source_auction_date,
)

_EXCLUDED = {"fedresurs.ru", "tbankrot.ru"}
_PROFILES = {p.source_id: p for p in PROFILES}
SOURCES = sorted((_PROFILES.keys() | set(SCHEDULED_SOURCE_IDS)) - _EXCLUDED)
FIELDS = ("active", "start_missing", "end_missing", "auction_missing", "unknown_no_clock",
          "offer", "geo_missing", "input_missing", "inverted", "price_missing", "notice_zero", "price_unchecked",
          "address_missing", "date_conflict", "date_unobserved", "cadastre_missing", "geo_no_match", "geo_validation", "geo_network", "geo_terminal", "geo_pending")
_GEO_BUCKETS = {"deferred_no_match": "geo_no_match", "deferred_validation": "geo_validation",
                "network_wait": "geo_network", "terminal": "geo_terminal"}
_lock = threading.Lock()
_snapshot: dict[str, Any] | None = None
_refreshing = False
_failed = False
_next_refresh = 0.0


def count_sales(rows) -> dict[str, dict[str, int]]:
    from bankrotai.services.geo_parking_precision import parking_map_point_rejection

    result = {source: dict.fromkeys(FIELDS, 0) for source in SOURCES}
    for row in rows:
        if row.source_system not in result or not map_property_eligible(row._mapping):
            continue
        start, end, clock = (source_auction_date(row, key) for key in AUCTION_DATE_FIELDS)
        kind = auction_timing_kind(row)
        counts = result[row.source_system]
        counts["active"] += 1
        from bankrotai.services.roseltorg_dates import confirmed_day
        counts["start_missing"] += kind != "direct_sale" and start is None and not confirmed_day(row)
        counts["end_missing"] += kind != "direct_sale" and end is None
        counts["inverted"] += bool(start and end and start > end)
        counts["auction_missing"] += kind == "auction" and clock is None
        counts["unknown_no_clock"] += kind == "unknown" and clock is None
        counts["offer"] += kind == "public_offer"
        if row._mapping.get("public_geo_projection_available") is False or parking_map_point_rejection(row._mapping):
            counts["geo_missing"] += 1
            counts["geo_validation"] += 1
        elif row.current_geo_lat is None or row.current_geo_lon is None:
            counts["geo_missing"] += 1
            counts[_GEO_BUCKETS.get(row.geo_status, "geo_pending")] += 1
        counts["price_missing"] += not row.start_price or row.start_price < 0
        address = (row.address or "").strip()
        cadastre = (row.cadastral_number or "").strip()
        counts["address_missing"] += not address
        counts["cadastre_missing"] += not cadastre
        counts["input_missing"] += not (address or cadastre)
        raw = row.raw_data if isinstance(row.raw_data, dict) else {}
        receipt = raw.get("map_auction_dates_refresh")
        if row.source_system == "bidexpert.ru" and (not row.start_price or row.start_price < 0):
            checked = (isinstance(receipt, dict) and receipt.get("source_system") == row.source_system
                       and receipt.get("external_id") == row.external_id and receipt.get("bidexpert_facts_checked") is True
                       and receipt.get("outcome") in ("completed", "no_date_found"))
            counts["price_unchecked"] += not checked
            counts["notice_zero"] += bool(checked and isinstance(receipt, dict) and kind == "notice" and receipt.get("initial_price_state") == "zero")
        if (isinstance(receipt, dict) and receipt.get("source_system") == row.source_system
                and receipt.get("external_id") == row.external_id
                and receipt.get("outcome") in ("completed", "no_date_found")):
            counts["date_conflict"] += bool(receipt.get("conflicting_date_fields"))
            counts["date_unobserved"] += kind != "direct_sale" and bool(receipt.get("unobserved_date_fields"))
    return result


def scan(session: Session) -> dict[str, Any]:
    source, lot = SourceLot, ProcessedLot
    query = select(
        source.source_system, source.external_id, source.raw_data, *map_property_evidence_columns(),
        source.application_start_at, source.application_deadline, source.auction_at,
        lot.current_geo_lat, lot.current_geo_lon, lot.cadastral_number, lot.start_price,
        public_geo_projection_condition(lot).label("public_geo_projection_available"),
        GeoFailure.status.label("geo_status"),
    ).select_from(source).join(lot, map_source_join_condition()).outerjoin(
        GeoFailure, (GeoFailure.lot_id == lot.id) & GeoFailure.resolved_at.is_(None)
    ).where(
        lot.duplicate_of_id.is_(None), active_map_condition(), source.source_system.in_(SOURCES),
    ).execution_options(yield_per=150)
    return {"as_of": utc_now().isoformat(), "counts": count_sales(session.execute(query))}


def _store():
    from redis import Redis
    config = get_settings()
    database = hashlib.sha256(config.database_url.encode()).hexdigest()[:20]
    return (Redis.from_url(config.redis_url, socket_timeout=1, socket_connect_timeout=1),
            f"bankrotai:sales:v3:{database}")


def _cached_snapshot(client, key):
    raw = client.get(key)
    if not raw:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("counts"), dict):
        return None
    if not all(isinstance(data["counts"].get(source), dict) and all(
        type(data["counts"][source].get(field)) is int and data["counts"][source][field] >= 0
        for field in FIELDS) for source in SOURCES):
        return None
    if not isinstance(data.get("as_of"), str) or datetime.fromisoformat(data["as_of"]) > utc_now():
        return None
    return data


def _refresh() -> None:
    global _refreshing, _failed, _snapshot, _next_refresh
    delay = 120.0
    failed = True
    client = None
    key = ""
    try:
        try:
            client, key = _store()
            cached = _cached_snapshot(client, key)
            if cached:
                with _lock:
                    if not _snapshot or cached["as_of"] > _snapshot["as_of"]:
                        _snapshot = cached
                remaining = 300 - (time.time() - float(cached.get("completed", 0)))
                if 0 < remaining <= 300:
                    failed, delay = False, remaining
                    return
        except Exception:
            logging.getLogger(__name__).warning("Sales snapshot cache unavailable", exc_info=True)
        with SessionLocal() as session:
            conn = session.connection()
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            conn.exec_driver_sql("SET LOCAL max_parallel_workers_per_gather=0")
            if client is not None and not conn.exec_driver_sql(
                "SELECT pg_try_advisory_xact_lock(724822, 1491)"
            ).scalar_one():
                failed, delay = False, 15.0
                return
            data = scan(session)
            data["completed"] = time.time()
            with _lock:
                _snapshot = data
            failed, delay = False, 300.0
            if client is not None:
                try:
                    client.set(key, json.dumps(data), ex=86400)
                except Exception:
                    logging.getLogger(__name__).warning("Cannot save sales snapshot", exc_info=True)
    except Exception:
        logging.getLogger(__name__).exception("Could not refresh real estate sale counts")
    finally:
        with _lock:
            _failed = failed
            _next_refresh = time.monotonic() + delay
            _refreshing = False


def _ensure_refresh():
    global _refreshing, _failed, _next_refresh
    with _lock:
        if not _refreshing and time.monotonic() >= _next_refresh:
            _refreshing = True
            try:
                threading.Thread(target=_refresh, name="sales-quality", daemon=True).start()
            except RuntimeError:
                _refreshing, _failed = False, True
                _next_refresh = time.monotonic() + 120
                logging.getLogger(__name__).exception("Could not start sales snapshot")
        return _snapshot, _refreshing or (_snapshot is None and not _failed), _failed


def _warm_reliability():
    """Prime the process-local cache through the same read-only path as the dashboard."""
    try:
        from bankrotai.services.reliability import prepare_reliability_snapshot, reliability_summary

        with SessionLocal() as session:
            prepare_reliability_snapshot(session)
            reliability_summary(session)
    except Exception:
        logging.getLogger(__name__).exception("Reliability startup warmup failed")


@asynccontextmanager
async def sales_lifespan(app):
    stop = threading.Event()

    def warm():
        while not stop.is_set():
            _ensure_refresh()
            stop.wait(15)

    if get_settings().database_url.startswith("postgres"):
        threading.Thread(target=warm, name="sales-warmup", daemon=True).start()
        if get_settings().is_production:
            threading.Thread(target=_warm_reliability, name="reliability-warmup", daemon=True).start()
    try:
        yield
    finally:
        stop.set()


def catalogue_scanned(record: Any) -> bool:
    """A scan can reach its last page without enabling missing-lot reconciliation."""
    if not record or record.status != "success" or record.items_failed or record.quarantined:
        return False
    if record.complete_source_run:
        return True
    if not record.pages_scanned or record.phase != "complete" or record.cursor:
        return False
    if record.reached is not None:
        return record.reached is True
    # Older nationwide regional scans expose both the last region and end cursor.
    return bool(record.source_system == "torgi-russia.ru" and record.total
                and record.current == record.total and record.total > 0
                and record.has_cursor)


def sales_quality(session: Session) -> dict[str, Any]:
    history = LotSyncSourceRun
    runs = LotSyncRun
    catalogue = runs.trigger_type.in_((
        "scheduled_incr", "scheduled_retry", "scheduled_full", "scheduled_fast",
        "manual_full", "manual_fast", "manual_source_full", "manual_source_incr", "manual_fogsoft", "manual_etp_campaign",
    ))
    order = (runs.created_at.desc(), runs.id.desc())
    run = session.execute(select(runs.created_at, runs.status, runs.trigger_type, runs.id, runs.checkpoint_json)
                          .where(catalogue).order_by(*order).limit(1)).first()
    # Separate schedule-attempt evidence from the actual catalogue parent and all per-source KPIs.
    pause = session.execute(select(runs.created_at, runs.result_json).where(runs.trigger_type == "scheduled_pause",
        runs.status == "skipped").order_by(*order).limit(1)).first()
    checkpoint = history.checkpoint_json
    quarantine = checkpoint["quarantined_records"].as_integer()
    successes = dict(session.execute(
        select(history.source_system, func.max(history.finished_at))
        .join(runs, runs.id == history.sync_run_id)
        .where(catalogue, history.status == "success", history.complete_source_run.is_(True),
               history.items_failed == 0, func.coalesce(quarantine, 0) == 0)
        .group_by(history.source_system)
    ).all())
    # Rank narrow rows before reading potentially large checkpoints.
    ranked = (select(history.id, func.row_number().over(
        partition_by=history.source_system, order_by=order).label("position"))
        .join(runs, runs.id == history.sync_run_id).where(catalogue).subquery())
    progress = {r.source_system: r for r in session.execute(
        select(history.source_system, history.status, history.items_seen, history.items_failed,
               history.pages_scanned, history.items_inserted, history.complete_source_run,
               runs.created_at, runs.id.label("run_id"), runs.trigger_type, runs.status.label("parent"),
               checkpoint["catalogue_end_reached"].as_boolean().label("reached"),
               checkpoint["source_scope"].as_string().label("source_scope"),
               checkpoint["catalogue_walk_complete"].as_boolean().label("walk_complete"),
               checkpoint["phase"].as_string().label("phase"),
               checkpoint["resume_cursor"].as_string().label("cursor"),
               checkpoint["progress_current"].as_integer().label("current"),
               checkpoint["progress_total"].as_integer().label("total"),
               checkpoint["resume_cursor"].is_not(None).label("has_cursor"),
               checkpoint["items_rejected"].as_integer().label("rejected"),
               quarantine.label("quarantined"))
        .select_from(history).join(ranked, ranked.c.id == history.id)
        .join(runs, runs.id == history.sync_run_id).where(ranked.c.position == 1))}
    failed: dict[str, Any] = {}
    failures = runs.checkpoint_json["preflight"]["failed_sources"]
    for attempt in session.execute(select(runs.created_at, runs.id, runs.trigger_type,
                                          failures.label("sources")).where(catalogue).order_by(*order)):
        for source in attempt.sources or ():
            failed.setdefault(source, attempt)
    snapshot: dict[str, Any] | None
    if session.get_bind().dialect.name == "sqlite":
        snapshot, refreshing, error = scan(session), False, False
    else:
        snapshot, refreshing, error = _ensure_refresh()
    pending: set[str] = set()
    if run and run.status in {"running", "queued"}:
        preflight = (run.checkpoint_json or {}).get("preflight") or {}
        pending.update(preflight.get("required_sources") or ())
    items = []
    for source in SOURCES:
        record = progress.get(source)
        profile = _PROFILES.get(source)
        status = "blocked" if profile and profile.status == "blocked" else "unknown"
        attempt = record
        failure = failed.get(source)
        if failure and (not record or (failure.created_at, failure.id) > (record.created_at, record.run_id)):
            attempt, record = failure, None
            status = "preflight_failed"
        if run and source in pending and (not record or record.run_id != run.id):
            attempt, record = run, None
            status = "preflight_failed" if failure and failure.id == run.id else "queued"
        if record:
            status = record.status
            if record.parent not in {"queued", "running"} and status in {"queued", "running"}:
                status = "interrupted"
        complete = bool(record and status == "success" and record.complete_source_run
                        and not record.items_failed and not record.quarantined)
        selected_complete = bool(record and record.source_scope == "fogsoft_acceptance_v1"
                                 and record.walk_complete is True and catalogue_scanned(record))
        if source == "akosta.info" and record:
            # The donut and sales panel must use one scoped, fresh receipt contract.
            from bankrotai.services.quality import _source_age_seconds
            from bankrotai.services.selected_catalogue_health import acceptance_catalogue
            latest = session.scalar(select(history).where(history.source_system == source)
                                    .order_by(history.started_at.desc(), history.id.desc()).limit(1))
            _, selected_complete, _ = acceptance_catalogue(session, source, latest, utc_now(), _source_age_seconds)
        items.append({"source": source, "status": status,
                      "run_at": attempt.created_at if attempt else None,
                      "trigger": attempt.trigger_type if attempt else None,
                      "complete": complete, "catalogue_scanned": catalogue_scanned(record),
                      "acceptance_catalogue_complete": selected_complete,
                      "rejected": record.rejected if record else None,
                      "quarantined": record.quarantined if record else None,
                      "last_complete": successes.get(source),
                      "pages": record.pages_scanned if record else None,
                      "added": record.items_inserted if record else None,
                      "seen": record.items_seen if record else None,
                      "errors": record.items_failed if record else None,
                      "counts": snapshot["counts"].get(source) if snapshot else None})
    return {"items": items, "refreshing": refreshing, "error": error,
            "as_of": snapshot["as_of"] if snapshot else None,
            "run_at": run.created_at if run else None, "run_status": run.status if run else None,
            "scheduled_pause_at": pause.created_at if pause else None,
            "scheduled_pause_reason": (pause.result_json or {}).get("reason") if pause else None}
