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
from bankrotai.services.map_page_write import MapPromotionBusy, require_map_write_admission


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
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy import text
    from bankrotai.db import LotSyncRun
    from uuid import uuid4

    # No global active run. All service commits are savepoints under one
    # transaction. Readers see either the entire partial batch or nothing.
    with tasks.SessionLocal() as outer, outer.begin():
        connection = outer.connection()
        if not outer.scalar(text("select pg_try_advisory_xact_lock(71844590321)")):
            raise SyncAlreadyRunningError("fedresurs_chrome")
        factory = sessionmaker(bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
        db = outer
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
            raise SyncAlreadyRunningError("fedresurs.ru")
        for model in (SourceLot, ProcessedLot):
            for key in db.scalars(
                select(model.external_id).where(model.source_system == SOURCE, model.external_id.in_(list(candidates)))
            ):
                candidates.pop(key, None)
        print("pages", len(payload["pages"]), reasons, "new", len(candidates), flush=True)
        if not candidates or not payload["apply"]:
            return
        require_map_write_admission(outer)
        service = NationwideIngestionService(factory)
        run = str(uuid4())
        started = utc_now()
        outer.add(
            LotSyncRun(
                id=run,
                triggered_by="fedresurs_chrome",
                trigger_type="manual_chrome",
                status="partial",
                total_sources=1,
                started_at=started,
                created_at=started,
            )
        )
        outer.flush()
        result = SourceSyncResult(source_system=SOURCE, pages_scanned=len(payload["pages"]))
        await service._persist_page(run, result, list(candidates.values()))
        if result.items_failed or result.items_inserted != len(candidates):
            raise RuntimeError("Incomplete batch, rolling back before advancing checkpoint")
        result.status = "partial"
        from bankrotai.services.ingestion_recovery import finalize_atomic_fedresurs_partial
        finalize_atomic_fedresurs_partial(outer, run, {"status": result.status, "sources": [service._result_payload(result)]}, utc_now())
        service._upsert_source_run(run, result, started_at=started, finished_at=utc_now())
    print(
        run, "inserted", result.items_inserted, "failed", result.items_failed, "quarantine", result.quarantine_reasons
    )
    if result.items_inserted:
        with Redis.from_url(tasks.settings.redis_url) as cache:
            tasks._mark_map_dirty(cache)


try:
    asyncio.run(ingest(json.load(sys.stdin)))
except (SyncAlreadyRunningError, MapPromotionBusy):
    print("Waiting for another sync")
    sys.exit(75)
