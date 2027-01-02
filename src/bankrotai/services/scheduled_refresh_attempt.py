from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from bankrotai.core import utc_now
from bankrotai.db import LotSyncRun
from bankrotai.services.ingestion import NationwideIngestionService


SCHEDULED_PAUSE_TRIGGER = "scheduled_pause"
SCHEDULED_PAUSE_REASONS = frozenset({"catalogue_paused", "catalogue_discovery_paused"})


def _pause_id(task_id: str | None) -> str:
    return "pause-" + str(uuid5(NAMESPACE_URL, f"bankrotai:scheduled-pause:{task_id}") if task_id else uuid4())


def recorded_scheduled_pause(*, task_id: str | None, session_factory: Callable[[], Session]) -> dict[str, Any] | None:
    """A redelivered task that already skipped does not start after unpausing."""
    if not task_id:
        return None
    with session_factory() as session:
        marker = session.get(LotSyncRun, _pause_id(task_id))
        if (marker is not None and marker.trigger_type == SCHEDULED_PAUSE_TRIGGER
                and marker.status == "skipped" and isinstance(marker.result_json, dict)):
            return {"run_id": marker.id, **marker.result_json}
    return None


def record_scheduled_pause(
    *,
    mode: str,
    reason: str,
    task_id: str | None,
    session_factory: Callable[[], Session],
) -> dict[str, Any]:
    """Record the skipped schedule only; never claim, inspect or clear a sync lease."""
    if reason not in SCHEDULED_PAUSE_REASONS or mode not in {"fast", "full", "incremental"}:
        raise ValueError("Invalid scheduled pause marker")
    run_id = _pause_id(task_id)
    now = utc_now()
    payload: dict[str, Any] = {"status": "skipped", "reason": reason, "mode": mode}
    with session_factory() as session:
        from bankrotai.services.map_page_write import require_map_write_admission

        require_map_write_admission(session)
        try:
            session.add(LotSyncRun(
                id=run_id, triggered_by="celery-beat", trigger_type=SCHEDULED_PAUSE_TRIGGER,
                status="skipped", total_sources=0, created_at=now, finished_at=now,
                result_json=payload, checkpoint_json={"phase": "skipped_before_ingestion",
                    "skip_reason": reason, "finished_at": now.isoformat()},
            ))
            session.commit()
        except IntegrityError:
            session.rollback()
            # Duplicate delivery of the same Celery task is idempotent.
            existing = session.get(LotSyncRun, run_id)
            if (existing is None or existing.trigger_type != SCHEDULED_PAUSE_TRIGGER
                    or existing.status != "skipped" or not isinstance(existing.result_json, dict)):
                raise
            payload = dict(existing.result_json)
    return {"run_id": run_id, **payload}


def scheduled_trigger_type(mode: str) -> str:
    return "scheduled_incr" if mode == "incremental" else f"scheduled_{mode}"


