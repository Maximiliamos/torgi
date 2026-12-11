"""Publish lifecycle changes even when no new coordinates or prices arrive."""
import logging

from redis import Redis

from bankrotai.services.ingestion import NationwideIngestionService

logger = logging.getLogger(__name__)


def expire_ended_lots_and_mark_map(session_factory, *, settings, mark_dirty):
    archived = NationwideIngestionService(session_factory)._expire_elapsed_auctions()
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
