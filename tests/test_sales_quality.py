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
        assert not row["complete"]
        assert row["added"] == 7
        assert row["status"] == "running"


def test_success_does_not_imply_full_catalogue():
    with sessions()() as session:
        session.add(LotSyncRun(id="nation", trigger_type="scheduled_incr", status="success"))
        session.flush()
        for source, full, quarantined in (("torgi.gov.ru", True, 0), ("torgi-russia.ru", False, 0),
                                         ("bidexpert.ru", True, 1)):
            session.add(LotSyncSourceRun(sync_run_id="nation", source_system=source, status="success",
                                         complete_source_run=full, checkpoint_json={
                                             "items_rejected": 42, "quarantined_records": quarantined}))
        session.flush()
        items = {r["source"]: r for r in sales_quality(session)["items"]}
        assert items["torgi.gov.ru"]["complete"]
        assert items["torgi.gov.ru"]["rejected"] == 42
        assert not items["torgi-russia.ru"]["complete"]
        assert not items["bidexpert.ru"]["complete"]
        assert items["bidexpert.ru"]["quarantined"] == 1


def test_scan_proof_does_not_authorize_reconciliation():
    from types import SimpleNamespace
    from bankrotai.services.sales_quality import catalogue_scanned

    row = SimpleNamespace(status="success", items_failed=0, quarantined=0, phase="complete",
                          complete_source_run=False, pages_scanned=1239, reached=None, cursor=None,
                          has_cursor=True, current=86, total=86, source_system="torgi-russia.ru")
    assert catalogue_scanned(row)
    assert not row.complete_source_run
    for changes in ({"current": 85}, {"cursor": "next"}, {"reached": False}, {"has_cursor": False},
                    {"status": "partial"}, {"items_failed": 1}, {"quarantined": 1},
                    {"source_system": "other"}, {"phase": "scanning"}, {"pages_scanned": 0}):
        assert not catalogue_scanned(SimpleNamespace(**{**vars(row), **changes}))
    row.source_system = "other"
    row.reached = True
    assert catalogue_scanned(row)
    assert not row.complete_source_run

def test_quality_attributes_recheck_only_to_matching_publication():
    with sessions()() as session:
        persist_lot(session, make_lot("sale"))
        session.flush()
        source = session.scalar(select(SourceLot))
        receipt = {"source_system": source.source_system, "external_id": source.external_id,
                   "outcome": "completed", "conflicting_date_fields": ["auction_at"],
                   "unobserved_date_fields": ["application_start_at"]}
        for key, expected in ((source.external_id, 1), ("wrong-publication", 0)):
            source.raw_data = {**source.raw_data, "map_auction_dates_refresh": {**receipt, "external_id": key}}
            session.flush()
            counts = next(item["counts"] for item in sales_quality(session)["items"]
                          if item["source"] == "torgi.gov.ru")
            assert counts["date_conflict"] == counts["date_unobserved"] == expected


def test_catalogue_progress_per_source_survives_card_checks_and_unrelated_runs():
    from datetime import timedelta

    with sessions()() as session:
        now = utc_now()
        for i, trigger in enumerate(("manual_full", "scheduled_retry", "auction_dates", "manual_source_full")):
            session.add(LotSyncRun(id=str(i), trigger_type=trigger, status="failed",
                                   created_at=now + timedelta(seconds=i),
                                   checkpoint_json={"preflight": {"failed_sources": ["m-ets.ru"]}} if i == 3 else {}))
            session.flush()
            for source in (["bidexpert.ru", "m-ets.ru", "vertrades.ru"] if i == 0 else
                           ["bidexpert.ru"] if i < 3 else []):
                session.add(LotSyncSourceRun(sync_run_id=str(i), source_system=source,
                                             status="running" if i == 1 else "success",
                                             complete_source_run=True, finished_at=now))
            session.flush()
        rows = {r["source"]: r for r in sales_quality(session)["items"]}
        assert rows["bidexpert.ru"]["status"] == "interrupted"
        assert rows["bidexpert.ru"]["trigger"] == "scheduled_retry"
        assert rows["bidexpert.ru"]["last_complete"] == now
        assert rows["m-ets.ru"]["status"] == "preflight_failed"
        assert rows["m-ets.ru"]["seen"] is None
        assert rows["vertrades.ru"]["trigger"] == "manual_full"
        assert rows["vertrades.ru"]["run_at"] == now


