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
    russian = ("окончен", "завершен", "завершён", "завершены", "закрыт", "закрыты",
               "отменен", "отменён", "отменены", "прекращен", "прекращён", "архив",
               "не состоялся", "не состоялись")
    return or_(value.in_(tuple(ENDED_STATUSES) + russian), *(
        value.like(prefix + "%") for prefix in
        ("торги заверш", "торги отмен", "торги прекращ", "торги окончены", "торги не состоя",
         "аукцион заверш", "аукцион отмен", "аукцион не состоя", "лот продан")
    ))


def primary_source_terminal_condition():
    return select(SourceLot.id).where(
        SourceLot.source_system == ProcessedLot.source_system,
        SourceLot.external_id == ProcessedLot.external_id,
        terminal_status_condition(SourceLot.source_status),
    ).correlate(ProcessedLot).exists()


def active_map_condition():
    return and_(
        ProcessedLot.is_archived.is_(False),
        ~terminal_status_condition(ProcessedLot.auction_status),
        ~primary_source_terminal_condition(),
    )
