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
