"""Archive timed auctions on the provider end clock or Moscow day boundary."""
from contextlib import contextmanager
from datetime import timezone
import re

from sqlalchemy import select

from bankrotai.business_time import MOSCOW, to_moscow_datetime
from bankrotai.db import SourceLot
from bankrotai.services.publication_fields import PAUSED, receipt_for
from bankrotai.services.map_page_write import MapPromotionBusy, require_map_write_admission
from bankrotai.services.source_auction_facts import auction_timing_kind, source_auction_date


def local_clock(now):
    return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(MOSCOW).replace(tzinfo=None)


def elapsed(row, local):
    if (row.source_system in PAUSED or row.source_status not in {"active", "scheduled"}
            or not row.auction_at or row.public_offer_schedule or row.next_price_reduction_at):
        return None
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    receipt = receipt_for(row, raw)
    forms = " ".join(str(v or "") for v in (row.auction_type, raw.get("trade_form"),
        raw.get("trade_type"), receipt.get("observed_auction_type"))).casefold()
    if (not re.search(r"аукцион|auction", forms)
            or re.search(r"публичн|public.?offer|public.?proposal|конкурс|прям[а-я]+ продаж|своя цена", forms)
            or auction_timing_kind(row) != "auction" or raw.get("price_periods")
            or raw.get("auction_at_applicable") is False
            or receipt.get("auction_at_applicable") is False
            or raw.get("date_conflicts") or receipt.get("conflicting_date_fields")):
        return None
    start = to_moscow_datetime(source_auction_date(row, "auction_at"))
    if not start or start > local or (row.application_deadline and row.application_deadline > local):
        return None
    # An independently retained end clock must not be overridden by a
    # contradictory or empty receipt. It is a review case, not expiry evidence.
    raw_end = raw.get("auction_end_at")
    observed_end = receipt.get("auction_end_at")
    if raw_end and "auction_end_at" in receipt and (
            not observed_end or to_moscow_datetime(raw_end) != to_moscow_datetime(observed_end)):
        return None
    value = observed_end if "auction_end_at" in receipt else raw_end
    if value:
        end = to_moscow_datetime(value)
        if not end or end < start or ":" not in str(value):
            return None
        return "auction_end_elapsed" if local >= end else None
    return "auction_day_elapsed_msk" if start.date() < local.date() else None


class AuctionExpiryDeferred(MapPromotionBusy):
    def __init__(self, archived: int):
        super().__init__("Map promotion in progress; defer auction expiry")
        self.archived = archived


def admit_expiry_batch(session, archived: int):
    try:
        require_map_write_admission(session)
    except MapPromotionBusy as exc:
        raise AuctionExpiryDeferred(archived) from exc


@contextmanager
def expiry_batch_session(service, archived: int):
    with service.session_factory() as session:
        admit_expiry_batch(session, archived)
        yield session


def archive_elapsed(service, now):
    local = local_clock(now)
    last = total = 0
    while True:
        with expiry_batch_session(service, total) as session:
            rows = session.scalars(select(SourceLot).where(
                SourceLot.id > last, SourceLot.is_active.is_(True), SourceLot.is_archived.is_(False),
                SourceLot.source_status.in_(("active", "scheduled")), SourceLot.source_system.not_in(PAUSED),
                SourceLot.auction_at <= local,
            ).order_by(SourceLot.id).limit(200).with_for_update(skip_locked=True)).all()
            if not rows:
                return total
            last = rows[-1].id
            expired = []
            for row in rows:
                reason = elapsed(row, local)
                if reason:
                    row.is_active, row.is_archived = False, True
                    row.archived_at, row.archive_reason, row.source_status = now, reason, "expired"
                    expired.append(row)
            session.flush()
            for row in expired:
                service._reconcile_processed_after_source_archive(session, row, now)
            session.commit()
            total += len(expired)
