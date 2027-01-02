from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import event, func, or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, load_only

from bankrotai.connectors.base import AuctionConnector, ConnectorCapabilityError
from bankrotai.connectors.registry import connector_registry
from bankrotai.db import LotSyncRun, LotSyncSourceRun, ProcessedLot, SourceLot, utc_now
from bankrotai.logic import (
    _promote_active_projection,
    _raw_value,
    _to_datetime,
    _to_decimal,
    normalize_region_code,
    normalize_status,
    persist_lot,
    reconcile_cross_source_duplicates,
)
from bankrotai.services.sale_evidence import Walk, record_page, candidate_for_detail
from bankrotai.services.regional_specs import regional_source_specs as regional_source_specs
from bankrotai.scrapers import is_sale_real_estate_lot
from bankrotai.services.trusted_time import trusted_utc_now
from bankrotai.services.ingestion_recovery import fail_expired_runs
from bankrotai.services.database_contention import is_database_lock_contention
from bankrotai.services.detail_freshness import needs_status_detail, cached_detail_expired, reuse_detail_evidence, refresh_detail_evidence, mutable_raw_evidence, without_failed_etp_details
from bankrotai.services.source_eligibility_evidence import persist_exclusions, clear_exclusion, observe_rejection, partition_sale_lots
from bankrotai.services.batch_persistence import persist_changed_lots_batch
from bankrotai.services.mets_identity_aliases import resolve_mets_alias_lots, source_presence_identities
from bankrotai.services.ingestion_models import SourceSyncResult, SourceSyncSpec
from bankrotai.services.fedresurs_access import prior_checkpoint, ensure_automatic_access
from bankrotai.services.ingestion_concurrency import run_bounded_sources, run_serialized_reconciliation
from bankrotai.services.ingestion_quarantine import (
    enforce_detail_page_limit, enforce_source_quarantine_limit,
    merge_page_quarantine, partition_normalized_lots, quarantine_detail_error,
)
from bankrotai.services.ingestion_incremental import (
    apply_page_metadata, checkpoint_payload, mark_reused_rows,
    performance_profile, prepare_source, update_eta,
)
from bankrotai.services.etp_nistp_schedule_guard import (
    catalogue_row_eligible_for_detail, independent_detail_proven,
)

logger = logging.getLogger(__name__)
ACTIVE_STATUSES = {"active", "published", "open", "scheduled", "applications_submission"}
MIN_COVERAGE_GUARD_BASELINE = 20
MIN_COMPLETE_RUN_COVERAGE_RATIO = 0.5
REPEATABLE_COVERAGE_COLLAPSE_SOURCES = frozenset({"torgi-russia.ru"})
COVERAGE_COLLAPSE_CONFIRMATION_RUNS = 1
COVERAGE_COLLAPSE_STABILITY_TOLERANCE = 0.05
EXPIRY_SCAN_BATCH_SIZE = 500
def default_source_specs() -> tuple[SourceSyncSpec, ...]:
    from bankrotai.services.ingestion_spec_builders import core_source_specs
    from bankrotai.services.etp_incremental_specs import scheduled_etp_source_specs
    return core_source_specs() + scheduled_etp_source_specs()


def fast_source_specs(*, gis_publish_date_from: str) -> tuple[SourceSyncSpec, ...]:
    """Bounded discovery for the UI; it never proves coverage or reconciles missing lots."""
    specs = []
    for spec in default_source_specs():
        filters = spec.filters
        if spec.source_id == "torgi.gov.ru":
            filters = replace(filters, publish_date_from=gis_publish_date_from)
        elif spec.source_id == "fedresurs.ru":
            filters = replace(filters, full_catalogue=False)
        specs.append(replace(spec, filters=filters, reconcile_missing=False, max_batches=1, require_source_end=False))
    return tuple(specs)

def source_full_specs(source_id: str) -> tuple[SourceSyncSpec, ...]:
    from bankrotai.services.operator_source_specs import operator_source_full_specs
    return operator_source_full_specs(source_id, default_source_specs())




class SyncAlreadyRunningError(RuntimeError):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"Nationwide synchronization is already running: {run_id}")
        self.run_id = run_id


