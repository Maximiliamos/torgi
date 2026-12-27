from __future__ import annotations

from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from bankrotai.core import utc_now
from bankrotai.db import BackgroundTaskState, Base, GeoFailure, ProcessedLot
from bankrotai.services import geo_backfill
from bankrotai.services.geo_backfill import geocoding_progress
from bankrotai.services.geo_fast_drain import (
    P7_HOLD_STATUS,
    geo_fast_drain_plan,
    reclassify_legacy_geo_backlog,
    release_geo_fast_drain_wave,
    run_geo_fast_drain,
)


def _lot(external_id: str, *, region_code: str = "76") -> ProcessedLot:
    return ProcessedLot(
        external_id=external_id,
        source="test",
        source_system="test",
        title="Недвижимость",
        description="",
        category="real_estate",
        region_code=region_code,
        address="Ярославль, улица Свободы, 1",
        auction_status="active",
    )


def _legacy_no_match(attempts: int = 5) -> GeoFailure:
    return GeoFailure(
        lot_id=0,
        status="queued",
        attempt_count=attempts,
        error_message='{"error":"No validated geocoding result","attempts":[{"source":"address_geocoder","valid":false,"reason":"no_coordinates"}]}',
        last_failed_at=utc_now(),
        next_retry_at=utc_now() + timedelta(days=4),
    )


def test_p7_empty_plan_completes_without_network_probe(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)

    monkeypatch.setattr(
        "bankrotai.services.geo_fast_drain.network_health_snapshot",
        lambda: (_ for _ in ()).throw(AssertionError("empty P7 must not probe network")),
    )
    monkeypatch.setattr(
        "bankrotai.services.geo_fast_drain.geocoding_progress",
        lambda _session: {"actionable_remaining": 0, "drain_remaining": 0},
    )

    result = run_geo_fast_drain(SessionLocal, task_id="p7-empty")

    assert result["status"] == "completed"
    assert result["stop_reason"] == "nothing_to_drain"
    assert result["processed"] == 0
    assert result["geocoded"] == 0
    assert result["p7_total"] == 0


def test_p7_final_state_serializes_datetime_evidence(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    evidence_time = utc_now()

    monkeypatch.setattr(
        "bankrotai.services.geo_fast_drain.network_health_snapshot",
        lambda: (_ for _ in ()).throw(AssertionError("empty P7 must not probe network")),
    )
    monkeypatch.setattr(
        "bankrotai.services.geo_fast_drain.geocoding_progress",
        lambda _session: {"actionable_remaining": 0, "next_retry_at": evidence_time},
    )

    result = run_geo_fast_drain(SessionLocal, task_id="p7-json-safe")

    assert result["status"] == "completed"
    with SessionLocal() as session:
        state = session.scalar(
            select(BackgroundTaskState).where(BackgroundTaskState.task_id == "p7-json-safe")
        )
        assert state is not None
        assert state.status == "completed"
        assert state.result_json is not None
        assert state.result_json["progress_after"]["next_retry_at"] == evidence_time.isoformat()


def test_p7_reclassifies_old_no_match_into_held_queue_with_one_fresh_attempt_left() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = _lot("p7-no-match")
        session.add(lot)
        session.flush()
        failure = _legacy_no_match()
        failure.lot_id = lot.id
        session.add(failure)
        session.commit()

        result = reclassify_legacy_geo_backlog(session, apply=True)
        session.refresh(failure)

        assert result["changed"] == 1
        assert result["legacy_by_classification"] == {"no_match": 1}
        assert failure.status == P7_HOLD_STATUS
        assert failure.attempt_count == 2
        assert failure.next_retry_at is not None
        assert failure.next_retry_at.replace(tzinfo=None) > utc_now().replace(tzinfo=None)
        assert '"p7_reclassified":true' in failure.error_message
        assert '"legacy_attempt_count":5' in failure.error_message


def test_p7_operational_history_does_not_consume_semantic_attempt_budget() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = _lot("p7-network")
        session.add(lot)
        session.flush()
        failure = GeoFailure(
            lot_id=lot.id,
            status="queued",
            attempt_count=7,
            error_message='{"error":"Read timed out","attempts":[{"source":"nspd","valid":false,"reason":"read_timeout","operational":true}]}',
            last_failed_at=utc_now(),
            next_retry_at=utc_now() + timedelta(days=7),
        )
        session.add(failure)
        session.commit()

        reclassify_legacy_geo_backlog(session, apply=True)
        session.refresh(failure)

        assert failure.status == "network_wait"
        assert failure.attempt_count == 0
        assert failure.next_retry_at is not None
        assert failure.next_retry_at.replace(tzinfo=None) <= (
            utc_now().replace(tzinfo=None) + timedelta(minutes=2)
        )


def test_p7_release_wave_prioritizes_cfo() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        outside = _lot("outside", region_code="23")
        cfo = _lot("cfo", region_code="76")
        session.add_all([outside, cfo])
        session.flush()
        for lot in (outside, cfo):
            failure = _legacy_no_match()
            failure.lot_id = lot.id
            session.add(failure)
        session.commit()
        reclassify_legacy_geo_backlog(session, apply=True)

        result = release_geo_fast_drain_wave(session, limit=1)

        assert result["released"] == 1
        assert result["released_cfo"] == 1
        assert result["released_lot_ids"] == [cfo.id]
        cfo_failure = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == cfo.id))
        outside_failure = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == outside.id))
        now = utc_now().replace(tzinfo=None)
        assert cfo_failure is not None and cfo_failure.next_retry_at is not None
        assert cfo_failure.next_retry_at.replace(tzinfo=None) <= now
        assert outside_failure is not None and outside_failure.next_retry_at is not None
        assert outside_failure.next_retry_at.replace(tzinfo=None) > now


