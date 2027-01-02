"""Resume scheduled date enrichment from durable history after the worker becomes free."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from bankrotai.connectors.registry import connector_registry
from bankrotai.db import LotSyncRun, LotSyncSourceRun, utc_now
from bankrotai.services.ingestion import SyncAlreadyRunningError
from bankrotai.services.map_page_write import MapPromotionBusy
from bankrotai.services.map_auction_dates import (
    CATALOGUE_TRIGGERS, MAX_AGE, MapAuctionDateRefresh, catalogue_on_hold, date_refresh_specs, source_access_error,
)
from bankrotai.services.map_publication_job import GEO_YIELD_KEY

AUTO = "scheduled_auction_dates"
# Leave time for an in-flight GEO batch, the 180s map quiet period,
# the minute watchdog and promotion. Stay below the 15-minute recovery tick.
_CLOSURE_WINDOW_SECONDS = 12 * 60


def _ready_deferred_sources(session) -> list[str]:
    """Recover a source skipped in an earlier wave only after its gate is ready."""
    run, step = LotSyncRun, LotSyncSourceRun
    ranked = (
        select(step.source_system.label("source"), step.checkpoint_json["phase"].as_string().label("phase"),
               func.row_number().over(
                   partition_by=step.source_system,
                   order_by=(run.created_at.desc(), run.id.desc(), step.id.desc()),
               ).label("position"))
        .join(run, run.id == step.sync_run_id)
        .where(run.trigger_type == "auction_dates", run.triggered_by == AUTO,
               step.finished_at.is_not(None), step.source_system != "tbankrot.ru")
    ).subquery()
    known = set(connector_registry.source_ids())
    candidates = session.scalars(select(ranked.c.source).where(
        ranked.c.position == 1, ranked.c.phase == "access_deferred",
    ).order_by(ranked.c.source))
    # Access is checked again by the worker before every request. Terminal
    # source-stopped (e.g. direct 403) and still-paused sources are not revived.
    return [source for source in candidates if source in known and source_access_error(session, source) is None]


def _pending_card_fields(source, counts):
    return any(counts.get(k) for k in ("start_missing", "end_missing", "auction_missing")) or (
        source == "bidexpert.ru" and bool(counts.get("price_unchecked"))
    )


def missing_sources(session, now):
    """Revisit gaps without enabling catalogue discovery or resetting full-card leases."""
    if session.get_bind().dialect.name != "postgresql":
        return []
    from bankrotai.services.sales_quality import SOURCES, _cached_snapshot, _store
    try:
        snapshot = _cached_snapshot(*_store())
    except Exception:
        logging.getLogger(__name__).warning("No sales snapshot for early date retries")
        return []
    if not snapshot:
        return []
    totals = snapshot["counts"]
    gaps = [name for name in SOURCES if _pending_card_fields(name, totals[name])]
    step = LotSyncSourceRun
    recent = set(session.scalars(select(step.source_system).where(
        step.source_system.in_(gaps), step.started_at > now - timedelta(hours=1))))
    return [s for s in gaps if s not in recent and source_access_error(session, s) is None]


def scheduled_plan(session, *, now, parent_run_id=None) -> tuple[bool, list[str] | None]:
    """Full sweep after a catalogue, or recover an interrupted continuation once idle."""
    if catalogue_on_hold(session):
        return False, None
    run = LotSyncRun
    if session.scalar(select(run.id).where(run.status.in_(("running", "queued"))).limit(1)):
        return False, None
    latest = session.scalar(select(run).where(
        run.trigger_type == "auction_dates", run.triggered_by == AUTO
    ).order_by(run.created_at.desc(), run.id.desc()).limit(1))
    if parent_run_id and (latest is None or latest.id != parent_run_id):
        return False, None
    if latest is None:
        return True, None
    catalogue = session.scalar(select(run.finished_at).where(
        run.trigger_type.in_(CATALOGUE_TRIGGERS),
        run.status.in_(("success", "partial", "failed")), run.finished_at.is_not(None),
    ).order_by(run.finished_at.desc()).limit(1))
    if catalogue and catalogue > latest.created_at:
        return True, None
    age = now - (latest.finished_at or latest.created_at)
    if not parent_run_id and age < timedelta(minutes=15):
        return False, None
    more = (latest.result_json or {}).get("more_sources")
    deferred = _ready_deferred_sources(session)
    if more or deferred:
        # A long chain of bounded continuations must also revisit sources
        # whose cards became eligible again after the first wave.
        step = LotSyncSourceRun
        last = func.max(step.started_at)
        overdue = session.scalars(
            select(step.source_system).join(run, run.id == step.sync_run_id)
            .where(run.trigger_type == "auction_dates", run.triggered_by == AUTO,
                   step.source_system.notin_(("tbankrot.ru", "fedresurs.ru")))
            .group_by(step.source_system).having(last <= now - MAX_AGE)
            .order_by(last, step.source_system)
        )
        ready = [name for name in overdue if source_access_error(session, name) is None]
        return True, list(dict.fromkeys([*missing_sources(session, now), *(more or ()), *deferred, *ready]))
    if latest.status == "failed":
        return age >= timedelta(hours=1), None
    if age < MAX_AGE and (gaps := missing_sources(session, now)):
        return True, gaps
    return age >= MAX_AGE, None


def run_date_refresh(task, factory, settings, mark_dirty, *, sources=None, include_unmapped=True,
                     scheduled=False, parent_run_id=None) -> dict[str, Any]:
    if settings.api_read_only:
        raise PermissionError("Auction date refresh requires the trusted write worker")
    if scheduled:
        with factory() as session:
            if catalogue_on_hold(session):
                return {"status": "skipped", "reason": "catalogue_paused"}
            due, sources = scheduled_plan(session, now=utc_now(), parent_run_id=parent_run_id)
        if not due:
            return {"status": "skipped", "reason": "busy_or_not_due"}
    if scheduled:
        from bankrotai.services.scheduled_ingestion_modes import SCHEDULED_SOURCE_IDS

        sources = sorted(SCHEDULED_SOURCE_IDS if sources is None else SCHEDULED_SOURCE_IDS.intersection(sources))
    specs = date_refresh_specs(factory, sources=sources, include_unmapped=include_unmapped)
    if not specs:
        return {"status": "skipped", "reason": "no_active_publication_sources"}
    service = MapAuctionDateRefresh(factory, scheduled=scheduled, include_unmapped=include_unmapped,
                                    refresh_closures=True, refresh_geo_inputs=True, refresh_card_facts=True)
    try:
        run_id = service.create_run(triggered_by=AUTO if scheduled else "map_auction_dates",
                                    trigger_type="auction_dates", total_sources=len(specs))
    except MapPromotionBusy as exc:
        raise task.retry(exc=exc, countdown=60, max_retries=10) from exc
    except SyncAlreadyRunningError as exc:
        if scheduled:
            return {"status": "skipped", "reason": "busy_or_not_due"}
        raise task.retry(exc=exc, countdown=300, max_retries=96)
    result = asyncio.run(service.run(run_id, specs))
    result["run_id"] = run_id
    continuation_delay = 30
    if any(result.get(key) for key in ("restored_publications", "closed_publications",
                                       "date_fields_updated", "geo_inputs_filled", "bidexpert_card_facts")):
        try:
            from redis import Redis
            with Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2) as client:
                mark_dirty(client)
                if result.get("closed_publications") and result.get("more_sources"):
                    continuation_delay = _CLOSURE_WINDOW_SECONDS
                    # The build lock takes over once the map worker starts.
                    try:
                        client.set(GEO_YIELD_KEY, "1", ex=_CLOSURE_WINDOW_SECONDS - 120)
                    except Exception:
                        logging.getLogger(__name__).exception("Could not defer GEO after auction closures")
            result["map_dataset_build"] = {"status": "dirty"}
        except Exception as exc:
            logging.getLogger(__name__).exception("Could not request publication after date refresh")
            result["map_dataset_build"] = {"status": "schedule_failed", "error_type": type(exc).__name__}
    if result.get("more_sources"):
        kwargs = {"sources": result["more_sources"], "include_unmapped": include_unmapped}
        if scheduled:
            kwargs.update(scheduled=True, parent_run_id=run_id)
        try:
            continuation = task.apply_async(kwargs=kwargs, countdown=continuation_delay)
        except Exception as exc:
            # The next beat tick recovers more_sources from the completed run.
            logging.getLogger(__name__).exception("Could not request the next exact-card wave")
            result["continuation"] = {"status": "schedule_failed", "error_type": type(exc).__name__}
        else:
            result["continuation_task_id"] = str(continuation.id)
    with factory() as session:
        persisted = session.get(LotSyncRun, run_id)
        if persisted is not None:
            persisted.result_json = result
            session.commit()
    return result
