"""Drain fresh Chrome imports with the normal GEO worker's lock, pauses and publication gates."""

from bankrotai.services import geo_backfill as b
from bankrotai.db import SessionLocal, ProcessedLot, SourceLot, LotSyncRun
from sqlalchemy import select
from bankrotai import tasks as t
from bankrotai.services.map_publication_job import map_needs_geo_pause
from redis import Redis
import time
import uuid

if "shared_home_address" not in globals():
    from bankrotai.connectors.registry.fedresurs_chrome import shared_home_address


def pending(db):
    query = (
        select(ProcessedLot, SourceLot)
        .join(SourceLot, SourceLot.processed_lot_id == ProcessedLot.id)
        .join(LotSyncRun, LotSyncRun.id == SourceLot.last_sync_run_id)
        .outerjoin(b.GeoFailure, b.GeoFailure.lot_id == ProcessedLot.id)
        .where(
            LotSyncRun.triggered_by == "fedresurs_chrome",
            SourceLot.source_system == "fedresurs.ru",
            ProcessedLot.source_system == SourceLot.source_system,
            ProcessedLot.external_id == SourceLot.external_id,
            SourceLot.is_active,
            ~SourceLot.is_archived,
            b.GeoFailure.id.is_(None),
            ProcessedLot.duplicate_of_id.is_(None),
            ~ProcessedLot.is_archived,
            ProcessedLot.current_geo_lat.is_(None),
            ProcessedLot.current_geo_lon.is_(None),
        )
    )
    result = []
    for p, s in db.execute(query.order_by(ProcessedLot.id)):
        if not (p.address or p.cadastral_number):
            if s.address or s.cadastral_number or not s.description or s.description != p.description:
                continue
            address = shared_home_address(s.description)
            if not address:
                continue
            db.refresh(p, with_for_update=True)
            db.refresh(s, with_for_update=True)
            if (
                s.address
                or p.address
                or p.current_geo_lat is not None
                or p.current_geo_lon is not None
                or s.description != p.description
                or address != shared_home_address(s.description or "")
            ):
                continue
            s.address = p.address = address
            p.geo_input_hash = None
            p.needs_geo_check = True
            print("shared address", p.id, flush=True)
        result.append(p.id)
        if len(result) >= 40:
            break
    db.commit()
    return result


def drain():
    with Redis.from_url(t.settings.redis_url) as cache:
        idle = time.monotonic()
        while time.monotonic() - idle < 1800:
            with SessionLocal() as db:
                if b.is_geocoding_paused(db):
                    return
            if map_needs_geo_pause(t.settings.redis_url) or cache.exists(b._GEO_LOCK_NAME):
                time.sleep(20)
                continue
            with SessionLocal() as db:
                targets = pending(db)
            if not targets:
                time.sleep(45)
                continue
            try:
                res = b.geocode_pending_lots(
                    SessionLocal, limit=len(targets), lot_ids=targets, progress_task_id="fed-" + str(uuid.uuid4())
                )
            except b.GeoBatchAlreadyRunning:
                time.sleep(20)
                continue
            print(
                time.strftime("%F %T UTC"),
                {k: res.get(k) for k in ("queued", "processed", "failed", "geocoded")},
                flush=True,
            )
            if res.get("geocoded"):
                t._mark_map_dirty(cache)
            if not res.get("processed"):
                return
            idle = time.monotonic()
            time.sleep(10)


if __name__ == "__main__":
    drain()
