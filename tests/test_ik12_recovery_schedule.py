"""Offline recovery-only cooldown and circuit accounting regression."""
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bankrotai.core import utc_now
from bankrotai.db import AppSetting, Base, GeoFailure, ProcessedLot, LotGeoSnapshot
from bankrotai.geo import CadastralObjectResult
from bankrotai.services import geo_backfill as gb, ik12_recovery as recovery
from bankrotai.services.geo_resilience import GeoProviderUnavailable


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    state = {"now": 1798770000.0, "deadline": None, "actual_success": None, "calls": []}
    monkeypatch.setattr(recovery, "_clock", lambda: state["now"])
    monkeypatch.setattr(recovery, "provider_circuit_deadline", lambda *_a, **_k: state["deadline"])
    monkeypatch.setattr(recovery, "provider_health", lambda provider: SimpleNamespace(last_success_at=state["actual_success"]) if provider == "ik12" else pytest.fail("probe cannot release recovery"))
    def provider(number):
        state["calls"].append(number)
        raise GeoProviderUnavailable("ik12", "read_timeout", "sensitive URL never persisted")
    monkeypatch.setattr(gb.IK12_GEOCODER, "search_by_cadastral_number", provider)
    yield engine, state
    engine.dispose()


def add_lot(engine, n=1, *, status="deferred_no_match"):
    with Session(engine) as s:
        p = ProcessedLot(source_system="synthetic", external_id=f"private-external-{n}", source="test",
            title="Участок", description="private description", category="land", region_code="76",
            region_name="Ярославская область", address="private address",
            cadastral_number=f"76:23:050309:{n}", auction_status="active")
        s.add(p)
        s.flush()
        lot_id = p.id
        s.add(GeoFailure(lot_id=lot_id, status=status, attempt_count=7,
            error_message=json.dumps({"attempts":[{"source":"nspd_cadastral","reason":"no_coordinates"}]}),
            last_failed_at=datetime(2026, 11, 29, 1, 2, 16), next_retry_at=None))
        s.commit()
        return lot_id


def run(engine, limit=5):
    return gb.run_ik12_recovery_batch(lambda: Session(engine), limit=limit)


def failure_state(engine, lot_id):
    with Session(engine) as s:
        f = s.scalar(select(GeoFailure).where(GeoFailure.lot_id == lot_id))
        return f.status, f.attempt_count, f.error_message, f.last_failed_at, f.next_retry_at


def ledger(engine):
    with Session(engine) as s:
        setting = s.scalar(select(AppSetting).where(AppSetting.key == recovery._LEDGER_KEY))
        return setting.value if setting else None


def test_old_deferred_row_operational_then_cooldown_and_expiry(env):
    engine, state = env
    lot_id = add_lot(engine)
    before = failure_state(engine, lot_id)
    first = run(engine)
    assert first["processed"] == first["failed"] == 1
    assert first["failure_reasons"] == {"read_timeout":1}
    assert len(state["calls"]) == 1
    assert failure_state(engine, lot_id) == before
    raw = ledger(engine)
    assert "76:23" not in raw and "private" not in raw and "sensitive" not in raw
    entry = next(iter(json.loads(raw)["records"].values()))
    assert entry["retry"] == state["now"] + recovery._OPERATIONAL_START
    state["now"] += 300
    second = run(engine)
    assert second["status"] == "deferred" and second["deferred_reason"] == "recovery_cooldown"
    assert second["processed"] == second["failed"] == 0
    assert second["cooldown_skipped"] == 1
    assert len(state["calls"]) == 1
    state["now"] = entry["retry"]
    assert run(engine)["processed"] == 1
    assert len(state["calls"]) == 2
    assert next(iter(json.loads(ledger(engine))["records"].values()))["failures"] == 2
    assert failure_state(engine, lot_id) == before


def test_open_circuit_no_claim_or_ledger_mutation(env):
    engine, state = env
    lot_id = add_lot(engine)
    before = failure_state(engine, lot_id)
    state["deadline"] = state["now"] + 300
    result = run(engine)
    assert result["status"] == "deferred" and result["deferred_reason"] == "circuit_open"
    assert result["processed"] == result["failed"] == result["queued"] == 0
    assert state["calls"] == [] and ledger(engine) is None
    assert failure_state(engine, lot_id) == before


def test_circuit_race_does_not_count_request(env, monkeypatch):
    engine, state = env
    add_lot(engine)
    def race(_number):
        raise GeoProviderUnavailable("ik12", "circuit_open", retry_at=state["now"] + 300)
    monkeypatch.setattr(gb.IK12_GEOCODER, "search_by_cadastral_number", race)
    result = run(engine)
    assert result["queued"] == result["deferred"] == 1
    assert result["processed"] == result["failed"] == 0
    assert result["deferred_reason"] == "circuit_open"
    assert json.loads(ledger(engine))["records"] == {}


