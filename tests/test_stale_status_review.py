from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import select, text

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services.map_auction_dates import _template, candidates
from bankrotai.services.publication_closure import apply_observed_closure
from bankrotai.services.stale_status_review import (
    RECEIPT, plan_stale_status_reviews, read_status_review, record_status_review, status_needs_recheck, status_observation, status_review_indicator,
)
from test_gis_batch_persistence import make_lot, sessions


def seeded(*, source="bidexpert.ru", size=3):
    factory = sessions()
    with factory() as db:
        for i in range(size):
            eid = f"torgi-russia:{7000000 + i}" if source == "torgi-russia.ru" else f"case-{i}"
            persist_lot(db, make_lot(eid, source))
        rows = list(db.scalars(select(SourceLot).order_by(SourceLot.id)))
        pids = [r.processed_lot_id for r in rows]
        db.commit()
    return factory, pids


def write_clocks(rows, *, pending=False):
    now = datetime.now(timezone.utc)
    for i, row in enumerate(rows):
        row.application_start_at = datetime(2000, 1, 1)
        row.application_deadline = datetime(2000, 2, 1)
        row.auction_at = (datetime(2099, 3, 1) if i == 0 and pending else None)
    return now


def test_readonly_queue_schedules_stale_period_and_never_closes_on_elapsed_clock():
    factory, pids = seeded()
    with factory() as db:
        rows = list(db.scalars(select(SourceLot).order_by(SourceLot.id)))
        now = write_clocks(rows, pending=True)
        db.commit()
        db.execute(text("PRAGMA query_only=ON"))
        first = plan_stale_status_reviews(db, scan_limit=3, limit=1, now=now)
        second = plan_stale_status_reviews(db, scan_limit=3, limit=1, after=first["next_after"], now=now)
        assert first["database_writes"] == 0 and first["review_only"] is True
        assert [i["processed_lot_id"] for i in first["items"]] == [pids[1]]
        assert [i["processed_lot_id"] for i in second["items"]] == [pids[2]]
        assert second["next_after"] is None
        assert all(db.get(ProcessedLot, pid).auction_status == "active" for pid in pids)
        assert all(not db.get(ProcessedLot, pid).is_archived for pid in pids)
        db.rollback()
        db.execute(text("PRAGMA query_only=OFF"))
        db.rollback()


def test_exact_errors_and_unknown_are_separate_from_terminal_and_have_a_cooldown():
    factory, pids = seeded(size=2)
    with factory() as db:
        rows = list(db.scalars(select(SourceLot).order_by(SourceLot.id)))
        now = write_clocks(rows)
        record_status_review(rows[0], fetched_at=now, outcome="source_access_error")
        observed = _template(rows[1])
        observed.auction_status = "expired"
        record_status_review(rows[1], fetched_at=now, outcome="unknown", detail=observed)
        db.commit()
        same = plan_stale_status_reviews(db, now=now, scan_limit=2, limit=2)["items"]
        assert [(r["last_outcome"], r["due"]) for r in same] == [("source_access_error", False), ("unknown", False)]
        after = plan_stale_status_reviews(db, now=now + timedelta(hours=13), scan_limit=2, limit=2)["items"]
        assert all(r["due"] for r in after)
        assert all(db.get(ProcessedLot, pid).auction_status == "active" for pid in pids)


def test_exact_receipt_is_invalid_after_url_change_or_content_tampering():
    factory, _ = seeded(size=1)
    with factory() as db:
        row = db.scalar(select(SourceLot))
        now = datetime.now(timezone.utc)
        record_status_review(row, fetched_at=now, outcome="source_access_error")
        original = row.raw_data[RECEIPT].copy()
        row.raw_data = {RECEIPT: {**original, "outcome": "terminal"}}
        assert read_status_review(row, now) == ("not_checked", None)
        row.raw_data = {RECEIPT: original}
        row.source_url = "https://example.test/repeat"
        assert read_status_review(row, now) == ("not_checked", None)


def test_expired_inexact_status_and_torgi_inherited_labels_cannot_close():
    factory, pids = seeded(source="torgi-russia.ru", size=1)
    with factory() as db:
        row = db.scalar(select(SourceLot))
        detail = _template(row)
        assert detail.auction_status == "unknown"
        for status in ("expired", "closed"):
            detail.auction_status = status
            assert status_observation(detail) == "unknown"
            assert not apply_observed_closure(db, source_id=row.id, detail=detail,
                                              fetched_at=datetime.now(timezone.utc), run_id="review")
        assert not db.get(ProcessedLot, pids[0]).is_archived


def test_explicit_exact_terminal_observation_closes_lot_without_removing_history():
    factory, pids = seeded(source="torgi-russia.ru", size=1)
    with factory() as db:
        row = db.scalar(select(SourceLot))
        detail = _template(row)
        detail.auction_status = "closed"
        detail.raw_data = {"auction_status": "closed", "detail_identity_verified": True,
                           "detail_external_id": detail.external_id}
        now = datetime.now(timezone.utc)
        assert status_observation(detail) == "terminal"
        assert apply_observed_closure(db, source_id=row.id, detail=detail, fetched_at=now, run_id="review")
        record_status_review(row, fetched_at=now, outcome="terminal", detail=detail, run_id="review")
        assert read_status_review(row, now)[0] == "terminal"
        assert db.get(ProcessedLot, pids[0]).is_archived
        assert "verified_source_fields" in row.raw_data
        db.rollback()


