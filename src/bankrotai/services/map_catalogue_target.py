"""Read-only display matching. Catalogue clocks/prices never replace sale facts."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.business_time import MOSCOW
from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import _processed_lot_cadastral_numbers as assets
from bankrotai.services.bidexpert_gis_evidence import KEY, NAVIGATION_KEY, bidexpert_target, gis_identity
from bankrotai.services.linked_timing import GIS


def _text(value):
    # Keep words, unit numbers, decimal separators and punctuation intact.
    return re.sub(r"(?<!\d)\s+|\s+(?!\d)", "", " ".join((value or "").casefold().split()))


def _catalogue_terms(source):
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    if source.source_system == "lot-online.ru":
        if raw.get("detail_identity_verified") is True and raw.get("detail_external_id") == source.external_id:
            return source.application_deadline, source.start_price, None
        return None
    if (source.source_system != "bidexpert.ru" or raw.get("catalogue_template") != "rendered-card-v1"
            or raw.get("date_conflicts") or raw.get("geo_gis_lot_id")
            or (KEY in raw and not bidexpert_target(source))
            or not re.fullmatch(r"bidexpert:[0-9]+", source.external_id)
            or source.source_url != "https://bidexpert.ru/bids/lot/?n=" + source.external_id.split(":")[1]):
        return None
    match = re.match(r"Подача заявок до:\s*(\d{2}-\d{2}-\d{4}, \d{2}:\d{2})(?:\s*\([^)]*\))?$",
                     str(raw.get("catalogue_deadline_text") or ""))
    if not match:
        return None
    try:
        shown = datetime.strptime(match[1], "%d-%m-%Y, %H:%M")
        price = Decimal(str(raw.get("catalogue_display_price")))
    except (ValueError, InvalidOperation):
        return None
    if not price.is_finite() or price != price.to_integral_value():
        return None
    deadline = shown.replace(tzinfo=timezone.utc).astimezone(MOSCOW).replace(tzinfo=None)
    if source.application_deadline not in (None, shown, deadline):
        return None
    return deadline, price, shown


def _official_match(lot, mirror, candidate, official, shown):
    identity = gis_identity(official.external_id)
    url = GIS.fullmatch(official.source_url or "")
    raw = official.raw_data if isinstance(official.raw_data, dict) else {}
    original = raw.get("raw")
    if (not identity or not url or url.groups() != identity or not isinstance(original, dict)
            or original.get("id") != "_".join(identity) or raw.get("date_conflicts")
            or str(original.get("noticeNumber")) != identity[0] or str(original.get("lotNumber")) != identity[1]
            or candidate.start_price != official.start_price or assets(lot) != assets(candidate)
            or _text(lot.description) != _text(candidate.description)):
        return False
    if shown is not None:
        target = bidexpert_target(mirror)
        if target and target != official.external_id:
            return False
        if NAVIGATION_KEY in mirror.raw_data:
            nav = mirror.raw_data[NAVIGATION_KEY]
            if (not isinstance(nav, dict) or nav.get("bidexpert_id") != mirror.external_id
                    or nav.get("gis_id") != official.external_id):
                return False
        try:
            end = datetime.fromisoformat(str(original.get("biddEndTime")))
        except ValueError:
            return False
        if end.tzinfo is None or end != shown.replace(tzinfo=timezone.utc):
            return False
    if mirror.auction_at and official.auction_at:
        times = {official.auction_at}
        if shown is not None:
            times.add(official.auction_at.replace(tzinfo=MOSCOW).astimezone(timezone.utc).replace(tzinfo=None))
        if mirror.auction_at not in times:
            return False
    return True


def catalogue_target_id(session: Session, lot: ProcessedLot, mirror: SourceLot) -> int | None:
    if lot.duplicate_of_id or lot.is_archived or mirror.is_archived:
        return None
    terms = _catalogue_terms(mirror)
    if not terms:
        return None
    deadline, price, shown = terms
    description = _text(lot.description)
    minimum = 50 if any(number in description for number in assets(lot)) else 80
    if (not deadline or not price or price <= 0 or len(description) < minimum
            or not re.search(r"\d", description) or description != _text(mirror.description)):
        return None
    # Narrow by indexed deadline and price before fetching large raw documents.
    tolerance = Decimal("0.50") if shown is not None else Decimal(0)
    rows = session.execute(
        select(ProcessedLot, SourceLot)
        .join(SourceLot, SourceLot.processed_lot_id == ProcessedLot.id)
        .where(
            SourceLot.application_deadline == deadline,
            SourceLot.start_price.between(price - tolerance, price + tolerance),
            SourceLot.source_system == "torgi.gov.ru",
            SourceLot.source_system == ProcessedLot.source_system,
            SourceLot.external_id == ProcessedLot.external_id,
            SourceLot.is_archived.is_(False), SourceLot.is_active.is_(True),
            ProcessedLot.duplicate_of_id.is_(None), ProcessedLot.is_archived.is_(False),
        ).limit(25)
    ).all()
    if len(rows) > 24:
        return None
    matches = [
        candidate.id for candidate, source in rows
        if lot.start_price in (None, candidate.start_price) and mirror.start_price in (None, candidate.start_price)
        and _official_match(lot, mirror, candidate, source, shown)
    ]
    return matches[0] if len(matches) == 1 else None
