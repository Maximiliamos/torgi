from types import SimpleNamespace

from bankrotai.services import map_lifecycle_jobs as jobs


def test_archive_expiry_marks_the_map_dirty_without_waiting_for_new_geo(monkeypatch):
    events = []
    class Client:
        def close(self): events.append("closed")
    monkeypatch.setattr(jobs, "NationwideIngestionService", lambda _: SimpleNamespace(_expire_elapsed_auctions=lambda: 3))
    monkeypatch.setattr(jobs.Redis, "from_url", lambda *a, **k: Client())
    result = jobs.expire_ended_lots_and_mark_map(None, settings=SimpleNamespace(redis_url="redis://test"),
                                               mark_dirty=lambda _: events.append("dirty"))
    assert result == {"archived": 3}
    assert events == ["dirty", "closed"]


def test_unchanged_lifecycle_does_not_schedule_repeated_map_rebuilds(monkeypatch):
    monkeypatch.setattr(jobs, "NationwideIngestionService", lambda _: SimpleNamespace(_expire_elapsed_auctions=lambda: 0))
    def unexpected(_): raise AssertionError("unchanged lifecycle")
    assert jobs.expire_ended_lots_and_mark_map(None, settings=None, mark_dirty=unexpected) == {"archived": 0}


def test_expiry_contention_after_committed_batch_preserves_count_and_dirty(monkeypatch):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from bankrotai.db import Base, CanonicalLot, SourceLot
    from bankrotai.services import auction_expiry, ingestion
    from bankrotai.services.map_page_write import MapPromotionBusy

    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as session:
        for number in range(2):
            canonical = CanonicalLot(canonical_key=f"expiry-{number}", title="lot", category="land")
            session.add(canonical)
            session.flush()
            session.add(SourceLot(canonical_lot_id=canonical.id, source_system="test-source",
                                  external_id=f"expiry-{number}", source_status="closed",
                                  title="lot", category="land"))
        session.commit()
    monkeypatch.setattr(ingestion, "EXPIRY_SCAN_BATCH_SIZE", 1)
    calls = []
    def gate(_):
        calls.append(1)
        # Timed expiry first finds nothing; first explicit closed batch commits.
        if len(calls) == 3:
            raise MapPromotionBusy("busy")
    monkeypatch.setattr(auction_expiry, "require_map_write_admission", gate)
    events = []
    monkeypatch.setattr(jobs.Redis, "from_url", lambda *a, **k: SimpleNamespace(close=lambda: events.append("closed")))
    result = jobs.expire_ended_lots_and_mark_map(factory, settings=SimpleNamespace(redis_url="redis://test"),
                                               mark_dirty=lambda _: events.append("dirty"))
    assert result == {"archived": 1, "status": "deferred", "reason": "map_publication", "resume": "celery-beat"}
    assert calls == [1, 1, 1] and events == ["dirty", "closed"]
    with factory() as session:
        rows = session.scalars(select(SourceLot).order_by(SourceLot.id)).all()
        assert [(row.source_status, row.is_active, row.is_archived) for row in rows] == [
            ("expired", False, True), ("closed", True, False)]
    # Subsequent idle beat does the remaining real work.
    monkeypatch.setattr(auction_expiry, "require_map_write_admission", lambda _: None)
    assert jobs.expire_ended_lots_and_mark_map(factory, settings=SimpleNamespace(redis_url="redis://test"),
                                              mark_dirty=lambda _: events.append("dirty")) == {"archived": 1}


def test_expiry_initial_busy_does_not_mark_dirty(monkeypatch):
    from bankrotai.services.auction_expiry import AuctionExpiryDeferred
    def busy():
        raise AuctionExpiryDeferred(0)
    monkeypatch.setattr(jobs, "NationwideIngestionService", lambda _: SimpleNamespace(_expire_elapsed_auctions=busy))
    def unexpected(_):
        raise AssertionError("no writes committed")
    assert jobs.expire_ended_lots_and_mark_map(None, settings=None, mark_dirty=unexpected) == {
        "archived": 0, "status": "deferred", "reason": "map_publication", "resume": "celery-beat"}
