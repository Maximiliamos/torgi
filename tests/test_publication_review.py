from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.services.map_lifecycle import active_map_condition
from bankrotai.business_time import to_moscow_datetime
from test_map_auction_dates import mapped, sessions


def test_reversible_primary_review_holds():
    factory = sessions()
    mapped(factory, count=6)
    now = to_moscow_datetime(datetime.now(timezone.utc))
    with factory() as db:
        rows = list(db.scalars(select(SourceLot).order_by(SourceLot.id)))
        for row in rows:
            row.source_status = "active"
            row.application_deadline = now - timedelta(days=4)
            row.auction_at = now - timedelta(days=2)
            row.auction_type = "OpenAuction"
            row.raw_data = {}
        rows[0].auction_type = "Публичное предложение"
        rows[0].auction_at = None
        rows[2].auction_at = now + timedelta(days=2)
        rows[3].auction_at = now.replace(hour=0, minute=0)
        rows[4].next_price_reduction_at = now + timedelta(days=5)
        rows[5].raw_data = {"auction_end_at": (now + timedelta(days=1)).isoformat()}
        db.flush()
        def included():
            return set(db.scalars(select(ProcessedLot.id).where(active_map_condition())))
        assert included() == {r.processed_lot_id for r in rows[2:]}
        rows[0].application_deadline = now + timedelta(days=3)
        db.flush()
        assert rows[0].processed_lot_id in included()
        assert all(r.is_active and not r.is_archived for r in rows)