class NationwideIngestionService:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        connector_factory: Callable[[str], AuctionConnector] = connector_registry.create,
        lease_minutes: int = 10,
        max_pages_per_source: int = 10_000,
        profile_timings: bool = False,
        use_gis_batch_persistence: bool = True,
        gis_batch_size: int = 500,
        max_concurrent_sources: int = 3,
    ) -> None:
        if not 1 <= max_concurrent_sources <= 7:
            raise ValueError("max_concurrent_sources must be between 1 and 7")
        self.max_concurrent_sources = max_concurrent_sources
        self.session_factory = session_factory
        self.connector_factory = connector_factory
        self.lease_minutes = lease_minutes
        self.max_pages_per_source = max_pages_per_source
        self.profile_timings = profile_timings
        self.use_gis_batch_persistence = use_gis_batch_persistence
        self.gis_batch_size = gis_batch_size
        # Renew at least three times before expiry. The lower bound avoids a
        # tight loop if a test or local caller uses a deliberately tiny lease.
        self._lease_heartbeat_interval_seconds = max(1.0, lease_minutes * 60 / 3)
        # Nationwide runs are not bounded by elapsed wall-clock time. A stalled
        # run is one whose heartbeat is alive but source progress has not moved
        # for two complete lease windows.
        self._progress_stall_seconds = max(2.0, lease_minutes * 60 * 2)
        self._stall_events: dict[str, threading.Event] = {}

    def create_run(self, *, triggered_by: str | None, trigger_type: str, total_sources: int) -> str:
        now = utc_now()
        with self.session_factory() as session:
            from bankrotai.services.map_page_write import require_map_write_admission

            require_map_write_admission(session)
            fail_expired_runs(session, now)
            active = session.scalar(
                select(LotSyncRun)
                .where(
                    LotSyncRun.status.in_(("queued", "running")),
                    LotSyncRun.lease_expires_at.isnot(None),
                    LotSyncRun.lease_expires_at > now,
                )
                .order_by(LotSyncRun.created_at.desc())
            )
            if active is not None:
                raise SyncAlreadyRunningError(active.id)
            run_id = str(uuid.uuid4())
            session.add(
                LotSyncRun(
                    id=run_id,
                    triggered_by=triggered_by,
                    trigger_type=trigger_type,
                    status="queued",
                    total_sources=total_sources,
                    heartbeat_at=now,
                    lease_owner=socket.gethostname(),
                    lease_expires_at=now + timedelta(minutes=self.lease_minutes),
                    created_at=now,
                )
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                active = session.scalar(
                    select(LotSyncRun)
                    .where(LotSyncRun.status.in_(("queued", "running")))
                    .order_by(LotSyncRun.created_at.desc())
                )
                if active is not None:
                    raise SyncAlreadyRunningError(active.id) from None
                raise
            return run_id

    async def run(self, run_id: str, specs: tuple[SourceSyncSpec, ...]) -> dict[str, Any]:
        self._mark_run_running(run_id)
        stop_heartbeat = threading.Event()
        stall_event = threading.Event()
        self._stall_events[run_id] = stall_event
        heartbeat_thread = threading.Thread(
            target=self._lease_watchdog,
            args=(run_id, stop_heartbeat, stall_event),
            daemon=True,
            name=f"nationwide-lease-{run_id[:8]}",
        )
        heartbeat_thread.start()
        try:
            try:
                if len(specs) > self.max_concurrent_sources:
                    from bankrotai.services.scheduled_ingestion_modes import order_catalogues
                    specs = order_catalogues(self.session_factory, run_id, specs)
                payload = await self._run_active(run_id, specs)
            except Exception as exc:
                logger.exception("Nationwide synchronization %s failed before finalization", run_id)
                payload = {"status": "failed", "sources": [], "expired_after_auction": 0, "profile": {}, "error": str(exc)}
            self._finalize_run(run_id, payload)
            return payload
        finally:
            stop_heartbeat.set()
            heartbeat_thread.join()
            self._stall_events.pop(run_id, None)

    async def _run_active(self, run_id: str, specs: tuple[SourceSyncSpec, ...]) -> dict[str, Any]:
        results = await run_bounded_sources(
            run_id,
            specs,
            max_concurrent_sources=self.max_concurrent_sources,
            sync_source=self._sync_source,
            checkpoint_writer=self._upsert_source_run,
        )
        dedupe_started = time.perf_counter()
        with self.session_factory() as session:
            merged = reconcile_cross_source_duplicates(session)
            detached = session.info.get("duplicate_links_detached", 0)
            session.commit()
        expired_after_auction = self._expire_elapsed_auctions()
        canonical_dedupe_ms = round((time.perf_counter() - dedupe_started) * 1000, 3)
        if results:
            results[-1].duplicates_merged += merged
        status = (
            "success"
            if all(item.status == "success" for item in results)
            else ("failed" if all(item.status == "failed" for item in results) else "partial")
        )
        payload = {
            "duplicate_links_detached": detached,
            "status": status,
            "sources": [self._result_payload(item) for item in results],
            "expired_after_auction": expired_after_auction,
            "profile": {"canonical_dedupe_ms": canonical_dedupe_ms} if self.profile_timings else {},
        }
        return payload

    def _finalize_run(self, run_id: str, payload: dict[str, Any]) -> None:
        # Only retry a known aborted PostgreSQL lock-timeout statement, in a
        # new transaction. Never retry a potentially ambiguous commit failure.
        status = payload.get("status")
        if status not in ("success", "partial", "failed"):
            raise ValueError("Synchronization finalizer requires a terminal status")
        deadline = time.monotonic() + 75
        for attempt in range(12):
            now = utc_now()
            updating = False
            try:
                with self.session_factory() as session:
                    clock = func.timezone("UTC", func.clock_timestamp()) if session.get_bind().dialect.name == "postgresql" else now
                    updating = True
                    result = session.execute(
                        update(LotSyncRun).where(
                            LotSyncRun.id == run_id,
                            LotSyncRun.status == "running",
                            LotSyncRun.lease_owner == socket.gethostname(),
                            LotSyncRun.lease_expires_at > clock,
                        ).values(
                            status=status, finished_at=now,
                            heartbeat_at=now, lease_expires_at=None, result_json=payload,
                        ).returning(LotSyncRun.id)
                    )
                    if result.scalar_one_or_none() != run_id:
                        raise RuntimeError("Synchronization terminal transition lost its active lease")
                    updating = False
                    session.commit()
                    return
            except OperationalError as exc:
                if not updating or not is_database_lock_contention(exc) or attempt == 11 or time.monotonic() >= deadline:
                    raise
                time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
                if time.monotonic() >= deadline:
                    raise

    def _lease_watchdog(
        self,
        run_id: str,
        stop_event: threading.Event,
        stall_event: threading.Event,
    ) -> None:
        """Renew the lease while work moves and flag live-but-stalled runs."""
        while not stop_event.wait(self._lease_heartbeat_interval_seconds):
            try:
                if self._source_progress_stalled(run_id):
                    stall_event.set()
                    logger.error(
                        "Nationwide synchronization %s stalled: no source progress for %.0fs",
                        run_id,
                        self._progress_stall_seconds,
                    )
                    return
                self._heartbeat(run_id)
            except Exception:
                logger.exception("Could not renew nationwide synchronization lease for %s", run_id)

    def _source_progress_stalled(self, run_id: str) -> bool:
        now = utc_now()
        with self.session_factory() as session:
            running = session.scalars(
                select(LotSyncSourceRun).where(
                    LotSyncSourceRun.sync_run_id == run_id,
                    LotSyncSourceRun.status == "running",
                )
            ).all()
            if not running:
                return False
            oldest_progress = min(
                (row.progress_at or row.started_at or now for row in running),
                default=now,
            )
        return (now - oldest_progress).total_seconds() > self._progress_stall_seconds

    def _raise_if_stalled(self, run_id: str) -> None:
        event = self._stall_events.get(run_id)
        if event is not None and event.is_set():
            raise RuntimeError(
                "nationwide synchronization stalled: worker heartbeat is alive but source progress stopped"
            )

    def _expire_elapsed_auctions(self, *, now: datetime | None = None) -> int:
        from bankrotai.services.auction_expiry import archive_elapsed
        observed_at = now or trusted_utc_now().replace(tzinfo=None)
        archived = archive_elapsed(self, observed_at)
        last_id = 0
        while True:
            # Bounded PK windows avoid a production statement_timeout on large JSON rows.
            with self.session_factory() as session:
                candidates = session.scalars(
                    select(SourceLot)
                    .options(load_only(SourceLot.id, SourceLot.source_status))
                    .where(
                        SourceLot.id > last_id,
                        SourceLot.is_active.is_(True),
                        SourceLot.is_archived.is_(False),
                        SourceLot.source_status.in_(
                            ("closed", "completed", "finished", "cancelled", "failed", "expired")
                        ),
                    )
                    .order_by(SourceLot.id)
                    .limit(EXPIRY_SCAN_BATCH_SIZE)
                ).all()
                if not candidates: break
                last_id = candidates[-1].id
                rows = [row for row in candidates if normalize_status(row.source_status or "") == "closed"]
                for row in rows:
                    row.is_active = False
                    row.is_archived = True
                    row.archived_at = observed_at
                    row.archive_reason = "explicit_source_status_closed"
                    row.source_status = "expired"
                session.flush()
                for row in rows:
                    self._reconcile_processed_after_source_archive(session, row, observed_at)
                session.commit()
                archived += len(rows)
        return archived

    async def _sync_source(self, run_id: str, spec: SourceSyncSpec) -> SourceSyncResult:
        result = SourceSyncResult(source_system=spec.source_id)
        result.full_walk_requested = bool(
            spec.require_source_end and not spec.archive_region_code
            and spec.max_detail_attempts_per_page is None
            and any(s.source_id == spec.source_id and s.filters == spec.filters for s in default_source_specs())
        )
        started = utc_now()
        wall_started = time.perf_counter()
        active_baseline = self._active_source_count(spec.source_id, region_code=spec.archive_region_code)
        committed: tuple[str | None, dict[str, Any] | None] = (None, None)
        connector = self.connector_factory(spec.source_id)
        from bankrotai.services.browser_reserve import attach
        attach(connector, spec.source_id)
        self._upsert_source_run(run_id, result, started_at=started)
        try:
            committed = prior_checkpoint(self.session_factory, run_id, spec, result)
            ensure_automatic_access(self.session_factory, run_id, spec.source_id)
            if spec.source_id == "torgi-russia.ru":
                from bankrotai.services.source_resilience import source_resilience_status
                from bankrotai.services.torgi_russia_access import HOLD
                with self.session_factory() as session:
                    if source_resilience_status(session, spec.source_id)["provider_access_hold"]:
                        raise RuntimeError(HOLD)
            discovery_started = time.perf_counter()
            prepared = await self._await_with_lease_heartbeat(
                run_id, connector.prepare_catalogue(spec.filters),
            )
            if isinstance(prepared, dict):
                result.phase = "catalogue_discovery_complete"
                result.total_pages = int(prepared.get("pages") or 0) or result.total_pages
                result.retry_count += int(prepared.get("retry_count") or 0)
                result.timing_ms["catalogue_discovery_ms"] = (
                    time.perf_counter() - discovery_started
                ) * 1000
                self._upsert_source_run(run_id, result, started_at=started)
            cursor = prepare_source(self.session_factory, connector, spec, run_id, result)
            committed = (result.resume_cursor, result.connector_checkpoint)
            if spec.reconcile_missing and not connector.safe_for_reconciliation:
                raise ConnectorCapabilityError(f"{spec.source_id}: missing-lot reconciliation is forbidden")
            page_limit = min(self.max_pages_per_source, spec.max_batches or self.max_pages_per_source)
            source_cycle_quarantined = 0
            catalogue_unproven = False
            walk = Walk(spec.source_id)
            for _page_number in range(1, page_limit + 1):
                page = await self._await_with_lease_heartbeat(
                    run_id,
                    connector.search(spec.filters, cursor),
                )
                result.page_evidence = walk.page(cursor, page)
                if spec.require_source_end and result.page_evidence["pagination"] == "unknown":
                    catalogue_unproven = True
                pages_fetched = max(1, int(page.metadata.get("pages_fetched") or 1))
                result.pages_scanned += pages_fetched
                result.current_category = page.metadata.get("current_category") or page.metadata.get(
                    "requested_category_group"
                )
                if page.metadata.get("total_pages") is not None:
                    result.total_pages = int(page.metadata["total_pages"])
                if page.metadata.get("progress_current") is not None:
                    result.progress_current = int(page.metadata["progress_current"])
                if page.metadata.get("progress_total") is not None:
                    result.progress_total = int(page.metadata["progress_total"])
                apply_page_metadata(result, page.metadata, page.next_cursor)
                catalogue_unproven = catalogue_unproven or page.metadata.get("catalogue_pagination") == "unknown"
                if self.profile_timings:
                    for key, value in page.metadata.get("timings", {}).items():
                        if isinstance(value, (int, float)):
                            if key.endswith("_ms"):
                                result.timing_ms[key] = result.timing_ms.get(key, 0.0) + float(value)
                            elif key == "http_requests":
                                result.http_requests += int(value)
                            elif key == "response_bytes":
                                result.response_bytes += int(value)
                category_page_counts = page.metadata.get("category_pages")
                if isinstance(category_page_counts, dict):
                    for group, count in category_page_counts.items():
                        result.category_pages[str(group)] = result.category_pages.get(str(group), 0) + int(count)
                category_group = page.metadata.get("requested_category_group")
                if category_group and not isinstance(category_page_counts, dict):
                    group = str(category_group)
                    result.category_pages[group] = result.category_pages.get(group, 0) + 1
                merge_page_quarantine(result, page.metadata)
                if spec.source_id == "fedresurs.ru":
                    source_cycle_quarantined = int(page.metadata.get("cycle_quarantined_lots") or 0)
                mark_reused_rows(self.session_factory, run_id, result, page.metadata)
                await self._persist_page(
                    run_id, result, page.items, connector=connector,
                    max_detail_attempts_per_page=spec.max_detail_attempts_per_page,
                )
                if result.items_failed:
                    raise RuntimeError("source detail enrichment failed: " + (result.error or "unverified records"))
                enforce_source_quarantine_limit(result)
                committed = (result.resume_cursor, result.connector_checkpoint)
                result.elapsed_seconds = time.perf_counter() - wall_started
                update_eta(result)
                self._heartbeat(run_id)
                self._upsert_source_run(run_id, result, started_at=started)
                if spec.source_id == "fedresurs.ru" and page.metadata.get("continuation_required") and page.next_cursor:
                    result.status = "partial"
                    result.phase = "continuation_required"
                    result.error = "fedresurs_cycle_continuation"
                    self._upsert_source_run(run_id, result, started_at=started, finished_at=utc_now())
                    return result
                if page.next_cursor is None:
                    result.catalogue_end_reached = not catalogue_unproven
                    result.resume_cursor = None
                    result.connector_checkpoint = None
                    break
                cursor = page.next_cursor
            if catalogue_unproven:
                result.complete_source_run = False
                result.status = "partial"
                result.phase = "catalogue_end_unproven"
                result.error = "catalogue terminal evidence missing; archival forbidden"
                result.elapsed_seconds = time.perf_counter() - wall_started
                self._upsert_source_run(run_id, result, started_at=started, finished_at=utc_now())
                self._record_source_resilience_outcome(result)
                return result
            if not spec.reconcile_missing:
                result.complete_source_run = False
                if spec.require_source_end and not result.catalogue_end_reached:
                    raise RuntimeError("operator source page limit exhausted before last page")
                quarantined = max(result.quarantined_records, source_cycle_quarantined)
                if quarantined:
                    result.status = "partial"
                    result.phase = "complete_with_quarantine"
                    result.error = (
                        f"source completed with {quarantined} "
                        "quarantined malformed record(s); archival forbidden"
                    )
                else:
                    result.status = "success"
                    result.phase = "complete"
                result.elapsed_seconds = time.perf_counter() - wall_started
                self._upsert_source_run(run_id, result, started_at=started, finished_at=utc_now())
                self._record_source_resilience_outcome(result)
                return result
            result.complete_source_run = result.catalogue_end_reached
            if not result.catalogue_end_reached:
                raise RuntimeError("source pagination exceeded the safety page limit")
            if result.quarantined_records:
                result.complete_source_run = False
                result.status = "partial"
                result.phase = "complete_with_quarantine"
                result.error = (
                    f"source completed with {result.quarantined_records} "
                    "quarantined malformed record(s); reconciliation skipped"
                )
                result.elapsed_seconds = time.perf_counter() - wall_started
                self._upsert_source_run(
                    run_id, result, started_at=started, finished_at=utc_now(),
                )
                self._record_source_resilience_outcome(result)
                return result
            if (
                active_baseline >= MIN_COVERAGE_GUARD_BASELINE
                and result.items_seen < active_baseline * MIN_COMPLETE_RUN_COVERAGE_RATIO
            ):
                collapse_confirmed = self._repeatable_coverage_collapse_confirmed(
                    run_id,
                    spec.source_id,
                    result.items_seen,
                )
                if not collapse_confirmed:
                    result.complete_source_run = False
                    raise RuntimeError(
                        "source coverage guard rejected reconciliation: "
                        f"seen={result.items_seen}, active_baseline={active_baseline}"
                    )
                logger.warning(
                    "Accepting repeatable coverage collapse for %s after independent stable full-run evidence: "
                    "seen=%s active_baseline=%s",
                    spec.source_id,
                    result.items_seen,
                    active_baseline,
                )
            result.phase = "reconcile_missing"
            result.progress_current = 0
            result.progress_total = None
            result.elapsed_seconds = time.perf_counter() - wall_started
            self._upsert_source_run(run_id, result, started_at=started)

            def reconciliation_progress(processed: int, total: int) -> None:
                result.progress_current = processed
                result.progress_total = total
                result.elapsed_seconds = time.perf_counter() - wall_started
                self._heartbeat(run_id)
                self._upsert_source_run(run_id, result, started_at=started)

            result.items_archived = await run_serialized_reconciliation(
                lambda: self._archive_missing_after_complete_run(
                    run_id, spec.source_id,
                    region_code=spec.archive_region_code,
                    progress_callback=reconciliation_progress,
                )
            )
            result.status = "success"
            result.phase = "complete"
            result.progress_current = result.progress_total
        except Exception as exc:
            if spec.source_id == "fedresurs.ru":
                result.resume_cursor, result.connector_checkpoint = committed
            # Never present failed reconciliation as complete coverage.
            result.complete_source_run = False
            result.status = "failed"
            result.phase = "failed"
            result.error = str(exc)
        result.elapsed_seconds = time.perf_counter() - wall_started
        self._upsert_source_run(run_id, result, started_at=started, finished_at=utc_now())
        self._record_source_resilience_outcome(result)
        return result

    def _record_source_resilience_outcome(self, result: SourceSyncResult) -> None:
        """Persist operational resilience state without making ingestion depend on telemetry."""
        try:
            from bankrotai.services.source_resilience import record_source_outcome

            with self.session_factory() as session:
                record_source_outcome(
                    session,
                    result.source_system,
                    success=result.status == "success",
                    error=result.error,
                    items_seen=result.items_seen,
                )
                session.commit()
        except Exception:
            logger.exception(
                "Could not persist source resilience state for %s",
                result.source_system,
            )

    def _active_source_count(self, source_id: str, *, region_code: str | None) -> int:
        with self.session_factory() as session:
            query = select(SourceLot.id).where(
                SourceLot.source_system == source_id,
                SourceLot.is_archived.is_(False),
            )
            if region_code is not None:
                query = query.where(SourceLot.region_code == region_code)
            return len(session.scalars(query).all())

    def _repeatable_coverage_collapse_confirmed(
        self,
        run_id: str,
        source_id: str,
        items_seen: int,
    ) -> bool:
        """Allow a source-specific cardinality collapse only after repeatable full-run evidence.

        The generic 50% coverage guard remains fail-closed. Torgi Russia is allowed
        to move past an inflated historical baseline only after the current full run
        and at least one prior independent coverage-guard run reached source end with
        a stable low cardinality, or the immediately preceding accepted complete run
        observed the same stable cardinality. Missing rows still require two accepted
        complete runs before archival, so this override never turns one anomalous
        response into deletion.
        """
        if (
            source_id not in REPEATABLE_COVERAGE_COLLAPSE_SOURCES
            or items_seen < MIN_COVERAGE_GUARD_BASELINE
        ):
            return False

        coverage_error_prefix = "source coverage guard rejected reconciliation:"
        with self.session_factory() as session:
            evidence = session.scalars(
                select(LotSyncSourceRun)
                .where(
                    LotSyncSourceRun.source_system == source_id,
                    LotSyncSourceRun.sync_run_id != run_id,
                    or_(
                        LotSyncSourceRun.complete_source_run.is_(True),
                        LotSyncSourceRun.error_message.startswith(coverage_error_prefix),
                    ),
                )
                .order_by(
                    LotSyncSourceRun.finished_at.desc(),
                    LotSyncSourceRun.id.desc(),
                )
                .limit(COVERAGE_COLLAPSE_CONFIRMATION_RUNS)
            ).all()

        def stable(row: LotSyncSourceRun) -> bool:
            previous_seen = int(row.items_seen or 0)
            if previous_seen < MIN_COVERAGE_GUARD_BASELINE:
                return False
            denominator = max(previous_seen, items_seen)
            return abs(previous_seen - items_seen) / denominator <= COVERAGE_COLLAPSE_STABILITY_TOLERANCE

        if evidence:
            previous = evidence[0]
            if previous.status == "success" and previous.complete_source_run and stable(previous):
                return True

        if len(evidence) < COVERAGE_COLLAPSE_CONFIRMATION_RUNS:
            return False
        return all(
            row.status == "failed"
            and not row.complete_source_run
            and str(row.error_message or "").startswith(coverage_error_prefix)
            and stable(row)
            for row in evidence
        )

    async def _persist_page(
        self,
        run_id: str,
        result: SourceSyncResult,
        lots: list[Any],
        *,
        connector: AuctionConnector | None = None,
        max_detail_attempts_per_page: int | None = None,
    ) -> None:
        batch_started = time.perf_counter()
        previous_ids = {getattr(item, "external_id", None) for item in lots if getattr(item, "external_id", None) in result.seen_external_ids}
        if max_detail_attempts_per_page is not None and not (
            type(max_detail_attempts_per_page) is int
            and 1 <= max_detail_attempts_per_page <= 5
        ):
            raise ValueError("Scheduled ETP per-page detail cap must be 1..5")
        accepted = []
        page_ids: set[str] = set()
        quarantine_before = result.quarantined_records
        prior_reasons = result.quarantine_reasons.copy()
        normalized_lots = list(partition_normalized_lots(result, lots))
        from bankrotai.services.source_lot_exclusions import excluded_ids
        with self.session_factory() as lookup_session:
            excluded = excluded_ids(lookup_session, result.source_system, [lot.external_id for lot in normalized_lots])
            # Resolve before negative evidence too, so a rejected fresh primary
            # publication cannot leave its legacy spelling on the map.
            normalized_lots = ([lot for lot in normalized_lots if lot.external_id in excluded]
                + resolve_mets_alias_lots(lookup_session, [lot for lot in normalized_lots if lot.external_id not in excluded]))
        evidence_lots = [lot for lot in normalized_lots if lot.external_id not in excluded]
        if result.source_system != "torgi-russia.ru":
            persist_exclusions(self.session_factory, result.source_system, evidence_lots, run_id)
        for lot in normalized_lots:
            if lot.external_id in excluded:
                if lot.external_id not in result.seen_external_ids:
                    result.items_user_excluded += 1
                    result.items_seen += 1
                    result.seen_external_ids.add(lot.external_id)
                continue
            if not is_sale_real_estate_lot(lot) and not (connector and "detail_enrichment" in connector.capabilities and candidate_for_detail(lot)):
                observe_rejection(result, lot.external_id)
                continue
            if result.source_system == "nistp.ru" and not catalogue_row_eligible_for_detail(lot):
                continue
            if lot.external_id in result.seen_external_ids or lot.external_id in page_ids:
                result.items_duplicates += 1
                continue
            page_ids.add(lot.external_id)
            accepted.append(lot)
        if max_detail_attempts_per_page is not None:
            accepted = accepted[:max_detail_attempts_per_page]
        if accepted and connector is not None and "detail_enrichment" in connector.capabilities:
            with self.session_factory() as lookup_session:
                existing_lot_online = {
                    row.external_id: row
                    for row in lookup_session.scalars(
                        select(SourceLot).where(
                            SourceLot.source_system == result.source_system,
                            SourceLot.external_id.in_([lot.external_id for lot in accepted]),
                        )
                    ).all()
                }
            enrichment_limit = asyncio.Semaphore(4)
            provider_refused = asyncio.Event()
            torgi_russia_refusal: Exception | None = None
            from bankrotai.services.torgi_russia_access import TorgiRussiaAccessRefused
            from bankrotai.connectors.etp_sources.roseltorg import RoseltorgUnpricedGoods

            async def enrich_if_needed(lot: Any) -> None:
                nonlocal torgi_russia_refusal
                existing = existing_lot_online.get(lot.external_id)
                previous_raw = existing.raw_data if existing and isinstance(existing.raw_data, dict) else {}
                current_raw = lot.raw_data if isinstance(lot.raw_data, dict) else {}
                compatible_versions = (
                    connector.compatible_detail_enrichment_versions
                    or frozenset({connector.detail_enrichment_version})
                )
                listing_changed = (
                    previous_raw.get("listing_fingerprint")
                    != current_raw.get("listing_fingerprint")
                )
                detail_expired = cached_detail_expired(previous_raw, connector.detail_max_age_hours)
                needs_detail = (
                    existing is None
                    or detail_expired or needs_status_detail(lot, existing, previous_raw)
                    or (
                        connector.detail_enrichment_on_listing_change
                        and listing_changed
                    )
                    or previous_raw.get("detail_enrichment_status") != "success"
                    or previous_raw.get("detail_enrichment_version") not in compatible_versions
                )
                if needs_detail:
                    try:
                        await refresh_detail_evidence(lot, connector, enrichment_limit, provider_refused)
                    except RoseltorgUnpricedGoods:
                        observe_rejection(result, lot.external_id)
                        current_raw["detail_enrichment_status"] = "failed"
                        lot.raw_data = current_raw
                        return
                    except Exception as exc:
                        if isinstance(exc, TorgiRussiaAccessRefused):
                            provider_refused.set()
                            torgi_russia_refusal = torgi_russia_refusal or exc
                        logger.warning(
                            "%s detail enrichment failed for %s: %s", result.source_system, lot.external_id, exc
                        )
                        current_raw["detail_enrichment_status"] = "failed"
                        if getattr(getattr(exc, "response", None), "status_code", None) in {401, 403, 429}:
                            provider_refused.set()
                        if quarantine_detail_error(result, lot, exc):
                            current_raw["detail_enrichment_quarantined"] = True
                            lot.raw_data = current_raw
                            return
                        if result.source_system != "nistp.ru" or not isinstance(exc, ValueError):
                            result.items_failed += 1
                            result.error = result.error or f"{type(exc).__name__}: {str(exc)[:300]}"
                        lot.raw_data = current_raw
                        if existing is not None:
                            reuse_detail_evidence(lot, existing, previous_raw, current_raw)
                    return
                assert existing is not None
                reuse_detail_evidence(lot, existing, previous_raw, current_raw)

            await self._await_with_lease_heartbeat(
                run_id,
                asyncio.gather(*(enrich_if_needed(lot) for lot in accepted)),
            )
            if torgi_russia_refusal is not None:
                # The current page has only tentative facts once exact detail
                # is forbidden; leave its prior status and facts untouched.
                raise torgi_russia_refusal
            if result.source_system == "torgi-russia.ru":
                from bankrotai.torgi_russia_status import keep_verified_closure

                for lot in accepted:
                    previous = existing_lot_online.get(lot.external_id)
                    previous_raw = previous.raw_data if previous and isinstance(previous.raw_data, dict) else {}
                    keep_verified_closure(lot, previous, previous_raw)
            enforce_detail_page_limit(result, quarantine_before, prior_reasons)
            enforce_source_quarantine_limit(result)
        # Detail enrichment can reveal that a catalogue's generic "real_estate"
        # label was wrong. Apply the same contract again before either writer.
        accepted = partition_sale_lots(result, without_failed_etp_details(accepted, result.source_system))
        persist_exclusions(self.session_factory, result.source_system, evidence_lots, run_id)
        for lot in accepted:
            clear_exclusion(lot)
        if result.source_system == "nistp.ru":
            proven = [lot for lot in accepted if independent_detail_proven(lot)]
            # A catalogue row that cannot be independently proven by its
            # per-lot detail section is a conservative rejection, not an
            # ingestion/transport failure. Keep the two signals separate.
            result.items_rejected += len(accepted) - len(proven)
            accepted = proven
        with self.session_factory() as session:
            from bankrotai.services.map_page_write import wait_for_map_promotion
            await wait_for_map_promotion(session)
            bind = session.get_bind()
            def count_statement(*_args: Any, **_kwargs: Any) -> None:
                result.sql_statements += 1

            if self.profile_timings:
                event.listen(bind, "before_cursor_execute", count_statement)
            accepted = resolve_mets_alias_lots(session, accepted)
            record_page(session, run_id, result, accepted, excluded, normalized_lots, previous_ids)
            if not self.use_gis_batch_persistence:
                self._persist_page_legacy(session, run_id, result, accepted)
                commit_started = time.perf_counter()
                session.commit()
                self._add_timing(result, "commit_ms", commit_started)
                if self.profile_timings:
                    event.remove(bind, "before_cursor_execute", count_statement)
                self._add_timing(result, "total_batch_ms", batch_started)
                return
            external_ids = [lot.external_id for lot in accepted]
            lookup_started = time.perf_counter()
            existing_rows = (
                {
                    row.external_id: row
                    for row in session.scalars(
                        select(SourceLot).where(
                            SourceLot.source_system == result.source_system,
                            SourceLot.external_id.in_(external_ids),
                        )
                    ).all()
                }
                if external_ids
                else {}
            )
            self._add_timing(result, "db_lookup_ms", lookup_started)
            changed_or_new: list[Any] = []
            for normalized in accepted:
                result.items_seen += 1
                result.seen_external_ids.update(source_presence_identities(normalized))
                source_row = existing_rows.get(normalized.external_id)
                existed = source_row is not None
                # Source equality alone cannot prove its ProcessedLot projection
                # is current. The batch layer compares both persisted projections
                # before a semantic skip, and repairs legacy drift on a normal run.
                changed_or_new.append(normalized)
                result.items_updated += int(existed)
                result.items_inserted += int(not existed)
            persist_started = time.perf_counter()
            persist_stats = persist_changed_lots_batch(
                session,
                changed_or_new,
                run_id,
                batch_size=self.gis_batch_size,
                existing_sources=existing_rows,
            )
            result.items_updated -= persist_stats.semantic_skipped
            result.items_unchanged += persist_stats.semantic_skipped
            self._add_timing(result, "persist_ms", persist_started)
            commit_started = time.perf_counter()
            session.commit()
            self._add_timing(result, "commit_ms", commit_started)
            if self.profile_timings:
                event.remove(bind, "before_cursor_execute", count_statement)
        self._add_timing(result, "total_batch_ms", batch_started)

    def _persist_page_legacy(
        self,
        session: Session,
        run_id: str,
        result: SourceSyncResult,
        lots: list[Any],
    ) -> None:
        for normalized in lots:
            result.items_seen += 1
            result.seen_external_ids.update(source_presence_identities(normalized))
            source_row = session.scalar(
                select(SourceLot).where(
                    SourceLot.source_system == normalized.source_system,
                    SourceLot.external_id == normalized.external_id,
                )
            )
            existed = source_row is not None
            before = self._source_fingerprint(source_row) if source_row is not None else None
            persist_lot(session, normalized)
            source_row = session.scalar(
                select(SourceLot).where(
                    SourceLot.source_system == normalized.source_system,
                    SourceLot.external_id == normalized.external_id,
                )
            )
            if source_row is None:
                result.items_failed += 1
                continue
            source_row.last_sync_run_id = run_id
            source_row.missing_successful_runs = 0
            if existed:
                changed = self._source_fingerprint(source_row) != before
                result.items_updated += int(changed)
                result.items_unchanged += int(not changed)
            else:
                result.items_inserted += 1

    def _add_timing(self, result: SourceSyncResult, key: str, started: float) -> None:
        if not self.profile_timings:
            return
        result.timing_ms[key] = result.timing_ms.get(key, 0.0) + (time.perf_counter() - started) * 1000

    def _archive_missing_after_complete_run(
        self,
        run_id: str,
        source_id: str,
        *,
        region_code: str | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> int:
        archived = 0
        batch_size = 250
        with self.session_factory() as session:
            query = select(SourceLot).where(
                SourceLot.source_system == source_id,
                SourceLot.is_archived.is_(False),
                or_(SourceLot.last_sync_run_id.is_(None), SourceLot.last_sync_run_id != run_id),
            )
            if region_code is not None:
                query = query.where(SourceLot.region_code == region_code)
            rows = session.scalars(query).all()
            total = len(rows)
            if progress_callback is not None:
                progress_callback(0, total)
            for index, row in enumerate(rows, start=1):
                row.missing_successful_runs += 1
                if row.missing_successful_runs >= 2:
                    row.is_active = False
                    row.is_archived = True
                    row.archived_at = utc_now()
                    row.archive_reason = "missing_after_two_complete_syncs"
                    self._reconcile_processed_after_source_archive(session, row, row.archived_at)
                    archived += 1
                if index % batch_size == 0 and progress_callback is not None:
                    progress_callback(index, total)
            # One commit keeps missing-lot reconciliation fail-closed.
            session.commit()
            if progress_callback is not None:
                progress_callback(total, total)
        return archived

    @staticmethod
    def _reconcile_processed_after_source_archive(
        session: Session,
        archived_source: SourceLot,
        observed_at: datetime,
    ) -> None:
        """Archive one source projection without hiding an active canonical sibling.

        ``SourceLot.processed_lot_id`` is unique, so looking for another active
        row with the same processed id cannot protect a cross-source duplicate.
        CanonicalLot is the identity boundary: when the old primary closes,
        promote one active sibling and repoint other active projections to it.
        """
        archived_processed = (
            session.get(ProcessedLot, archived_source.processed_lot_id)
            if archived_source.processed_lot_id is not None
            else None
        )
        if archived_processed is not None:
            archived_processed.auction_status = "expired"
            archived_processed.is_archived = True
            archived_processed.archived_at = archived_processed.archived_at or observed_at

        active_source_rows = session.scalars(
            select(SourceLot)
            .where(
                SourceLot.canonical_lot_id == archived_source.canonical_lot_id,
                SourceLot.is_active.is_(True),
                SourceLot.is_archived.is_(False),
                SourceLot.processed_lot_id.isnot(None),
            )
            .order_by(SourceLot.id)
        ).all()
        active_processed = [
            processed
            for source in active_source_rows
            for processed in [session.get(ProcessedLot, source.processed_lot_id)]
            if processed is not None
        ]
        if not active_processed:
            return

        replacement = next(
            (lot for lot in active_processed if lot.duplicate_of_id is None and not lot.is_archived),
            active_processed[0],
        )
        if archived_processed is not None and archived_processed.id != replacement.id:
            _promote_active_projection(
                session,
                archived_primary=archived_processed,
                active_projection=replacement,
            )
        else:
            replacement.duplicate_of_id = None
            replacement.is_archived = False
            replacement.archived_at = None
        for lot in active_processed:
            if lot.id != replacement.id:
                lot.duplicate_of_id = replacement.id
        if archived_processed is not None and archived_processed.id != replacement.id:
            archived_processed.duplicate_of_id = replacement.id

    def _mark_run_running(self, run_id: str) -> None:
        now = utc_now()
        with self.session_factory() as session:
            result = session.execute(
                update(LotSyncRun).where(
                    LotSyncRun.id == run_id,
                    LotSyncRun.status == "queued",
                ).values(
                    status="running", started_at=func.coalesce(LotSyncRun.started_at, now), heartbeat_at=now,
                    lease_owner=socket.gethostname(),
                    lease_expires_at=now + timedelta(minutes=self.lease_minutes),
                ).returning(LotSyncRun.id)
            )
            if result.scalar_one_or_none() != run_id:
                raise RuntimeError("Synchronization start lost its queued lease")
            session.commit()

    def _heartbeat(self, run_id: str) -> None:
        self._raise_if_stalled(run_id)
        now = utc_now()
        with self.session_factory() as session:
            clock = func.timezone("UTC", func.clock_timestamp()) if session.get_bind().dialect.name == "postgresql" else now
            result = session.execute(
                update(LotSyncRun).where(
                    LotSyncRun.id == run_id,
                    LotSyncRun.status.in_(("queued", "running")),
                    LotSyncRun.lease_owner == socket.gethostname(),
                    LotSyncRun.lease_expires_at > clock,
                ).values(heartbeat_at=now, lease_expires_at=now + timedelta(minutes=self.lease_minutes)).returning(LotSyncRun.id)
            )
            if result.scalar_one_or_none() != run_id:
                run = session.get(LotSyncRun, run_id)
                if run is not None and run.status not in {"queued", "running"} and run.lease_expires_at is None:
                    return
                raise RuntimeError("Synchronization heartbeat lost its active lease")
            session.commit()

    async def _await_with_lease_heartbeat(self, run_id: str, awaitable: Any) -> Any:
        """Renew the durable lease while an upstream request or enrichment is slow."""
        task = asyncio.ensure_future(awaitable)
        try:
            self._heartbeat(run_id)
            while not task.done():
                done, _pending = await asyncio.wait(
                    {task}, timeout=self._lease_heartbeat_interval_seconds,
                )
                if task in done:
                    break
                self._heartbeat(run_id)
            return task.result()
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise

    def _upsert_source_run(
        self,
        run_id: str,
        result: SourceSyncResult,
        *,
        started_at: Any = None,
        finished_at: Any = None,
    ) -> None:
        with self.session_factory() as session:
            row = session.scalar(
                select(LotSyncSourceRun).where(
                    LotSyncSourceRun.sync_run_id == run_id,
                    LotSyncSourceRun.source_system == result.source_system,
                )
            )
            now = utc_now()
            checkpoint = checkpoint_payload(result)
            is_new = row is None
            previous_checkpoint = {} if row is None else (row.checkpoint_json or {})
            progress_changed = bool(
                is_new
                or row.status != result.status
                or row.pages_scanned != result.pages_scanned
                or row.items_seen != result.items_seen
                or previous_checkpoint.get("current_category") != result.current_category
                or previous_checkpoint.get("progress_current") != result.progress_current
                or previous_checkpoint.get("progress_total") != result.progress_total
                or previous_checkpoint.get("phase") != result.phase
                or previous_checkpoint.get("resume_cursor") != result.resume_cursor
            )
            if row is None:
                row = LotSyncSourceRun(sync_run_id=run_id, source_system=result.source_system)
                session.add(row)
            row.status = result.status
            row.complete_source_run = result.complete_source_run
            row.pages_scanned = result.pages_scanned
            row.items_seen = result.items_seen
            row.items_inserted = result.items_inserted
            row.items_updated = result.items_updated
            row.items_unchanged = result.items_unchanged
            row.items_archived = result.items_archived
            row.items_failed = result.items_failed
            row.duplicates_merged = result.duplicates_merged
            row.error_message = result.error
            row.duration_ms = (
                int(max(0.0, result.elapsed_seconds) * 1000)
                if finished_at is not None
                else None
            )
            row.checkpoint_json = checkpoint
            row.started_at = row.started_at or started_at
            row.finished_at = finished_at
            if progress_changed or row.progress_at is None:
                row.progress_at = now
            session.commit()

    @staticmethod
    def _source_fingerprint(row: SourceLot) -> tuple[Any, ...]:
        raw = row.raw_data if isinstance(row.raw_data, dict) else {}
        return (
            row.title,
            row.description,
            row.category,
            row.region_code,
            row.address,
            row.cadastral_number,
            row.start_price,
            row.current_price,
            row.source_status,
            row.application_deadline,
            row.auction_at,
            row.public_offer_schedule,
            row.next_interval_price,
            row.next_price_reduction_at,
            NationwideIngestionService._mutable_raw_evidence(raw),
            row.source_updated_at,
            row.is_active,
            row.is_archived,
        )

    @staticmethod
    def _normalized_source_fingerprint(normalized: Any, existing: SourceLot) -> tuple[Any, ...]:
        raw = normalized.raw_data or {}
        normalized_status = normalize_status(normalized.auction_status)
        is_active = existing.is_active
        is_archived = existing.is_archived
        if normalized_status == "closed":
            is_active, is_archived = False, True
        elif normalized_status in {"active", "scheduled"}:
            is_active, is_archived = True, False
        return (
            normalized.title,
            normalized.description,
            normalized.category,
            normalize_region_code(
                str(raw.get("region_code") or normalized.region_name or normalized.region_slug or "")
            ),
            normalized.address,
            normalized.cadastral_number,
            _to_decimal(normalized.start_price),
            _to_decimal(normalized.current_price),
            normalized.auction_status,
            normalized.application_deadline or _to_datetime(_raw_value(raw, "bidd_end_time", "application_deadline")),
            normalized.auction_at or _to_datetime(_raw_value(raw, "auction_start_date", "auction_at")),
            normalized.public_offer_schedule or _raw_value(raw, "public_offer_schedule"),
            _to_decimal(
                normalized.next_interval_price
                if normalized.next_interval_price is not None
                else _raw_value(raw, "next_interval_price")
            ),
            normalized.next_price_reduction_at or _to_datetime(_raw_value(raw, "next_price_reduction_at")),
            NationwideIngestionService._mutable_raw_evidence(raw),
            _to_datetime(_raw_value(raw, "updated_at", "source_updated_at", "last_update")),
            is_active and normalized_status != "unknown",
            is_archived,
        )

    @staticmethod
    def _mutable_raw_evidence(raw: dict[str, Any]) -> tuple[Any, ...]:
        return mutable_raw_evidence(raw)

    def _result_payload(self, result: SourceSyncResult) -> dict[str, Any]:
        return {
            "source_system": result.source_system,
            "status": result.status,
            "complete_source_run": result.complete_source_run,
            "pages_scanned": result.pages_scanned,
            "items_seen": result.items_seen,
            "items_inserted": result.items_inserted,
            "items_updated": result.items_updated,
            "items_unchanged": result.items_unchanged,
            "items_archived": result.items_archived,
            "items_failed": result.items_failed,
            "items_rejected": result.items_rejected,
            "items_user_excluded": result.items_user_excluded,
            "quarantined_records": result.quarantined_records,
            "quarantine_reasons": result.quarantine_reasons,
            "quarantine_samples": result.quarantine_samples,
            "items_duplicates": result.items_duplicates,
            "duplicates_merged": result.duplicates_merged,
            "category_pages": result.category_pages,
            "current_category": result.current_category,
            "total_pages": result.total_pages,
            "profile": performance_profile(result, self.profile_timings),
            "error": result.error,
        }


def run_nationwide_sync(
    session_factory: Callable[[], Session],
    run_id: str,
    specs: tuple[SourceSyncSpec, ...] | None = None,
) -> dict[str, Any]:
    return asyncio.run(NationwideIngestionService(session_factory).run(run_id, specs or default_source_specs()))