def test_scope_is_exact_publication_and_stale_lane_retains_existing_gap_priority():
    factory, pids = seeded()
    with factory() as db:
        rows = list(db.scalars(select(SourceLot).order_by(SourceLot.id)))
        now = write_clocks(rows, pending=True)
        rows[1].auction_at = datetime(2000, 3, 1)
        rows[2].application_start_at = rows[2].application_deadline = None
        assert candidates(db, pids, "bidexpert.ru", now=now, include_complete=True) == [
            rows[2].id, rows[1].id, rows[0].id]
        # An exact source key mismatch never produces a queue candidate.
        rows[1].external_id = "other-procedure"
        db.flush()
        data = plan_stale_status_reviews(db, now=now, scan_limit=3, limit=3)
        assert data["items"] == []


def test_unparseable_receipt_and_future_evidence_do_not_mask_a_due_candidate():
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(source_system="bidexpert.ru", external_id="test", id=1, processed_lot_id=2,
                          source_url="https://example.test/test", lot_url=None, raw_data={})
    record_status_review(row, fetched_at=now + timedelta(minutes=3), outcome="source_access_error")
    assert read_status_review(row, now) == ("not_checked", None)


def test_stale_map_status_indicator_requires_recent_exact_open_observation():
    factory, _ = seeded(size=1)
    with factory() as db:
        row = db.scalar(select(SourceLot))
        now = write_clocks([row])
        assert status_needs_recheck(row, now=now)
        record_status_review(row, fetched_at=now, outcome="source_access_error")
        assert status_review_indicator(row, now=now)["state"] == "source_access_error"
        detail = _template(row)
        detail.auction_status = "active"
        checked = now + timedelta(seconds=1)
        record_status_review(row, fetched_at=checked, outcome="open", detail=detail)
        assert not status_needs_recheck(row, now=checked)
        assert status_needs_recheck(row, now=checked + timedelta(hours=13))
        row.auction_at = datetime(2099, 1, 1)
        assert not status_needs_recheck(row, now=checked + timedelta(hours=13))


def test_existing_refresh_worker_certifies_explicit_terminal_but_records_403_as_operational():
    import asyncio

    from bankrotai.services.map_auction_dates import MapAuctionDateRefresh, date_refresh_specs
    from test_map_auction_dates import FreshDetails, mapped

    for refused in (False, True):
        factory = sessions()
        lot_id, = mapped(factory, count=1)
        connector = FreshDetails(refuse=refused)
        service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector,
                                        interval=0, refresh_closures=True)
        run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
        result = asyncio.run(service.run(run, date_refresh_specs(factory)))
        assert len(connector.calls) == 1
        with factory() as db:
            row = db.scalar(select(SourceLot))
            outcome, checked = read_status_review(row, datetime.now(timezone.utc))
            assert checked is not None
            assert outcome == ("source_access_error" if refused else "terminal")
            assert db.get(ProcessedLot, lot_id).is_archived is not refused
            assert result["closed_publications"] == int(not refused)


def test_gis_exact_native_canceled_and_succeeded_are_distinct_and_terminal_even_before_dates():
    factory, _ = seeded(source="torgi.gov.ru", size=2)
    with factory() as db:
        rows = db.scalars(select(SourceLot).order_by(SourceLot.id)).all()
        for row, code in zip(rows, ("CANCELED", "SUCCEED"), strict=True):
            detail = _template(row)
            detail.application_deadline = datetime(2099, 1, 1)
            detail.auction_status = "closed"
            detail.raw_data = {"source":"torgi_gov_detail_json", "raw":{"lotStatus":code}}
            now = datetime.now(timezone.utc)
            assert status_observation(detail) == "terminal"
            assert apply_observed_closure(db, source_id=row.id, detail=detail, fetched_at=now, run_id="review")
            record_status_review(row, fetched_at=now, outcome="terminal", detail=detail)
            assert row.raw_data[RECEIPT]["provider_status_code"] == code
        detail.raw_data = {"source":"torgi_gov_json", "raw":{"lotStatus":"CANCELED"}}
        assert status_observation(detail) == "unknown"


def test_shallow_catalogue_refresh_keeps_exact_status_receipt_bound_to_one_url():
    from bankrotai.services.source_verification_metadata import preserve_verification_metadata

    factory, _ = seeded(size=1)
    with factory() as db:
        row = db.scalar(select(SourceLot))
        now = write_clocks([row])
        record_status_review(row, fetched_at=now, outcome="source_access_error", run_id="exact-check")
        row.raw_data = preserve_verification_metadata({"source": "catalogue"}, row.raw_data)
        assert status_review_indicator(row, now=now)["state"] == "source_access_error"
        row.source_url += "#other-lot"
        assert status_review_indicator(row, now=now)["state"] == "needs_review"
