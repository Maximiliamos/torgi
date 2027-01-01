"""Run inside the ingestion worker after the Chrome normalizer."""

if "normalize" not in globals():
    from bankrotai.connectors.registry.fedresurs_chrome import normalize

import asyncio
import json
import sys
from collections import Counter
from redis import Redis
from sqlalchemy import select
from bankrotai import tasks
from bankrotai.db import AppSetting, SourceLot, ProcessedLot, LotSyncSourceRun, utc_now
from bankrotai.services.fedresurs_access import SOURCE, automatic_access_error
from bankrotai.services.ingestion import NationwideIngestionService, SyncAlreadyRunningError
from bankrotai.services.ingestion_models import SourceSyncResult


async def ingest(payload):
    reasons = Counter()
    candidates = {}
    for page in payload["pages"]:
        try:
            rows = list(normalize(page))
        except ValueError as exc:
            reasons["review_" + type(exc).__name__] += 1
            continue
        for idx, reason, item in rows:
            reasons[reason] += 1
            if reason == "candidate":
                assert item.source_system == SOURCE
                candidates[item.external_id] = item
    with tasks.SessionLocal() as db:
        flags = dict(db.execute(select(AppSetting.key, AppSetting.value)).all())
        if (
            automatic_access_error(db)
            or flags.get("source_paused:" + SOURCE) != "true"
            or any(
                flags.get(k, "false").lower() not in ("0", "false", "off")
                for k in ("catalogue_paused", "catalogue_discovery_paused")
            )
        ):
            raise RuntimeError("Gate closed")
        if db.scalar(
            select(LotSyncSourceRun.id).where(
                LotSyncSourceRun.source_system == SOURCE, LotSyncSourceRun.status.in_(["queued", "running"])
            )
        ):
            raise RuntimeError("Busy")
        for model in (SourceLot, ProcessedLot):
            for key in db.scalars(
                select(model.external_id).where(model.source_system == SOURCE, model.external_id.in_(list(candidates)))
            ):
                candidates.pop(key, None)
    print("pages", len(payload["pages"]), reasons, "new", len(candidates), flush=True)
    if not candidates or not payload["apply"]:
        return
    service = NationwideIngestionService(tasks.SessionLocal)
    run = service.create_run(triggered_by="fedresurs_chrome", trigger_type="manual_chrome", total_sources=1)
    result = SourceSyncResult(source_system=SOURCE, pages_scanned=len(payload["pages"]))
    started = utc_now()
    try:
        service._mark_run_running(run)
        service._upsert_source_run(run, result, started_at=started)
        await service._persist_page(run, result, list(candidates.values()))
        result.status = "partial"
    except Exception:
        result.status = "failed"
        raise
    finally:
        service._finalize_run(run, {"status": result.status, "sources": [service._result_payload(result)]})
        service._upsert_source_run(run, result, started_at=started, finished_at=utc_now())
    print(
        run, "inserted", result.items_inserted, "failed", result.items_failed, "quarantine", result.quarantine_reasons
    )
    if result.items_inserted:
        with Redis.from_url(tasks.settings.redis_url) as cache:
            tasks._mark_map_dirty(cache)


try:
    asyncio.run(ingest(json.load(sys.stdin)))
except SyncAlreadyRunningError:
    print("Waiting for another sync")
    sys.exit(75)
