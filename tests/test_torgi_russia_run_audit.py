from collections import Counter
from datetime import datetime
from pathlib import Path
import runpy

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, LotSyncRun, LotSyncSourceRun, SourceLot

AUDIT = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "torgi-russia-runs-readonly.py"))
SOURCE = "torgi-russia.ru"


def test_checks_distinguish_structural_gap_conflict_and_public_offer():
    row = SourceLot(
        source_system=SOURCE, external_id="torgi-russia:30", category="apartment",
        region_code="76", address="Вологодская область, г. Вологда",
        cadastral_number="76:23:010101:1", auction_type="Публичное предложение",
        application_deadline=datetime(2026, 12, 20, 10),
        raw_data={"detail_external_id": "torgi-russia:30", "detail_identity_verified": True,
                  "detail_enrichment_version": 8, "application_deadline": "2026-12-20T10:00:00"},
    )
    counts = Counter()
    AUDIT["count_fields"](counts, row)
    assert counts["auction_at_not_applicable"] == 1
    assert counts["missing_auction_at_known_auction"] == 0
    assert counts["missing_any_applicable_date"] == 1
    assert counts["address_region_disagrees_with_record"] == 1
    assert counts["cadastral_region_disagrees_with_address"] == 1
    assert counts["malformed_stored_cadastral_number"] == 0


def test_report_only_uses_retained_rows_and_runs_read_only():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for index, trigger in ((1, "scheduled"), (2, "scheduled"), (3, "auction_dates")):
            key = f"run-{index}"
            session.add(LotSyncRun(id=key, status="success", trigger_type=trigger))
            session.add(LotSyncSourceRun(
                sync_run_id=key, source_system=SOURCE, status="success",
                finished_at=datetime(2026, 12, index), pages_scanned=4, items_seen=1,
            ))
        asset = CanonicalLot(canonical_key="audit", title="Дом", category="house")
        session.add(asset)
        session.flush()
        session.add(SourceLot(
            canonical_lot_id=asset.id, source_system=SOURCE, external_id="torgi-russia:4",
            last_sync_run_id="run-2", cadastral_number="invalid", raw_data={},
        ))
        session.commit()
        session.execute(text("PRAGMA query_only = ON"))
        report = AUDIT["build_report"](session, runs=3)
        new, old = report["runs"]
        assert new["metrics"]["malformed_stored_cadastral_number"] == 1
        assert new["metrics"]["missing_address"] == 1
        assert old["metrics"]["retained_rows"] == 0 and old["items_seen_by_run"] == 1
        assert report["database_writes"] == report["provider_requests"] == 0
