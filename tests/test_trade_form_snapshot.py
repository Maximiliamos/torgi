from contextlib import nullcontext
from types import SimpleNamespace

from bankrotai.services import trade_form_snapshot as service


def reset(monkeypatch):
    monkeypatch.setattr(service, "_CACHE", {
        "snapshot": None, "at": 0.0, "next_attempt": 0.0, "running": False, "failed": False
    })


def test_cold_summary_never_scans_or_claims_zero(monkeypatch):
    reset(monkeypatch)
    def forbidden(*args):
        raise AssertionError("synchronous scan")
    monkeypatch.setattr(service, "_read_counts", forbidden)
    source = {"system": {"status": "ok", "reasons": []}, "data_quality": {"prior": 1}}
    got = service.with_trade_form_snapshot(source)
    forms = got["data_quality"]["trade_forms"]
    assert forms["status"] == "not_checked" and forms["quality_status"] == "unknown"
    assert forms["totals"] is None and forms["by_source"] is None and forms["as_of"] is None
    assert got["system"]["status"] == "degraded"
    assert source["system"]["status"] == "ok" and got["data_quality"]["prior"] == 1


def test_checked_snapshot_is_rate_limited_and_stale_on_failure(monkeypatch):
    reset(monkeypatch)
    now = [100.0]
    monkeypatch.setattr(service, "monotonic", lambda: now[0])
    calls = []
    data = {"as_of": "2026-12-31T12:00:00+00:00", "totals": {
        "active": 2, "verified": 1, "review_required": 1, "unknown": 1, "recognized": 1
    }, "by_source": {"example": {}}}
    def scan(factory):
        calls.append(factory)
        if len(calls) > 1:
            raise TimeoutError()
        return data
    monkeypatch.setattr(service, "_read_counts", scan)
    service.refresh_trade_form_snapshot_if_due(None)
    snap = service.trade_form_snapshot()
    assert snap["status"] == "checked" and snap["quality_status"] == "review_required"
    assert snap["totals"]["review_required"] == 1
    assert snap["review_state"] == "unverified_count_not_durable_jobs"
    assert service.with_trade_form_snapshot({"system": {"status": "ok"}})["system"]["status"] == "degraded"
    snap["totals"]["review_required"] = 0
    assert service.trade_form_snapshot()["totals"]["review_required"] == 1
    now[0] += 899
    service.refresh_trade_form_snapshot_if_due(None)
    assert len(calls) == 1
    now[0] += 1
    assert service.trade_form_snapshot()["status"] == "stale"
    assert service.trade_form_snapshot()["quality_status"] == "unknown"
    service.refresh_trade_form_snapshot_if_due(None)
    assert service.trade_form_snapshot()["status"] == "error"
    assert service.trade_form_snapshot()["as_of"] == data["as_of"]
    assert len(calls) == 2
    service.refresh_trade_form_snapshot_if_due(None)
    assert len(calls) == 2


def test_scan_skips_busy_home_and_advisory_lock(monkeypatch):
    reset(monkeypatch)
    commands = []
    class Session:
        lock = False
        busy = True
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        def connection(self, **opts):
            commands.append(opts)
        def execute(self, stmt):
            commands.append(str(stmt))
            return SimpleNamespace(scalar_one=lambda: self.lock)
        def scalar(self, stmt):
            return 1 if self.busy else None
    session = Session()
    def forbidden(*args, **kwargs):
        raise AssertionError("scan when busy")
    monkeypatch.setattr(service, "active_trade_form_counts", forbidden)
    assert service._read_counts(lambda: nullcontext(session)) is None
    session.lock = True
    assert service._read_counts(lambda: nullcontext(session)) is None
    assert "SET TRANSACTION READ ONLY" in commands
    assert "SET LOCAL statement_timeout = '35s'" in commands
    assert len(service.AUDITED_SOURCES) == 22
    assert not {"tbankrot.ru", "fedresurs.ru"}.intersection(service.AUDITED_SOURCES)


def test_count_scan_rejects_exhausted_deadline(monkeypatch):
    from bankrotai.services import trade_form_audit
    class Session:
        def execute(self, statement):
            return [object()]
    monkeypatch.setattr(trade_form_audit, "monotonic", lambda: 101.0)
    import pytest
    with pytest.raises(TimeoutError):
        trade_form_audit.active_trade_form_counts(Session(), deadline_monotonic=100.0)

def test_zero_population_is_not_verified(monkeypatch):
    reset(monkeypatch)
    monkeypatch.setattr(service, "_read_counts", lambda _: {"as_of": "captured",
        "totals": dict.fromkeys(service.COUNT_FIELDS, 0), "by_source": {}})
    service.refresh_trade_form_snapshot_if_due(None)
    assert service.trade_form_snapshot()["quality_status"] == "unknown"
