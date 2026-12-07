"""One-time postdeploy date repair using the ordinary ingestion queue."""
from __future__ import annotations

import json

from sqlalchemy import select

from bankrotai.db import AppSetting, LotSyncRun
from bankrotai.services.map_auction_dates import candidates, published_map_lot_ids, source_access_error

REPAIR_KEY = "map_dates_repair_20261207_v2"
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
