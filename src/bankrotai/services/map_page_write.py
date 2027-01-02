"""Coordinate page persistence with the atomic map version switch."""
import asyncio
import time

from sqlalchemy import text
from sqlalchemy.orm import Session


class MapPromotionBusy(RuntimeError):
    """Admission deferred before any durable run or provider work starts."""


def require_map_write_admission(session: Session) -> None:
    if session.get_bind().dialect.name != "postgresql":
        return
    from bankrotai.services.map_builder import _PROMOTION_ADVISORY_LOCK_KEY

    if not session.scalar(
        text("SELECT pg_try_advisory_xact_lock_shared(:key)"),
        {"key": _PROMOTION_ADVISORY_LOCK_KEY},
    ):
        raise MapPromotionBusy("Map promotion in progress; retry admission")


async def wait_for_map_promotion(session: Session, *, deadline_seconds: float = 150) -> None:
    """Reserve a page write before any row locks, without extending DB statement timeouts."""
    if session.get_bind().dialect.name != "postgresql":
        return
    from sqlalchemy import text
    from bankrotai.services.map_builder import _PROMOTION_ADVISORY_LOCK_KEY

    deadline = time.monotonic() + deadline_seconds
    while not session.scalar(
        text("SELECT pg_try_advisory_xact_lock_shared(:key)"),
        {"key": _PROMOTION_ADVISORY_LOCK_KEY},
    ):
        if time.monotonic() >= deadline:
            raise TimeoutError("Map promotion did not release the page write window")
        await asyncio.sleep(0.5)
