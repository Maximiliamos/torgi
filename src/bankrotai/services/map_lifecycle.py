"""Keep terminal primary publications out of every active map query.

A duplicate publication describes a different sale. Its status must never
close the primary sale, and a past application deadline alone is not closure.
"""
from datetime import datetime

from bankrotai.business_time import MOSCOW, to_moscow_datetime
from sqlalchemy import and_, func, or_, select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.services.map_payload import ENDED_STATUSES


def terminal_status_condition(column):
    # Stored source statuses include provider text as well as normalized codes.
    value = func.lower(func.trim(func.coalesce(column, "")))
    # SQLite lower() is ASCII-only; Unicode-aware regex keeps the same result
    # in local SQLite checks and PostgreSQL. Anchor the actual sale stage:
    # "Прием заявок окончен" does not mean that the sale itself is closed.
    russian = (
        r"(?i)^(?:окончен[а-яё]*|заверш[её]н[а-яё]*|закрыт[а-яё]*|отмен[её]н[а-яё]*|"
        r"прекращ[её]н[а-яё]*|архив|не состоял[а-яё]*|"
        r"торги (?:заверш[её]н|отмен[её]н|прекращ[её]н|окончен|не состоя|состоял)[а-яё]*|"
        r"аукцион (?:заверш[её]н|отмен[её]н|не состоя)[а-яё]*|лот продан)(?:$|[ .,(])"
    )
    return or_(value.in_(tuple(ENDED_STATUSES)), value.regexp_match(russian))


def stale_publication_condition(now=None):
    """Review only. Never infer a sale outcome or mutate source data."""
    local = to_moscow_datetime(now) if now is not None else datetime.now(MOSCOW).replace(tzinfo=None)
    if local is None:
        raise ValueError('Invalid review timestamp')
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    status = func.lower(func.trim(SourceLot.source_status))
    form = func.coalesce(SourceLot.auction_type, "")
    offer = form.regexp_match(r"(?i)публичн[а-яё]* +предлож|public[ _-]?(?:offer|proposal)")
    timed = form.regexp_match(r"(?i)аукцион|auction|конкурс|concours")
    # Application close is not auction close. Protect current-day auctions,
    # explicit extensions, price steps and subsequent scheduled events.
    past_event = and_(SourceLot.auction_at < midnight,
                      SourceLot.raw_data["auction_end_at"].as_string().is_(None),
                      SourceLot.raw_data["map_auction_dates_refresh"]["auction_end_at"].as_string().is_(None))
    return and_(
        SourceLot.is_active.is_(True), SourceLot.is_archived.is_(False),
        or_(SourceLot.next_price_reduction_at.is_(None), SourceLot.next_price_reduction_at <= local),
        or_(SourceLot.application_deadline.is_(None), SourceLot.application_deadline <= local),
        or_(and_(timed, ~offer, past_event, status.in_(("active", "scheduled"))),
            and_(SourceLot.application_deadline <= local,
                 or_(SourceLot.auction_at.is_(None), SourceLot.auction_at <= local),
                 or_(and_(offer, status.in_(("active", "scheduled", "unknown"))),
                     status.regexp_match(r"(?i)^(?:открыт )?при[её]м заявок$")))),
    )


def primary_source_excluded_condition(*, recheck=False):
    return select(SourceLot.id).where(
        SourceLot.source_system == ProcessedLot.source_system,
        SourceLot.external_id == ProcessedLot.external_id,
        or_(terminal_status_condition(SourceLot.source_status),
            False if recheck else stale_publication_condition(),
            SourceLot.is_archived.is_(True),
            False if recheck else SourceLot.is_active.is_(False)),
    ).correlate(ProcessedLot).exists()


def active_map_condition(*, recheck=False):
    return and_(
        ProcessedLot.is_archived.is_(False),
        ~terminal_status_condition(ProcessedLot.auction_status),
        ~primary_source_excluded_condition(recheck=recheck),
    )
