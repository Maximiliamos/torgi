from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from bankrotai.db import Base, GeoFailure, ProcessedLot
from bankrotai.geo import CadastralObjectResult
from bankrotai.services import geo_backfill, geo_circuit_wait, geo_resilience


def _lot(external):
    return ProcessedLot(external_id=external, source="test", source_system="test",
                        title="land", description="", category="land", address="test 12",
                        auction_status="active", geo_input_hash=external)


def _trace(provider, deadline):
    return {"source": provider, "provider": provider, "reason": "circuit_open",
            "operational": True, "valid": False, "retry_at": deadline}


def _epoch(now):
    return now.replace(tzinfo=timezone.utc).timestamp()


def test_circuit_skip_preserves_attempt_count_and_uses_earliest_provider_reopen(monkeypatch):
    now = datetime(2026, 12, 31, 19)
    monkeypatch.setattr(geo_backfill, "utc_now", lambda: now)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as session:
        lot = _lot("one")
        session.add(lot)
        session.flush()
        session.add(GeoFailure(lot_id=lot.id, status="network_wait", attempt_count=3,
            last_failed_at=now - timedelta(minutes=10), next_retry_at=now,
            error_message='{"meta":{"operational_attempt_count":2}}'))
        session.flush()
        result = CadastralObjectResult(query="x", source="geocoding_chain", error="degraded",
                    attempts=[{"source": "address_geocoder", "reason": "no_coordinates", "valid": False},
                              {"source": "address_geocoder_alt", "reason": "low_confidence", "valid": False},
                              _trace("nspd", _epoch(now) + 240), _trace("photon", _epoch(now) + 120)])
        geo_backfill._record_classified_failure(session, lot.id, result, input_hash="one")
        row = session.scalar(select(GeoFailure))
        assert row.status == "network_wait" and row.attempt_count == 3
        assert row.next_retry_at == now + timedelta(seconds=120)
        assert json.loads(row.error_message)["meta"] == {
            "operational_attempt_count": 2, "circuit_only": True,
            "circuit_providers": ["nspd", "photon"], "input_hash": "one"}
        # A real retry with another provider still follows the actual failure budget.
        result.attempts.append({"source": "photon", "reason": "read_timeout", "operational": True})
        geo_backfill._record_classified_failure(session, lot.id, result, input_hash="one")
        assert json.loads(row.error_message)["meta"] == {"operational_attempt_count": 3}
        assert row.next_retry_at == now + timedelta(seconds=300)


def test_only_same_generation_all_open_deferred_then_runnable_on_earliest_close(monkeypatch):
    now = datetime(2026, 12, 31, 19)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as session:
        lots = [_lot(str(n)) for n in range(5)]
        session.add_all(lots)
        session.flush()
        providers = [["nspd", "photon"], ["nspd"], ["nspd"], ["photon"], ["nspd"]]
        for i, lot in enumerate(lots):
            meta = {"operational_attempt_count": 4, "circuit_only": i != 4,
                    "circuit_providers": providers[i], "input_hash": "changed" if i == 2 else str(i)}
            session.add(GeoFailure(lot_id=lot.id, status="network_wait", attempt_count=2,
                last_failed_at=now - timedelta(minutes=10), next_retry_at=now,
                error_message=json.dumps({"meta": meta}, separators=(",", ":"))))
        session.commit()

    # Only one provider still open: the mixed provider route is not blocked.
    calls = []
    def deadline(provider, external):
        calls.append((provider, external))
        return _epoch(now) + 240 if provider == "nspd" else None
    monkeypatch.setattr(geo_circuit_wait, "provider_circuit_deadline", deadline)
    assert geo_circuit_wait.defer_due_circuit_waits(factory, now, 10) == 1
    with factory() as session:
        rows = session.scalars(select(GeoFailure).order_by(GeoFailure.lot_id)).all()
        assert [r.next_retry_at for r in rows] == [now, now + timedelta(seconds=240), now, now, now]
        assert all(r.status == "network_wait" and r.attempt_count == 2 for r in rows)
        assert all(r.last_failed_at == now - timedelta(minutes=10) for r in rows)
    assert sorted(calls) == [("nspd", True), ("photon", False)]
    monkeypatch.setattr(geo_circuit_wait, "provider_circuit_deadline", lambda *a, **k: None)
    later = now + timedelta(seconds=240)
    assert geo_circuit_wait.defer_due_circuit_waits(factory, later, 10) == 0
    with factory() as session:
        assert session.scalar(select(GeoFailure.next_retry_at).where(GeoFailure.lot_id == 2)) == later


