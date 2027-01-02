"""Retryable publication of immutable map datasets behind existing quality gates."""
from __future__ import annotations

import logging
from typing import Any, Callable

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

MAP_BUILD_LOCK = "bankrotai:map-dataset-build"
GEO_YIELD_KEY = "bankrotai:geo-yield-to-publication"


def map_needs_geo_pause(redis_url: str) -> bool:
    """Let an in-flight build or its bounded retry finish before another GEO batch."""
    from redis import Redis

    client = Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
    try:
        return bool(client.get(MAP_BUILD_LOCK) or client.get(GEO_YIELD_KEY))
    finally:
        client.close()



def current_map_pipeline_state(session_factory: Callable[[], Session], *, settings: Any) -> dict[str, Any]:
    """Inspect exact installed pipeline vs ready dataset, independent of delivery mode."""
    from sqlalchemy import select
    from bankrotai.db import MapDataset
    from bankrotai.services.map_dataset_version import MAP_DATASET_REVISION, dataset_matches_current_pipeline

    with session_factory() as session:
        rows = list(session.scalars(select(MapDataset).where(MapDataset.is_current.is_(True))))
        current = rows[0] if len(rows) == 1 else None
        version = current.version if current is not None else None
        ready = current is not None and current.status == "ready" and current.published_at is not None
    matches = bool(ready and version and dataset_matches_current_pipeline(
        version, object_store_enabled=settings.map_object_store_enabled,
        object_store_layout=settings.map_object_store_layout,
    ))
    return {
        "current_version": version, "current_dataset_count": len(rows), "matches": matches,
        "expected_revision": MAP_DATASET_REVISION, "object_store_enabled": settings.map_object_store_enabled,
        "layout": settings.map_object_store_layout,
    }


def request_current_pipeline_publication(
    session_factory: Callable[[], Session], *, settings: Any,
    mark_dirty: Callable[[Any], None], dirty_key: str,
) -> dict[str, Any]:
    """Notify the stock watchdog once; do not bypass its quiet window or gates."""
    state = current_map_pipeline_state(session_factory, settings=settings)
    if state["matches"]:
        return {**state, "notification": "not_needed"}
    from redis import Redis

    client = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
    try:
        if client.get(dirty_key):
            notification = "already_pending"
        elif client.get(MAP_BUILD_LOCK):
            notification = "build_in_progress"
        else:
            mark_dirty(client)
            notification = "marked_dirty"
        return {**state, "notification": notification}
    finally:
        client.close()


def publish_current_map_dataset(
    session_factory: Callable[[], Session], *, settings: Any,
    mark_dirty: Callable[[Any], None], cleanup: Callable[[], Any], fingerprint_key: str,
) -> dict:
    """Publish a new immutable map version after source or geo changes."""
    from redis import Redis

    from sqlalchemy import select

    from bankrotai.db import MapDataset
    from bankrotai.services.map_builder import build_map_dataset, map_source_fingerprint, map_publication_blockers
    from bankrotai.services.map_dataset_version import dataset_matches_current_pipeline

    client = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
    lock = client.lock(MAP_BUILD_LOCK, timeout=1800, blocking_timeout=0)
    if not lock.acquire(blocking=False):
        client.close()
        return {"status": "skipped", "reason": "build-already-running"}
    try:
        with session_factory() as session:
            blockers = map_publication_blockers(session)
            if blockers:
                mark_dirty(client)
                if blockers == ["geo_in_progress"]:
                    # Cover the 180s quiet window plus beat jitter. The running
                    # batch finishes normally. A lost retry cannot freeze GEO.
                    client.set(GEO_YIELD_KEY, "1", ex=300)
                return {"status": "deferred", "reason": "upstream_work_in_progress", "blockers": blockers}
            source_fingerprint = map_source_fingerprint(session)
            current_version = session.scalar(
                select(MapDataset.version)
                .where(MapDataset.is_current.is_(True), MapDataset.status == "ready")
            )
        previous_fingerprint = client.get(fingerprint_key)
        if previous_fingerprint is not None:
            previous_fingerprint = (
                previous_fingerprint.decode("utf-8")
                if isinstance(previous_fingerprint, bytes)
                else str(previous_fingerprint)
            )
        current_pipeline_matches = bool(
            current_version
            and dataset_matches_current_pipeline(
                current_version,
                object_store_enabled=settings.map_object_store_enabled,
                object_store_layout=settings.map_object_store_layout,
            )
        )
        if previous_fingerprint == source_fingerprint and current_pipeline_matches:
            return {
                "status": "skipped",
                "reason": "map-source-unchanged",
                "source_fingerprint": source_fingerprint,
                "current_version": current_version,
            }

        # A certificate can change independently of the public marker fields.
        # Recheck after an hour even without a new input fingerprint.
        blocked_key = fingerprint_key + ":coverage-blocked"
        signature = f"{current_version}:{source_fingerprint}:{settings.min_map_coverage_ratio}:{settings.min_map_points}"
        if client.get(blocked_key) in (signature, signature.encode()):
            mark_dirty(client)
            return {"status": "deferred", "reason": "unchanged-coverage-rejection"}
        result = build_map_dataset(session_factory)
        if result.get("stage") == "coverage_preflight":
            client.set(blocked_key, signature, ex=3600)
        if result.get("promotion_status") in {"rejected", "deferred"}:
            mark_dirty(client)
        if result.get("promotion_status") == "published":
            client.set(fingerprint_key, source_fingerprint)
        if result.get("promotion_status") in {"published", "rejected"}:
            try:
                cleanup()
                result["retention"] = {"status": "queued"}
            except Exception as exc:
                logger.exception("Could not queue map retention after publication")
                result["retention"] = {"status": "schedule_failed", "error": str(exc)[:500]}
        return {"status": str(result.get("status") or "published"), **result}
    except Exception:
        # The minute watchdog consumed its generation before queueing this task.
        # Preserve a retry when a gate, transient error or racing source change
        # prevents publication. Never alter the current dataset on this path.
        try:
            mark_dirty(client)
        except Exception:
            logger.exception("Could not retain pending map publication after failure")
        raise
    finally:
        try:
            lock.release()
        except Exception:
            logger.warning("Map dataset lock expired before release")
        client.close()

