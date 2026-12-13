from sqlalchemy import select

from bankrotai.db import GeoFailure, LotSyncRun, LotSyncSourceRun, ProcessedLot, SourceLot, utc_now
from bankrotai.logic import persist_lot
from bankrotai.services.sales_quality import sales_quality
from test_gis_batch_persistence import make_lot, sessions


def test_sales_count_only_active_and_classify_missing_coordinates():
    with sessions()() as session:
        persist_lot(session, make_lot("sale"))
        session.flush()
        lot = session.scalar(select(ProcessedLot))
        source = session.scalar(select(SourceLot))
        source.auction_type = "Аукцион"
        session.add(GeoFailure(lot_id=lot.id, status="network_wait", error_message="offline"))
        session.flush()
        items = {item["source"]: item for item in sales_quality(session)["items"]}
        assert not {"fedresurs.ru", "tbankrot.ru"} & items.keys()
        counts = items["torgi.gov.ru"]["counts"]
        assert counts["active"] == counts["geo_missing"] == counts["geo_network"] == 1
        assert counts["auction_missing"] == 1
        assert counts["geo_pending"] == counts["price_missing"] == 0
        source.source_status = "Торги завершены"
        session.flush()
        assert sum(item["counts"]["active"] for item in sales_quality(session)["items"]) == 0


def test_last_complete_is_independent_of_current_progress():
    with sessions()() as session:
        now = utc_now()
        for key, status in (("old", "success"), ("recent", "running")):
            session.add(LotSyncRun(id=key, trigger_type="scheduled_incr", status=status))
            session.flush()
            session.add(LotSyncSourceRun(sync_run_id=key, source_system="bidexpert.ru", status=status,
                                         complete_source_run=key == "old", finished_at=now if key == "old" else None,
                                         items_inserted=7 if key == "recent" else 10))
        session.flush()
        row = next(r for r in sales_quality(session)["items"] if r["source"] == "bidexpert.ru")
        assert row["last_complete"] == now
        assert row["added"] == 7
        assert row["status"] == "running"