def test_other_candidate_and_changed_native_input_do_not_inherit_cooldown(env):
    engine, state = env
    one, two = add_lot(engine, 1), add_lot(engine, 2)
    assert run(engine, limit=1)["processed"] == 1
    assert run(engine, limit=1)["processed"] == 1
    assert state["calls"] == ["76:23:050309:1", "76:23:050309:2"]
    assert run(engine)["processed"] == 0
    with Session(engine) as s:
        s.get(ProcessedLot, one).description = "changed native evidence"
        s.commit()
    assert run(engine)["processed"] == 1
    assert state["calls"][-1] == "76:23:050309:1"
    assert failure_state(engine, two)[1] == 7


def test_actual_success_unblocks_transport_but_not_semantic_miss(env, monkeypatch):
    engine, state = env
    lot_id = add_lot(engine)
    assert run(engine)["processed"] == 1
    state["now"] += 300
    state["actual_success"] = state["now"] - 1
    def miss(number):
        state["calls"].append(number)
        return None
    monkeypatch.setattr(gb.IK12_GEOCODER, "search_by_cadastral_number", miss)
    assert run(engine)["failure_reasons"] == {"no_coordinates": 1}
    state["now"] += 300
    state["actual_success"] = state["now"] - 1
    assert run(engine)["processed"] == 0
    assert len(state["calls"]) == 2
    assert failure_state(engine, lot_id)[1] == 7


def test_success_after_cooldown_uses_stock_save(env, monkeypatch):
    engine, state = env
    lot_id = add_lot(engine)
    assert run(engine)["failed"] == 1
    state["now"] += recovery._OPERATIONAL_START
    def success(number):
        return CadastralObjectResult(query=number,cadastral_number=number,lat=57.6261,lon=39.8845,
            source="ik12_cadastral",confidence="high")
    monkeypatch.setattr(gb.IK12_GEOCODER, "search_by_cadastral_number", success)
    assert run(engine)["recovered"] == 1
    with Session(engine) as s:
        assert s.get(ProcessedLot, lot_id).current_geo_lat == 57.6261
        assert s.scalar(select(LotGeoSnapshot).where(LotGeoSnapshot.lot_id == lot_id)) is not None
    assert failure_state(engine, lot_id)[0] == "resolved"
    assert json.loads(ledger(engine))["records"] == {}


def test_bad_ledger_and_future_normal_retry_send_no_request(env):
    engine, state = env
    lot_id = add_lot(engine, status="queued")
    with Session(engine) as s:
        f = s.scalar(select(GeoFailure).where(GeoFailure.lot_id==lot_id))
        f.next_retry_at = utc_now()+timedelta(hours=1)
        s.commit()
    assert run(engine)["processed"] == 0
    with Session(engine) as s:
        s.add(AppSetting(key=recovery._LEDGER_KEY,value="invalid json"))
        s.commit()
    assert run(engine)["deferred_reason"] == "recovery_ledger_invalid"
    assert state["calls"] == []

def test_ledger_capacity_does_not_evict_unexpired_reservation(env, monkeypatch):
    engine, state = env
    monkeypatch.setattr(recovery, "_MAX_RECORDS", 1)
    add_lot(engine, 1)
    add_lot(engine, 2)
    assert run(engine, limit=1)["failed"] == 1
    result = run(engine, limit=1)
    assert result["deferred_reason"] == "recovery_ledger_capacity"
    assert result["processed"] == 0 and len(state["calls"]) == 1
    assert len(json.loads(ledger(engine))["records"]) == 1
    state["now"] += recovery._OPERATIONAL_START
    # An expired slot is reusable, not a permanent exclusion.
    assert run(engine, limit=1)["processed"] == 1
    assert len(state["calls"]) == 2


def test_cursor_reaches_eligible_row_beyond_fixed_scan_budget(env):
    engine, state = env
    # 100 rows with no native NSPD no-coordinate receipt; the 101st is valid.
    for n in range(1, 102):
        lot_id = add_lot(engine, n)
        if n < 101:
            with Session(engine) as s:
                f = s.scalar(select(GeoFailure).where(GeoFailure.lot_id == lot_id))
                f.error_message = '{"attempts":[]}'
                s.commit()
    assert run(engine, limit=1)["processed"] == 0
    assert json.loads(ledger(engine))["cursor"] == 100
    assert run(engine, limit=1)["processed"] == 1
    assert state["calls"] == ["76:23:050309:101"]