class ScheduledRefreshAttempt:
    """Durable wrapper around a 09:00/21:00 scheduled source attempt."""

    def __init__(
        self,
        *,
        run_id: str,
        mode: str,
        session_factory: Callable[[], Session],
    ) -> None:
        self.run_id = run_id
        self.mode = mode
        self.session_factory = session_factory
        self.trigger_type = scheduled_trigger_type(mode)

    @classmethod
    def create(
        cls,
        *,
        mode: str,
        total_sources: int,
        session_factory: Callable[[], Session],
    ) -> "ScheduledRefreshAttempt":
        service = NationwideIngestionService(session_factory)
        run_id = service.create_run(
            triggered_by="celery-beat",
            trigger_type=scheduled_trigger_type(mode),
            total_sources=total_sources,
        )
        return cls(run_id=run_id, mode=mode, session_factory=session_factory)

    def prepare(
        self,
        *,
        global_network_blocked: Callable[[], bool],
        resolve_specs: Callable[[], tuple[Any, ...]],
        required_sources: set[str] | frozenset[str],
        preflight_runner: Callable[[tuple[Any, ...]], dict[str, Any]],
        allow_partial_cohort: bool = False,
    ) -> tuple[dict[str, Any] | None, tuple[Any, ...] | None, dict[str, Any] | None]:
        if global_network_blocked():
            return self.finalize_skip(reason="global_source_network_circuit"), None, None
        try:
            specs = resolve_specs()
        except Exception as exc:
            return (
                self.finalize_skip(
                    reason="scheduled_spec_resolution_failed",
                    details={"error": str(exc)[:1000]},
                ),
                None,
                None,
            )
        missing = sorted(set(required_sources) - {str(spec.source_id) for spec in specs})
        if missing and (not allow_partial_cohort or not specs):
            return (
                self.finalize_skip(
                    reason="required_source_not_runnable",
                    details={"missing_sources": missing},
                ),
                None,
                None,
            )
        if allow_partial_cohort and not specs:
            return self.finalize_skip(reason="no_runnable_sources"), None, None
        preflight = preflight_runner(specs)
        if allow_partial_cohort:
            preflight = {**preflight, "required_sources": sorted(required_sources),
                         "probe_success": bool(preflight.get("success")), "deferred_sources": missing}
            preflight["success"] = preflight["probe_success"] and not missing
        self.persist_preflight(preflight)
        return None, specs, preflight

    def annotate_result(
        self,
        result: dict[str, Any],
        preflight: dict[str, Any],
    ) -> dict[str, Any]:
        if "required_sources" in preflight:
            observed = {str(row.get("source_system")) for row in result.get("sources", [])
                        if isinstance(row, dict)}
            deferred = sorted(set(preflight["required_sources"]) - observed)
            preflight = {**preflight, "deferred_sources": deferred,
                         "success": bool(preflight.get("probe_success")) and not deferred}
            result["deferred_sources"] = deferred
            if deferred and result.get("status") == "success":
                result["status"] = "partial"
        warning = not bool(preflight.get("success"))
        self.attach_preflight(preflight, warning=warning)
        result["preflight"] = preflight
        if warning:
            result["preflight_warning"] = "source_preflight_failed"
        return result

    def persist_preflight(self, preflight: dict[str, Any]) -> None:
        now = utc_now()
        with self.session_factory() as session:
            run = session.get(LotSyncRun, self.run_id)
            if run is None:
                return
            checkpoint = dict(run.checkpoint_json or {})
            checkpoint.update(
                {
                    "phase": "preflight_complete",
                    "preflight_completed_at": now.isoformat(),
                    "preflight": preflight,
                }
            )
            run.checkpoint_json = checkpoint
            if "required_sources" in preflight:
                run.total_sources = len(preflight["required_sources"])
            run.heartbeat_at = now
            from bankrotai.services.torgi_russia_access import SOURCE, refusal_status
            observed = (preflight.get("results") or {}).get(SOURCE)
            if isinstance(observed, dict) and not observed.get("success") and refusal_status(observed.get("error")):
                from bankrotai.services.source_resilience import record_source_probe
                record_source_probe(session, SOURCE, success=False, error=observed["error"])
            session.commit()

    def finalize_skip(
        self,
        *,
        reason: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        payload: dict[str, Any] = {
            "status": "skipped",
            "reason": reason,
            "mode": self.mode,
        }
        if details:
            payload.update(details)
        with self.session_factory() as session:
            run = session.get(LotSyncRun, self.run_id)
            if run is not None:
                run.status = "skipped"
                run.finished_at = now
                run.heartbeat_at = now
                run.lease_expires_at = None
                run.result_json = payload
                run.error_message = f"Scheduled run skipped: {reason}"[:2000]
                checkpoint = dict(run.checkpoint_json or {})
                checkpoint.update(
                    {
                        "phase": "skipped_before_ingestion",
                        "skip_reason": reason,
                        "finished_at": now.isoformat(),
                    }
                )
                run.checkpoint_json = checkpoint
                session.commit()
        return {"run_id": self.run_id, **payload}

    def attach_preflight(
        self,
        preflight: dict[str, Any],
        *,
        warning: bool,
    ) -> None:
        """Restore preflight evidence after ingestion finalizes result_json."""
        with self.session_factory() as session:
            run = session.get(LotSyncRun, self.run_id)
            if run is None:
                return
            result = dict(run.result_json or {})
            result["preflight"] = preflight
            if "required_sources" in preflight:
                run.total_sources = len(preflight["required_sources"])
            if "deferred_sources" in preflight:
                result["deferred_sources"] = preflight["deferred_sources"]
                if preflight["deferred_sources"]:
                    if run.status == "success":
                        run.status = "partial"
                    if result.get("status") == "success":
                        result["status"] = "partial"
            if warning:
                result["preflight_warning"] = "source_preflight_failed"
            run.result_json = result
            checkpoint = dict(run.checkpoint_json or {})
            checkpoint["preflight"] = preflight
            checkpoint["preflight_warning"] = bool(warning)
            run.checkpoint_json = checkpoint
            session.commit()

    def attach_result_details(self, details: dict[str, Any]) -> None:
        with self.session_factory() as session:
            run = session.get(LotSyncRun, self.run_id)
            if run is not None:
                run.result_json = {**(run.result_json or {}), **details}
                session.commit()
