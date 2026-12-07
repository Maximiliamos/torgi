"""The production audit reports unique published lots, not journal attempts."""
from datetime import datetime, timezone
from pathlib import Path
import runpy

from sqlalchemy import select

from bankrotai.db import AppSetting, LotSyncRun, LotSyncSourceRun, SourceLot
from test_gis_batch_persistence import sessions
from test_map_auction_dates import mapped

AUDIT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/p16-readonly-baseline.py"))


def test_audit_distinguishes_public_offer_missing_and_attempt_counts():
    factory = sessions()
    ids = mapped(factory, count=2)
    now = datetime.now(timezone.utc)
    with factory() as session:
        rows = list(session.scalars(select(SourceLot).order_by(SourceLot.id)))
        rows[0].application_start_at = datetime(2026, 12, 1, 12)
        rows[0].application_deadline = datetime(2026, 12, 20, 18)
        rows[0].auction_type = "Публичное предложение"
        rows[1].raw_data = {"map_auction_dates_refresh": {
            "version": 1, "source_system": rows[1].source_system,
            "external_id": rows[1].external_id, "checked_at_utc": now.isoformat(),
            "status": "error", "category": "access_limited",
        }}
        session.add(AppSetting(key="source_paused:bidexpert.ru", value="true"))
        for i in range(2):
            run = LotSyncRun(id=f"date-test-{i}", trigger_type="auction_dates",
                             status="completed", created_at=now.replace(tzinfo=None))
            session.add(run)
            session.flush()
            session.add(LotSyncSourceRun(sync_run_id=run.id, source_system="bidexpert.ru",
                                         items_seen=2, items_updated=1))
        session.commit()
        report = AUDIT["build_date_report"](session, now=now)
        assert report["unique_z12_lot_ids"] == len(ids)
        assert report["totals"]["missing_deadline_or_auction"] == 2
        assert report["totals"]["public_offer_period_without_auction"] == 1
        assert report["totals"]["refresh_error_receipt"] == 1
        assert report["totals"]["candidate_missing_dates_not_recently_checked"] == 0
        assert report["totals"]["applicable_timing_complete"] == 1
        assert report["totals"]["unresolved_applicable_timing"] == 1
        assert report["source_gates"]["bidexpert.ru"]["manual_pause"] is True
        assert report["journal_attempt_counts_by_source"]["bidexpert.ru"]["items_seen"] == 4
        assert "bidexpert.ru" in report["paused_sources_utc"]
        assert not session.dirty and not session.new and not session.deleted