def test_deferred_task_result_and_diagnostics_are_not_failed_attempt(env):
    from bankrotai.db import BackgroundTaskState

    engine, state = env
    add_lot(engine)
    state["deadline"] = state["now"] + 300
    result = gb.run_ik12_recovery_batch(lambda: Session(engine), progress_task_id="ik12-synthetic-deferred")
    assert result["status"] == "deferred"
    with Session(engine) as s:
        task = s.scalar(select(BackgroundTaskState).where(BackgroundTaskState.task_id=="ik12-synthetic-deferred"))
        assert task.result_json["deferred_reason"] == "circuit_open"
        report = gb.geocoding_diagnostic_report(s)["ik12_recovery"]
        assert report["deferred_batches"] == 1
        assert report["deferred_reasons"] == {"circuit_open": 1}
        assert report["processed"] == report["failed"] == 0
        assert report["hit_rate_percent"] is None

def test_final_lock_compiles_for_exact_postgresql_projection_and_failure_rows():
    from sqlalchemy.dialects import postgresql, sqlite

    statement = recovery._locked_current(123)
    pg = str(statement.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE OF processed_lots, geo_failures" in pg
    assert "FOR UPDATE" not in str(statement.compile(dialect=sqlite.dialect()))
    assert statement.get_execution_options()["populate_existing"] is True


@pytest.mark.parametrize("mutation", ["kn", "external", "point", "archived", "failure"])
def test_current_change_during_provider_io_never_saves_stale_result(env, monkeypatch, mutation):
    engine, state = env
    lot_id = add_lot(engine)
    def concurrent_update(number):
        # A distinct transaction changes the source/point/status while this
        # provider call is in flight; final fresh locked query must reject it.
        with Session(engine) as s:
            p = s.get(ProcessedLot, lot_id)
            if mutation == "kn":
                p.cadastral_number = "76:23:050309:999"
            elif mutation == "external":
                p.external_id = "different-native-identity"
            elif mutation == "point":
                p.current_geo_lat, p.current_geo_lon = 57.0, 39.0
            elif mutation == "archived":
                p.is_archived = True
            else:
                f = s.scalar(select(GeoFailure).where(GeoFailure.lot_id == lot_id))
                f.status = "resolved"
            s.commit()
        state["calls"].append(number)
        return CadastralObjectResult(query=number,cadastral_number=number,lat=57.6261,lon=39.8845,
            source="ik12_cadastral",confidence="high")
    monkeypatch.setattr(gb.IK12_GEOCODER, "search_by_cadastral_number", concurrent_update)
    result = run(engine)
    assert result["processed"] == result["failed"] == 1 and result["recovered"] == 0
    assert result["failure_reasons"] == {"source_input_changed": 1}
    with Session(engine) as s:
        p = s.get(ProcessedLot, lot_id)
        assert p.current_geo_lat == (57.0 if mutation == "point" else None)
        assert s.scalar(select(LotGeoSnapshot).where(LotGeoSnapshot.lot_id == lot_id)) is None


def test_pause_between_reservation_and_provider_defers_without_attempt(env, monkeypatch):
    engine, state = env
    lot_id = add_lot(engine)
    before = failure_state(engine, lot_id)
    original_reserve = recovery._reserve
    def reserve_and_pause(session, key, now):
        result = original_reserve(session, key, now)
        gb.set_geocoding_paused(session, True)
        session.commit()
        return result
    monkeypatch.setattr(recovery, "_reserve", reserve_and_pause)
    result = run(engine)
    assert result["status"] == "deferred" and result["deferred_reason"] == "geocoding_paused"
    assert result["processed"] == result["failed"] == 0 and state["calls"] == []
    assert failure_state(engine, lot_id) == before
    assert json.loads(ledger(engine))["records"] == {}


def test_pause_during_io_never_saves_and_remains_truthfully_attempted(env, monkeypatch):
    engine, state = env
    lot_id = add_lot(engine)
    before = failure_state(engine, lot_id)
    def pause_during_request(number):
        with Session(engine) as s:
            gb.set_geocoding_paused(s, True)
            s.commit()
        state["calls"].append(number)
        return CadastralObjectResult(query=number,cadastral_number=number,lat=57.6261,lon=39.8845,
            source="ik12_cadastral",confidence="high")
    monkeypatch.setattr(gb.IK12_GEOCODER, "search_by_cadastral_number", pause_during_request)
    result = run(engine)
    assert result["status"] == "deferred" and result["processed"] == result["failed"] == 1
    assert result["failure_reasons"] == {"geocoding_paused_after_request":1}
    assert result["recovered"] == 0 and len(state["calls"]) == 1
    assert failure_state(engine, lot_id) == before
    with Session(engine) as s:
        assert s.get(ProcessedLot, lot_id).current_geo_lat is None
        assert s.scalar(select(LotGeoSnapshot).where(LotGeoSnapshot.lot_id == lot_id)) is None
    assert next(iter(json.loads(ledger(engine))["records"].values()))["kind"] == "reserved"
