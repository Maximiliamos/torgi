"""Trade-form counts captured only in the bounded background Reliability worker."""
from __future__ import annotations

from copy import deepcopy
from datetime import timedelta, timezone
from threading import Lock
from time import monotonic

from sqlalchemy import select, text

from bankrotai.db import BackgroundTaskState, LotSyncRun, MapDataset, utc_now
from bankrotai.services.trade_form_audit import active_trade_form_counts

AUDITED_SOURCES = tuple(sorted("""
torgi-russia.ru torgi.gov.ru bidexpert.ru m-ets.ru lot-online.ru roseltorg.ru
cdtrf.ru nistp.ru sistematorg.com arbbitlot.ru rus-on.ru etp-profit.ru centerr.ru
fabrikant.ru etpu.ru ausib.ru electro-torgi.ru sberbank-ast.ru akosta.info
aukcioncenter.ru alfalot.ru utpl.ru
""".split()))
COUNT_FIELDS = ("active", "verified", "review_required", "unknown", "recognized")
TTL_SECONDS = 900
RETRY_SECONDS = 120
_LOCK = Lock()
_CACHE: dict = {"snapshot": None, "at": 0.0, "next_attempt": 0.0, "running": False, "failed": False}


def trade_form_snapshot() -> dict:
    """Return only cached evidence. A cold cache is unknown, never zero."""
    with _LOCK:
        snapshot = deepcopy(_CACHE.get("snapshot"))
        failed = bool(_CACHE["failed"])
        fresh = snapshot is not None and monotonic() - _CACHE["at"] < TTL_SECONDS
    quality = "unknown"
    if snapshot is not None and fresh and not failed and snapshot["totals"]["active"] > 0:
        quality = "review_required" if snapshot["totals"]["review_required"] else "verified"
    return {
        "scope": "audited_22_active_publications",
        "review_state": "unverified_count_not_durable_jobs",
        "status": "error" if failed else "checked" if fresh else "stale" if snapshot else "not_checked",
        "quality_status": quality,
        "as_of": snapshot["as_of"] if snapshot else None,
        "totals": snapshot["totals"] if snapshot else None,
        "by_source": snapshot["by_source"] if snapshot else None,
    }


def _busy(session) -> bool:
    # Don't race heavy ingestion/GEO or a recent map build. A stale building
    # row older than the build lease does not block the form audit forever.
    for query in (
        select(LotSyncRun.id).where(LotSyncRun.status.in_(("queued", "running"))),
        select(BackgroundTaskState.id).where(
            BackgroundTaskState.status.in_(("queued", "running")),
            BackgroundTaskState.task_type.in_(("geocoding", "geo_backfill")),
        ),
        select(MapDataset.id).where(
            MapDataset.status == "building", MapDataset.created_at >= utc_now() - timedelta(minutes=30)
        ),
    ):
        if session.scalar(query.limit(1)) is not None:
            return True
    return False


def _read_counts(factory) -> dict | None:
    with factory() as session:
        if session.get_bind().dialect.name != "postgresql":
            return None
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        session.execute(text("SET TRANSACTION READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '35s'"))
        session.execute(text("SET LOCAL max_parallel_workers_per_gather = 0"))
        # Distinct shared transaction lock prevents simultaneous scans across
        # API workers; a busy owner never blocks the summary worker.
        if not session.execute(text("SELECT pg_try_advisory_xact_lock(724822, 1492)")).scalar_one():
            return None
        if _busy(session):
            return None
        as_of = utc_now().replace(tzinfo=timezone.utc).isoformat()
        counts = active_trade_form_counts(session, sources=AUDITED_SOURCES, deadline_monotonic=monotonic() + 35)
        totals = {field: sum(source[field] for source in counts.values()) for field in COUNT_FIELDS}
        return {"as_of": as_of, "totals": totals, "by_source": counts}


def refresh_trade_form_snapshot_if_due(factory) -> None:
    """Called only by the existing summary background worker."""
    now = monotonic()
    with _LOCK:
        if _CACHE["running"] or now < _CACHE["next_attempt"]:
            return
        _CACHE["running"] = True
    failed = False
    snapshot = None
    try:
        snapshot = _read_counts(factory)
    except Exception:
        failed = True
    finally:
        completed = monotonic()
        with _LOCK:
            if snapshot is not None:
                _CACHE.update(snapshot=snapshot, at=completed)
            _CACHE.update(running=False, failed=failed, next_attempt=completed + (
                TTL_SECONDS if snapshot is not None else RETRY_SECONDS
            ))


def with_trade_form_snapshot(summary: dict) -> dict:
    """Attach cached counts outside the shared summary cache, without DB work."""
    forms = trade_form_snapshot()
    result = {**summary, "data_quality": {**summary.get("data_quality", {}), "trade_forms": forms}}
    system = summary.get("system")
    if isinstance(system, dict) and forms["quality_status"] != "verified":
        reason = ("Требуют проверки формы торгов" if forms["quality_status"] == "review_required"
                  else "Формы торгов не проверены свежим аудитом")
        result["system"] = {
            **system, "status": "degraded" if system.get("status") == "ok" else system.get("status"),
            "reasons": list(dict.fromkeys([*system.get("reasons", []), reason]))[:8],
        }
    return result
