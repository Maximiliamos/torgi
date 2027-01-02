"""Publish lifecycle changes even when no new coordinates or prices arrive."""
import logging

from redis import Redis

from bankrotai.services.ingestion import NationwideIngestionService
from bankrotai.services.auction_expiry import AuctionExpiryDeferred

logger = logging.getLogger(__name__)


def expire_ended_lots_and_mark_map(session_factory, *, settings, mark_dirty):
    try:
        archived = NationwideIngestionService(session_factory)._expire_elapsed_auctions()
    except AuctionExpiryDeferred as exc:
        archived = exc.archived
        result = {"archived": archived, "status": "deferred", "reason": "map_publication", "resume": "celery-beat"}
    else:
        result = {"archived": archived}
    if archived:
        client = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
        try:
            mark_dirty(client)
        except Exception:
            logger.exception("Could not mark map dirty after source-status expiry")
            raise
        finally:
            client.close()
    return result
