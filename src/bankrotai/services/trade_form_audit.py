"""Bounded read-only audit by source, using exactly the card classification."""
from collections import Counter
from types import SimpleNamespace
from time import monotonic

from sqlalchemy import case, select

from bankrotai.db import SourceLot as S
from bankrotai.services.publication_fields import PAUSED
from bankrotai.services.source_auction_facts import TIMING_FORM_RECEIPT
from bankrotai.services.trade_form import TYPED_AUCTION_HOSTS, TYPED_AUCTION_RAW_FIELDS, trade_form_payload


def active_trade_form_counts(session, *, sources=None, deadline_monotonic=None):
    """Report active publication counts; unverified count is the review backlog.

    This routine intentionally does not create review jobs or mark them complete.
    An optional explicit source list reproduces a named audit scope including
    sources with no active rows. Typed routes also fetch bounded proof metadata.
    """
    scope = tuple(dict.fromkeys(sources)) if sources is not None else ()
    totals: dict[str, Counter[str]] = {name: Counter() for name in scope if name not in PAUSED}
    query = select(
        S.id, S.source_system, S.external_id, S.auction_type, S.lot_url,
        S.raw_data[TIMING_FORM_RECEIPT].label("form_receipt"),
        S.raw_data["map_auction_dates_refresh"].label("date_receipt"),
        *(case((S.source_system.in_(tuple(TYPED_AUCTION_HOSTS)), S.raw_data[key])).label(key)
          for key in TYPED_AUCTION_RAW_FIELDS),
    ).where(S.is_active.is_(True), S.is_archived.is_(False), S.source_system.not_in(PAUSED))
    if sources is not None:
        query = query.where(S.source_system.in_(scope))
    for index, row in enumerate(session.execute(query.execution_options(yield_per=200))):
        if deadline_monotonic is not None and index % 200 == 0 and monotonic() >= deadline_monotonic:
            raise TimeoutError("Trade form count exceeded its background scan budget")
        payload = trade_form_payload(SimpleNamespace(
            id=getattr(row, "id", None), lot_url=getattr(row, "lot_url", None),
            source_system=row.source_system, external_id=row.external_id, auction_type=row.auction_type,
            raw_data={TIMING_FORM_RECEIPT: row.form_receipt, "map_auction_dates_refresh": row.date_receipt,
                      **{key: getattr(row, key, None) for key in TYPED_AUCTION_RAW_FIELDS}},
        ), include_auction_end=False)
        counts = totals.setdefault(row.source_system, Counter())
        counts["active"] += 1
        counts["verified" if payload["trade_type_verified"] else "review_required"] += 1
        counts["unknown" if payload["trade_type"] == "UNKNOWN" else "recognized"] += 1
        counts["evidence:" + (payload["trade_type_source"] or "none")] += 1
    return {
        source: {**dict.fromkeys(("active", "verified", "review_required", "unknown", "recognized"), 0), **counts}
        for source, counts in sorted(totals.items())
    }
