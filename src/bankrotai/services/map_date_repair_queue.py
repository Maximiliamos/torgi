"""One-time postdeploy date repair using the ordinary ingestion queue."""
from __future__ import annotations

import json

from sqlalchemy import select

from bankrotai.db import AppSetting, LotSyncRun
from bankrotai.services.map_auction_dates import candidates, published_map_lot_ids, source_access_error

REPAIR_KEY = "map_dates_repair_20261208_v3"
# Only the three existing, explicitly scoped parsers changed in this release.
REPAIR_SOURCES = ("lot-online.ru", "m-ets.ru", "torgi-russia.ru")


def queue_postdeploy_date_repair(session_factory, *, enqueue) -> dict:
    """No provider requests here; preserve all existing access gates and leases.

    The workflow serializes submission. If the broker accepts a task but the
    marker commit fails, a repeat submission is possible; the existing durable
    ingestion lease and per-publication receipts still prevent overlap.
    """
    with session_factory() as session:
        marker = session.scalar(select(AppSetting).where(AppSetting.key == REPAIR_KEY))
        if marker is not None:
            return {"status": "already_submitted"}
        active_date_run = session.scalar(select(LotSyncRun.id).where(
            LotSyncRun.trigger_type == "auction_dates",
            LotSyncRun.status.in_(("queued", "running")),
        ))
        if active_date_run is not None:
            return {"status": "existing_date_run", "run_id": active_date_run}
        ids = published_map_lot_ids(session)
        counts = {}
        blocked = []
        for source in REPAIR_SOURCES:
            if source_access_error(session, source):
                blocked.append(source)
                continue
            count = len(candidates(session, ids, source))
            if count:
                counts[source] = count
        if not counts:
            return {"status": "no_eligible_candidates", "blocked": blocked}
        task = enqueue(kwargs={"sources": sorted(counts)}, countdown=30)
        receipt = {"status": "queued", "task_id": str(task.id),
                   "candidate_counts": counts, "blocked": blocked}
        session.add(AppSetting(key=REPAIR_KEY, value=json.dumps(receipt, sort_keys=True)))
        session.commit()
        return receipt


def read_postdeploy_date_repair_status(
    session, *, task_status_lookup=None, max_chain: int = 12
) -> dict | None:
    """Read the one-time repair marker and bounded Celery result chain.

    This function is deliberately read-only. A PENDING Celery result is
    ambiguous (queued, not started, or result metadata unavailable) and must
    never be interpreted as proof that a repair run is active or terminal.
    """
    marker = session.scalar(select(AppSetting).where(AppSetting.key == REPAIR_KEY))
    if marker is None:
        return None
    try:
        receipt = json.loads(marker.value or "{}")
    except (TypeError, ValueError):
        receipt = {"receipt_parse_error": True}
    if not isinstance(receipt, dict):
        receipt = {"receipt_parse_error": True}

    chain: list[dict[str, str]] = []
    current_task_id = str(receipt.get("task_id") or "")
    seen = set()
    while (
        current_task_id
        and task_status_lookup is not None
        and len(chain) < max(1, min(int(max_chain), 20))
        and current_task_id not in seen
    ):
        seen.add(current_task_id)
        try:
            state, result = task_status_lookup(current_task_id)
        except Exception as exc:
            chain.append({
                "task_id": current_task_id,
                "state": "unavailable",
                "error_type": type(exc).__name__,
            })
            break
        state = str(state or "unknown").upper()
        item = {"task_id": current_task_id, "state": state}
        next_task_id = None
        if state == "SUCCESS" and isinstance(result, dict):
            if result.get("run_id") is not None:
                item["run_id"] = str(result["run_id"])
            next_task_id = result.get("continuation_task_id")
        chain.append(item)
        current_task_id = str(next_task_id or "")

    return {
        "marker_key": REPAIR_KEY,
        "marker_updated_at_utc": marker.updated_at.isoformat() if marker.updated_at else None,
        "receipt": receipt,
        "task_chain": chain,
        "task_chain_note": (
            "PENDING is ambiguous: queued, not started, or result metadata unavailable; "
            "use LotSyncRun status for terminal run evidence."
        ),
    }
