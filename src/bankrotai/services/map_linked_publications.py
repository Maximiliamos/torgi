"""Bounded, read-only lookup of corroborated publications for one map detail."""
from __future__ import annotations

from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.services.bidexpert_gis_evidence import bidexpert_target, corroborated_gis_schedule, gis_identity

_MAX_NOTICE_PUBLICATIONS = 24


def linked_gis_publication(session: Session, lot: ProcessedLot, source: SourceLot):
    if lot.duplicate_of_id is not None or source.source_system not in {"bidexpert.ru", "torgi.gov.ru"}:
        return None
    query = (
        select(ProcessedLot, SourceLot)
        .join(SourceLot, SourceLot.processed_lot_id == ProcessedLot.id)
        .where(
            ProcessedLot.source_system == SourceLot.source_system,
            ProcessedLot.external_id == SourceLot.external_id,
            ProcessedLot.duplicate_of_id.is_(None),
        )
    )
    if source.source_system == "bidexpert.ru":
        target = bidexpert_target(source)
        if not target:
            return None
        official = session.execute(query.where(
            SourceLot.source_system == "torgi.gov.ru", SourceLot.external_id == target,
        )).one_or_none()
        if official is None:
            return None
        official_lot, official_source = official
    else:
        official_lot, official_source = lot, source
    identity = gis_identity(official_source.external_id)
    if not identity:
        return None
    candidates = session.execute(query.where(
        SourceLot.source_system == "bidexpert.ru", SourceLot.notice_number == identity[0],
    ).limit(_MAX_NOTICE_PUBLICATIONS + 1)).all()
    if len(candidates) > _MAX_NOTICE_PUBLICATIONS:
        return None
    confirmed = [
        (p, s, schedule) for p, s in candidates
        if (schedule := corroborated_gis_schedule(
            s, official_source, bid_projection=p, gis_projection=official_lot,
        ))
    ]
    # No arbitrary choice when multiple BidExpert publication IDs claim one
    # official lot. Require the same answer in both lookup directions.
    if len(confirmed) != 1:
        return None
    mirror_lot, mirror_source, schedule = confirmed[0]
    if source.source_system == "bidexpert.ru" and mirror_lot.id != lot.id:
        return None
    counterpart = (mirror_lot, mirror_source) if official_lot.id == lot.id else (official_lot, official_source)
    # Use the validated provider-native lot identity. Generic URL evidence
    # intentionally cannot parse the public GIS application route suffix.
    key = sha256(f"gis-verified-display-v1:{official_source.external_id}".encode()).hexdigest()
    return counterpart, official_source, key, schedule
