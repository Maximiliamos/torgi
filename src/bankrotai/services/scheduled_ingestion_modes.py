"""Source-spec resolution for scheduled and targeted nationwide ingestion."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import or_

from bankrotai.db import LotSyncSourceRun, session_scope
from bankrotai.services.ingestion import default_source_specs, fast_source_specs, source_full_specs
from bankrotai.services.ingestion_incremental import incremental_specs, retry_specs
from bankrotai.services.etp_incremental_specs import ADDITIONAL_ETP_SOURCE_IDS


SEVEN_SOURCE_IDS = frozenset({
    "torgi.gov.ru",
    "lot-online.ru",
    "torgi-russia.ru",
    "bidexpert.ru",
    "m-ets.ru",
    "cdtrf.ru",
    "nistp.ru",
})
SCHEDULED_SOURCE_IDS = SEVEN_SOURCE_IDS | frozenset(ADDITIONAL_ETP_SOURCE_IDS) | {"fedresurs.ru"}


def required_scheduled_source_ids(paused: Callable[[str], bool]) -> frozenset[str]:
    """Owner-paused sources are outside the requested scheduled cohort."""
    return frozenset(source for source in SCHEDULED_SOURCE_IDS if not paused(source))


def production_scheduled_specs() -> tuple[Any, ...]:
    specs = tuple(spec for spec in default_source_specs() if str(spec.source_id) in SCHEDULED_SOURCE_IDS)
    observed = [str(spec.source_id) for spec in specs]
    if set(observed) != SCHEDULED_SOURCE_IDS or len(observed) != len(set(observed)):
        raise RuntimeError("Scheduled source specification is incomplete or duplicated")
    return specs


def production_seven_specs() -> tuple[Any, ...]:
    specs = tuple(
        spec for spec in default_source_specs()
        if str(spec.source_id) in SEVEN_SOURCE_IDS
    )
    observed = {str(spec.source_id) for spec in specs}
    if observed != SEVEN_SOURCE_IDS:
        missing = sorted(SEVEN_SOURCE_IDS - observed)
        raise RuntimeError(f"Seven-source production spec incomplete: {missing}")
    return specs


def fast_nationwide_source_specs(
    unpaused: Callable[[tuple[Any, ...]], tuple[Any, ...]],
) -> tuple[Any, ...]:
    with session_scope() as session:
        latest_gis = (
            session.query(LotSyncSourceRun)
            .filter_by(
                source_system="torgi.gov.ru",
                status="success",
            )
            .filter(or_(
                LotSyncSourceRun.complete_source_run.is_(True),
                (LotSyncSourceRun.checkpoint_json["full_walk_requested"].as_boolean().is_(True)
                 & LotSyncSourceRun.checkpoint_json["catalogue_walk_complete"].as_boolean().is_(True)),
            ))
            .order_by(LotSyncSourceRun.finished_at.desc())
            .first()
        )
        overlap_start = (
            latest_gis.finished_at
            if latest_gis and latest_gis.finished_at
            else datetime.now(timezone.utc)
        ) - timedelta(days=1)
    return unpaused(
        fast_source_specs(gis_publish_date_from=overlap_start.date().isoformat())
    )


def resolve_nationwide_specs(
    mode: str,
    unpaused: Callable[[tuple[Any, ...]], tuple[Any, ...]],
) -> tuple[Any, ...]:
    if mode == "fast":
        return fast_nationwide_source_specs(unpaused)
    if mode == "full":
        return unpaused(default_source_specs())
    if mode == "incremental":
        return unpaused(incremental_specs(production_scheduled_specs()))
    if mode.startswith("source-fast:"):
        source_system = mode.removeprefix("source-fast:")
        specs = tuple(
            spec
            for spec in fast_nationwide_source_specs(unpaused)
            if spec.source_id == source_system
        )
        if not specs:
            raise ValueError(f"Unsupported source-only fast sync: {source_system}")
        return specs
    if mode.startswith("source-incremental:"):
        return retry_specs(
            default_source_specs(), mode.removeprefix("source-incremental:")
        )
    if mode.startswith("source:"):
        return source_full_specs(mode.removeprefix("source:"))
    raise ValueError(f"Unsupported nationwide sync mode: {mode}")


def scheduled_specs(
    mode: str,
    unpaused: Callable[[tuple[Any, ...]], tuple[Any, ...]],
) -> tuple[Any, ...]:
    base = production_scheduled_specs()
    return unpaused(incremental_specs(base) if mode == "incremental" else base)


def retry_spec_count(source_system: str, source_mode: str) -> tuple[str, int]:
    if source_mode == "fast":
        return f"source-fast:{source_system}", 1
    if source_mode == "incremental":
        specs = retry_specs(default_source_specs(), source_system)
        return f"source-incremental:{source_system}", len(specs)
    if source_mode == "full":
        return f"source:{source_system}", len(source_full_specs(source_system))
    raise ValueError(f"Unsupported source retry mode: {source_mode}")


def queue_fedresurs_continuation(
    result: dict[str, Any], *, paused: Callable[[str], bool], enqueue: Callable[..., Any],
) -> list[dict[str, Any]]:
    """Queue at most one continuation; other sources keep their existing retry policy."""
    planned = any(
        isinstance(source, dict) and source.get("source_system") == "fedresurs.ru"
        and source.get("status") == "partial" and source.get("error") == "fedresurs_cycle_continuation"
        for source in result.get("sources", [])
    )
    if not planned or paused("fedresurs.ru"):
        return []
    try:
        queued = enqueue(args=["fedresurs.ru", "incremental"], countdown=60)
        return [{"source_system": "fedresurs.ru", "status": "queued", "task_id": str(queued.id),
                 "reason": "regional_cycle_continuation"}]
    except Exception as exc:
        return [{"source_system": "fedresurs.ru", "status": "schedule_failed", "error": str(exc)[:500]}]


def longest_walks_first(session, specs):
    """Start long catalogues early within the existing worker/time budget."""
    from sqlalchemy import select
    from bankrotai.db import LotSyncRun, utc_now

    durations: dict[str, float] = {}
    cutoff = utc_now() - timedelta(days=7)
    for source, start, end in session.execute(
        select(LotSyncSourceRun.source_system, LotSyncSourceRun.started_at, LotSyncSourceRun.finished_at)
        .join(LotSyncRun, LotSyncRun.id == LotSyncSourceRun.sync_run_id)
        .where(LotSyncRun.trigger_type.in_(("scheduled_incr", "scheduled_full", "manual_full")),
               LotSyncSourceRun.started_at >= cutoff, LotSyncSourceRun.finished_at.is_not(None))
    ):
        if start and end:
            durations[source] = max(durations.get(source, 0), (end - start).total_seconds())
    return tuple(sorted(specs, key=lambda spec: -durations.get(spec.source_id, 0)))


def order_catalogues(session_factory, run_id, specs):
    from bankrotai.db import LotSyncRun

    with session_factory() as session:
        run = session.get(LotSyncRun, run_id)
        if run and run.trigger_type in {"scheduled_incr", "scheduled_full", "manual_full"}:
            return longest_walks_first(session, specs)
    return specs