def test_deferred_check_is_not_a_provider_failure():
    from types import SimpleNamespace

    from bankrotai.services.reliability import _current_error, _source_status

    state = SimpleNamespace(status="failed", last_failure_at=utc_now(), last_success_at=None,
                            last_error="Provider circuit cooldown; date refresh deferred")
    assert _current_error(state) is None
    assert _source_status(state) == "degraded"
    assert _source_status(state, paused=True) == "paused"
    state.last_error = "Invalid lot status"
    assert _source_status(state) == "failed"


def test_previous_run_not_presented_as_live_failure():
    from datetime import timedelta

    with sessions()() as session:
        now = utc_now()
        session.add(LotSyncRun(id="old", trigger_type="manual_full", status="failed",
                               created_at=now - timedelta(hours=4)))
        session.flush()
        session.add(LotSyncSourceRun(sync_run_id="old", source_system="bidexpert.ru",
                                     status="failed", items_seen=900))
        session.add(LotSyncRun(id="new", trigger_type="scheduled_incr", status="running",
                               created_at=now, checkpoint_json={"preflight": {
                                   "required_sources": ["bidexpert.ru", "m-ets.ru"],
                                   "failed_sources": ["m-ets.ru"]}}))
        session.flush()
        rows = {r["source"]: r for r in sales_quality(session)["items"]}
        assert rows["bidexpert.ru"]["status"] == "queued"
        assert rows["bidexpert.ru"]["seen"] is None
        assert rows["bidexpert.ru"]["run_at"] == now
        assert rows["m-ets.ru"]["status"] == "preflight_failed"


def test_sales_snapshot_survives_restart_and_failed_refresh(monkeypatch):
    import json
    from types import SimpleNamespace
    import bankrotai.services.sales_quality as sales

    data = {"as_of": utc_now().isoformat(), "completed": sales.time.time(),
            "counts": sales.count_sales([])}
    data["counts"]["bidexpert.ru"]["active"] = 432
    cache = SimpleNamespace(get=lambda key: json.dumps(data))
    monkeypatch.setattr(sales, "_store", lambda: (cache, "test"))
    for name in ("_snapshot", "_refreshing", "_failed", "_next_refresh"):
        monkeypatch.setattr(sales, name, None)
    monkeypatch.setattr(sales, "SessionLocal", lambda: (_ for _ in ()).throw(RuntimeError("offline")))
    sales._refresh()
    assert sales._snapshot == data and not sales._failed
    data["completed"] -= 600
    sales._refresh()
    assert sales._failed and sales._snapshot["counts"]["bidexpert.ru"]["active"] == 432
    assert sales._snapshot["as_of"] == data["as_of"]
    del data["counts"]["bidexpert.ru"]
    assert sales._cached_snapshot(cache, "test") is None


def test_bidexpert_notice_zero_remains_in_total_but_is_not_an_unchecked_price():
    with sessions()() as session:
        persist_lot(session, make_lot("bidexpert:123", "bidexpert.ru"))
        session.flush()
        source = session.scalar(select(SourceLot))
        session.scalar(select(ProcessedLot)).start_price = None
        source.start_price = None
        source.auction_type = "Сообщение о предоставлении (реализации)"
        receipt = {"source_system": source.source_system, "external_id": source.external_id,
                   "outcome": "completed", "initial_price_state": "zero"}
        for verified in (False, True):
            source.raw_data = {"map_auction_dates_refresh": {**receipt, "bidexpert_facts_checked": verified}}
            session.flush()
            counts = next(i["counts"] for i in sales_quality(session)["items"] if i["source"] == "bidexpert.ru")
            assert counts["price_missing"] == 1
            assert counts["notice_zero"] == int(verified)
            assert counts["price_unchecked"] == int(not verified)
