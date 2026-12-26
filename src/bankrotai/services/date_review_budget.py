"""Bound exact-card work without taking a slot from providers still waiting."""
from collections.abc import Iterator, Sequence

from bankrotai.services.ingestion_models import SourceSyncResult


def wave_ids(ids: Sequence[int], result: SourceSyncResult, limit: int,
             adaptive: bool, waiting: set[str]) -> Iterator[int]:
    """Read live queue state after the first batch and stop extra work on errors."""
    yield from ids[:limit]
    if not adaptive or result.source_system != "bidexpert.ru" or waiting:
        return
    for source_id in ids[limit:1000]:
        if result.items_failed:
            break
        yield source_id


def prioritize_card_review(refresh, spec):
    return refresh.refresh_closures and (
        refresh.scheduled or (refresh.refresh_card_facts and spec.source_id == "bidexpert.ru")
    )