def test_require_provider_denied_has_exact_deadline_and_local_provider_not_globally_blocked(monkeypatch):
    now = 1000
    monkeypatch.setattr(geo_resilience.time, "time", lambda: now)
    monkeypatch.setattr(geo_resilience, "provider_health",
                        lambda name: geo_resilience.ProviderHealth(provider=name, circuit_open_until=1100 if name == "nspd" else None))
    monkeypatch.setattr(geo_resilience, "_load_json", lambda key: {"circuit_open_until": 1200})
    import pytest
    with pytest.raises(geo_resilience.GeoProviderUnavailable) as caught:
        geo_resilience.require_provider("nspd", external=True)
    assert caught.value.retry_at == 1200 and caught.value.category == "circuit_open"
    geo_resilience.require_provider("photon", external=False)


def test_scheduled_batch_defers_same_input_and_services_other_lots_then_reopens(monkeypatch):
    from sqlalchemy.pool import StaticPool
    now = datetime(2026, 12, 31, 19)
    clock = [now]
    monkeypatch.setattr(geo_backfill, "utc_now", lambda: clock[0])
    monkeypatch.setattr(geo_backfill, "network_health_snapshot", lambda: {})
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as session:
        waiting, fresh = _lot("waiting"), _lot("fresh")
        waiting.address, fresh.address = "old 12", "new 24"
        session.add_all([waiting, fresh])
        session.flush()
        waiting.geo_input_hash = geo_backfill.geo_input_hash(waiting)
        waiting_id, fresh_id = waiting.id, fresh.id
        session.add(GeoFailure(lot_id=waiting_id, status="network_wait", attempt_count=1,
            last_failed_at=now - timedelta(minutes=2), next_retry_at=now,
            error_message=json.dumps({"meta": {"operational_attempt_count": 3, "circuit_only": True,
                "circuit_providers": ["nspdmps_tooltips"], "input_hash": waiting.geo_input_hash}},
                separators=(",", ":"))))
        session.commit()

    monkeypatch.setattr(geo_circuit_wait, "provider_circuit_deadline",
        lambda *a, **k: _epoch(now) + 180 if clock[0] < now + timedelta(seconds=180) else None)
    monkeypatch.setattr(geo_backfill, "resolve_with_locality", lambda resolver, item: CadastralObjectResult(
        query=item.address, lat=57.6261, lon=39.8845, source="fixture", confidence="high"))
    first = geo_backfill.geocode_pending_lots(factory, limit=10, refresh_strategy=False)
    assert first["network_circuit_deferred"] == 1
    assert first["geocoded_lot_ids"] == {"fixture": [fresh_id]}
    with factory() as session:
        row = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == waiting_id))
        assert row.status == "network_wait" and row.attempt_count == 1
        assert row.next_retry_at == now + timedelta(seconds=180)
        assert geo_backfill.geocoding_progress(session)["network_wait"] == 1
    clock[0] = now + timedelta(seconds=180)
    second = geo_backfill.geocode_pending_lots(factory, limit=10, refresh_strategy=False)
    assert second["network_circuit_deferred"] == 0
    assert second["geocoded_lot_ids"] == {"fixture": [waiting_id]}
