"""One unavailable provider must not suppress healthy scheduled providers."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bankrotai.db import LotSyncRun, SourceLot
from bankrotai.services.scheduled_refresh_attempt import ScheduledRefreshAttempt
from bankrotai.services.scheduled_ingestion_modes import required_scheduled_source_ids
from test_gis_batch_persistence import sessions


def attempt():
    factory = sessions()
    value = ScheduledRefreshAttempt.create(mode="incremental", total_sources=2, session_factory=factory)
    return factory, value


@pytest.mark.parametrize("original_status", ["success", "failed"])
def test_healthy_provider_runs_but_missing_peer_is_not_reported_as_complete(original_status):
    factory, value = attempt()
    spec = SimpleNamespace(source_id="healthy")
    skip, specs, preflight = value.prepare(global_network_blocked=lambda: False,
        resolve_specs=lambda: (spec,), required_sources={"healthy", "unavailable"},
        preflight_runner=lambda selected: {"success": True, "checked": len(selected)},
        allow_partial_cohort=True)
    assert skip is None and specs == (spec,)
    assert preflight["deferred_sources"] == ["unavailable"]
    assert preflight["success"] is False and preflight["probe_success"] is True
    result = {"status": original_status, "sources": [{"source_system": "healthy", "status": original_status}]}
    with factory() as s:
        row = s.get(LotSyncRun, value.run_id)
        row.status, row.result_json = original_status, dict(result)
        row.total_sources = 1  # The worker selected only the runnable provider.
        s.commit()
    output = value.annotate_result(result, preflight)
    expected = "partial" if original_status == "success" else "failed"
    assert output["status"] == expected
    with factory() as s:
        row = s.get(LotSyncRun, value.run_id)
        assert row.status == row.result_json["status"] == expected
        assert row.total_sources == 2
        assert row.result_json["deferred_sources"] == ["unavailable"]
        assert not list(s.scalars(select(SourceLot)))


def test_provider_that_disappears_after_preflight_is_still_counted_as_deferred():
    _, value = attempt()
    _, _, preflight = value.prepare(global_network_blocked=lambda: False,
        resolve_specs=lambda: (SimpleNamespace(source_id="a"), SimpleNamespace(source_id="b")),
        required_sources={"a", "b"}, preflight_runner=lambda _: {"success": True}, allow_partial_cohort=True)
    output = value.annotate_result({"status": "success", "sources": [{"source_system": "a"}]}, preflight)
    assert output["status"] == "partial"
    assert output["deferred_sources"] == ["b"]


def test_strict_callers_keep_existing_missing_source_guard():
    _, value = attempt()
    skip, specs, preflight = value.prepare(global_network_blocked=lambda: False,
        resolve_specs=lambda: (SimpleNamespace(source_id="healthy"),), required_sources={"healthy", "missing"},
        preflight_runner=lambda _: pytest.fail("Strict preflight must not run"))
    assert skip["reason"] == "required_source_not_runnable"
    assert specs is None and preflight is None


def test_all_owner_paused_is_skipped_without_a_provider_request():
    _, value = attempt()
    skip, _, _ = value.prepare(global_network_blocked=lambda: False, resolve_specs=tuple,
        required_sources=set(), preflight_runner=lambda _: pytest.fail("No provider should be requested"),
        allow_partial_cohort=True)
    assert skip["reason"] == "no_runnable_sources"
    requested = required_scheduled_source_ids(lambda source: source in {"fedresurs.ru", "tbankrot.ru"})
    assert "fedresurs.ru" not in requested and "tbankrot.ru" not in requested
    assert "ausib.ru" in requested


def test_global_network_guard_still_stops_the_whole_attempt():
    _, value = attempt()
    skip, _, _ = value.prepare(global_network_blocked=lambda: True,
        resolve_specs=lambda: pytest.fail("No cohort should be selected during a global circuit"),
        required_sources={"healthy"}, preflight_runner=lambda _: pytest.fail("No request allowed"),
        allow_partial_cohort=True)
    assert skip["reason"] == "global_source_network_circuit"
