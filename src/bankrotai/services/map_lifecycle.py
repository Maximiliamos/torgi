"""Keep terminal primary publications out of every active map query.

A duplicate publication describes a different sale. Its status must never
close the primary sale, and a past application deadline alone is not closure.
"""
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


def primary_source_excluded_condition(*, recheck=False):
    return select(SourceLot.id).where(
        SourceLot.source_system == ProcessedLot.source_system,
        SourceLot.external_id == ProcessedLot.external_id,
        or_(terminal_status_condition(SourceLot.source_status),
            SourceLot.is_archived.is_(True),
            False if recheck else SourceLot.is_active.is_(False)),
    ).correlate(ProcessedLot).exists()


def active_map_condition(*, recheck=False):
    return and_(
        ProcessedLot.is_archived.is_(False),
        ~terminal_status_condition(ProcessedLot.auction_status),
        ~primary_source_excluded_condition(recheck=recheck),
    )