def test_p7_held_work_is_not_reported_as_runnable_retry(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    monkeypatch.setattr(
        "bankrotai.services.geo_backfill.network_health_snapshot",
        lambda: {"external": {"circuit_open": False}},
    )
    with SessionLocal() as session:
        lot = _lot("held")
        session.add(lot)
        session.flush()
        failure = _legacy_no_match()
        failure.lot_id = lot.id
        session.add(failure)
        session.commit()
        reclassify_legacy_geo_backlog(session, apply=True)

        progress = geocoding_progress(session)

        assert progress["p7_held"] == 1
        assert progress["eligible_now"] == 0
        assert progress["waiting_for_retry"] == 0
        assert progress["actionable_remaining"] == 0
        assert progress["drain_remaining"] == 1


def test_p7_plan_is_idempotent_after_reclassification() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = _lot("idempotent")
        session.add(lot)
        session.flush()
        failure = _legacy_no_match()
        failure.lot_id = lot.id
        session.add(failure)
        session.commit()

        assert geo_fast_drain_plan(session)["legacy_total"] == 1
        reclassify_legacy_geo_backlog(session, apply=True)
        assert geo_fast_drain_plan(session)["legacy_total"] == 0
        assert geo_fast_drain_plan(session)["p7_held"] == 1


def test_strategy_refresh_cannot_bypass_p7_held_waves() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = _lot("held-refresh-guard")
        session.add(lot)
        session.flush()
        failure = _legacy_no_match()
        failure.lot_id = lot.id
        session.add(failure)
        session.commit()
        reclassify_legacy_geo_backlog(session, apply=True)
        session.refresh(failure)

        held_retry = failure.next_retry_at
        assert failure.status == P7_HOLD_STATUS

        geo_backfill._refresh_failures_for_current_strategy(session)
        session.commit()
        session.refresh(failure)

        assert failure.status == P7_HOLD_STATUS
        assert failure.attempt_count == 2
        assert failure.next_retry_at == held_retry


def test_p7_excludes_paused_without_destroying_backlog():
    from bankrotai.db import AppSetting
    from bankrotai.services.geo_fast_drain import _p7_counts, _p7_due_lot_ids

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = _lot("paused")
        pause = AppSetting(key="source_paused:test", value="true")
        session.add_all([lot, pause])
        session.flush()
        failure = _legacy_no_match()
        failure.lot_id = lot.id
        failure.status = P7_HOLD_STATUS
        failure.next_retry_at = None
        session.add(failure)
        session.commit()
        assert _p7_counts(session)["p7_total"] == 0
        assert _p7_due_lot_ids(session, limit=1) == []
        pause.value = "false"
        session.commit()
        assert _p7_due_lot_ids(session, limit=1) == [lot.id]


def test_komi_building_suffix_does_not_change_house_number():
    from bankrotai.services.geo_address_candidates import build_geocoding_address_candidates

    value = "Республика Коми, п. Вис, ул. Ленина, д. 11/2: нежилые помещения, вид объекта недвижимости – помещение"
    first = build_geocoding_address_candidates(value)[0]
    assert "11/2" in first and "помещения" not in first
