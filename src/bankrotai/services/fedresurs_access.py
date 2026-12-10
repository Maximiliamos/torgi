"""Fail closed on public-source access refusal; do not block other sources."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.db import LotSyncRun, SourceHealthState
from bankrotai.services.incremental_detail_cache import parse_timestamp

SOURCE = "fedresurs.ru"
APPROVAL_ENV = "FEDRESURS_AUTOMATIC_ACCESS_APPROVED_AT"


def public_access_error(session: Session) -> str | None:
    """An explicit persisted provider refusal also stops interactive automation."""
    now = datetime.now(timezone.utc)
    approved = parse_timestamp(os.environ.get(APPROVAL_ENV))
    state = session.scalar(select(SourceHealthState).where(SourceHealthState.source_system == SOURCE))
    metadata: dict[str, Any] = dict(state.metadata_json or {}) if state is not None else {}
    refused = parse_timestamp(metadata.get("fedresurs_access_refused_at"))
    if refused is not None and (approved is None or approved > now or approved <= refused):
        return "Fedresurs access_limited: provider refused access; renewed operator approval required"
    circuit_until = parse_timestamp(metadata.get("circuit_open_until"))
    if metadata.get("circuit_state") == "open" and circuit_until and circuit_until > now:
        return "Fedresurs access_limited: source circuit cooldown"
    retry_at = parse_timestamp(metadata.get("next_retry_at"))
    if metadata.get("last_error_category") == "http_429" and retry_at and retry_at > now:
        return f"Fedresurs retry cooldown: HTTP 429; retry-after: {max(1, int((retry_at-now).total_seconds()))}"
    return None


def automatic_access_error(session: Session, run_id: str | None = None) -> str | None:
    # A public website responding once is not permission for a nationwide
    # automated sweep. Set this timestamp only after confirming permission and
    # the allowed request budget with the operator. No account or paid API required
    # by the code, and no automatic reset after a provider refusal.
    approved = parse_timestamp(os.environ.get(APPROVAL_ENV))
    now = datetime.now(timezone.utc)
    if approved is None or approved > now:
        return "Fedresurs access_limited: automatic bulk access not approved"
    error = public_access_error(session)
    if error:
        return error
    if run_id:
        run = session.get(LotSyncRun, run_id)
        checkpoint = dict(run.checkpoint_json or {}) if run is not None else {}
        evidence = (checkpoint.get("preflight") or {}).get("results", {}).get(SOURCE)
        if isinstance(evidence, dict) and not evidence.get("success"):
            return str(evidence.get("error") or evidence.get("message") or "Fedresurs preflight failed")[:500]
    return None


def prior_checkpoint(session_factory: Callable[[], Session], run_id: str, spec: Any, result: Any) -> tuple[str | None, dict[str, Any] | None]:
    if spec.source_id != SOURCE:
        return None, None
    from bankrotai.services.ingestion_incremental import filter_signature, resume_checkpoint_for_source

    result.filter_signature = filter_signature(spec)
    if spec.resume_from_checkpoint:
        prior = resume_checkpoint_for_source(session_factory, run_id, SOURCE, result.filter_signature)
        if prior:
            return prior["resume_cursor"], prior["connector_checkpoint"]
    return None, None


def ensure_automatic_access(session_factory: Callable[[], Session], run_id: str, source_id: str) -> None:
    if source_id != SOURCE:
        return
    with session_factory() as session:
        error = automatic_access_error(session, run_id)
    if error:
        raise RuntimeError(error)


def queue_scheduled_fallback(skipped: dict[str, Any], *, session_factory: Callable[[], Session],
                            paused: Callable[[str], bool], enqueue: Callable[..., Any]) -> dict[str, Any] | None:
    """Keep the new, non-archiving source runnable when required peers are down.

    The full scheduled attempt stays skipped. Only independently healthy,
    approved Fedresurs gets a separate durable source-only run.
    """
    if (skipped.get("reason") != "required_source_not_runnable"
            or SOURCE in skipped.get("missing_sources", []) or paused(SOURCE)):
        return None
    with session_factory() as session:
        error = automatic_access_error(session)
    if error:
        return None
    from bankrotai.services.source_resilience import probe_source_endpoint, record_source_probe

    probe = probe_source_endpoint(SOURCE)
    with session_factory() as session:
        record_source_probe(session, SOURCE, success=bool(probe.get("success")), error=probe.get("error"))
        session.commit()
    if not probe.get("success"):
        return {"source_system": SOURCE, "status": "blocked", "preflight": probe}
    try:
        task = enqueue(args=[SOURCE, "incremental"], countdown=60)
        return {"source_system": SOURCE, "status": "queued", "task_id": str(task.id), "preflight": probe}
    except Exception as exc:
        return {"source_system": SOURCE, "status": "schedule_failed", "error": str(exc)[:500]}
