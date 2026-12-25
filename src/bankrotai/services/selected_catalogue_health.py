"""Verify fresh selected-catalogue receipts without authorizing archival."""
from datetime import datetime
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.db import LotSyncRun, LotSyncSourceRun

_FOGSOFT_SOURCES = {"zakazrf.ru", "utender.ru"}
_SELECTED_CATALOGUE_TRIGGERS = {"scheduled_incr", "scheduled_retry", "scheduled_full", "scheduled_fast",
                              "manual_full", "manual_fast", "manual_source_full", "manual_source_incr",
                              "manual_fogsoft", "manual_etp_campaign"}


def acceptance_catalogue(
    session: Session, source: str, latest: LotSyncSourceRun | None, now: datetime,
    source_age_seconds: Callable[[Any, Any], int | None],
) -> tuple[datetime | None, bool, bool]:
    """Green means the latest *selected* catalogue was exhausted, not a full inventory."""
    if source not in _FOGSOFT_SOURCES | {"torgi-russia.ru", "alfalot.ru", "akosta.info"}:
        return None, False, False
    manual_configured = source == "utender.ru" and bool(session.scalar(
        select(LotSyncSourceRun.id).join(LotSyncRun, LotSyncRun.id == LotSyncSourceRun.sync_run_id)
        .where(LotSyncSourceRun.source_system == source, LotSyncRun.trigger_type == "manual_fogsoft").limit(1)
    ))
    run = session.scalar(select(LotSyncSourceRun)
        .join(LotSyncRun, LotSyncRun.id == LotSyncSourceRun.sync_run_id)
        .where(LotSyncSourceRun.source_system == source, LotSyncRun.trigger_type.in_(_SELECTED_CATALOGUE_TRIGGERS))
        .order_by(LotSyncRun.created_at.desc(), LotSyncSourceRun.id.desc()).limit(1))
    checkpoint = run.checkpoint_json or {} if run else {}
    scope = "fogsoft_acceptance_v1"
    if source == "akosta.info":
        from bankrotai.connectors.etp_sources.akosta import PAGE_SIZE, SCOPE
        scope = SCOPE
        total = checkpoint.get("progress_total")
        if (run is None or checkpoint.get("full_walk_requested") is not True
                or type(total) is not int or total < 0 or checkpoint.get("progress_current") != total
                or run.pages_scanned != max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
                or checkpoint.get("connector_checkpoint") is not None):
            return None, False, manual_configured
    if source == "alfalot.ru":
        from bankrotai.connectors.etp_sources.alfalot import PAGE_SIZE, PROVEN_CATALOGUE_SCOPE
        scope = PROVEN_CATALOGUE_SCOPE
        total = checkpoint.get("progress_total")
        if (run is None or checkpoint.get("full_walk_requested") is not True
                or type(total) is not int or total < 0 or checkpoint.get("progress_current") != total
                or run.pages_scanned != max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
                or checkpoint.get("connector_checkpoint") is not None):
            return None, False, manual_configured
    if source == "torgi-russia.ru":
        from bankrotai.torgi_russia import PUBLIC_REGION_FILTER_IDS
        region_count = len(PUBLIC_REGION_FILTER_IDS)
        scope = "torgi_russia_property_regions_v1"
        if (run is None or checkpoint.get("full_walk_requested") is not True
                or checkpoint.get("progress_current") != region_count
                or checkpoint.get("progress_total") != region_count
                or run.pages_scanned < region_count
                or checkpoint.get("connector_checkpoint") is not None):
            return None, False, manual_configured
    if (run is None or run.status != "success" or run.finished_at is None or run.pages_scanned < 1
            or run.items_failed or run.error_message
            or checkpoint.get("source_scope") != scope
            or checkpoint.get("catalogue_walk_complete") is not True
            or checkpoint.get("catalogue_end_reached") is not True
            or checkpoint.get("phase") != "complete"
            or checkpoint.get("quarantined_records") != 0
            or checkpoint.get("review_pending") != 0
            or checkpoint.get("resume_cursor") is not None
            or checkpoint.get("resumed_from_run_id")):
        return None, False, manual_configured
    age = source_age_seconds(now, run.finished_at)
    # Twice-daily catalogues have a 12-hour cadence; allow a 2-hour processing grace.
    valid = (age is not None and 0 <= age <= 14*3600 and source_age_seconds(run.finished_at, now) == 0 and latest is not None
             and latest.status == "success" and not latest.items_failed and not latest.error_message)
    return run.finished_at, valid, manual_configured
