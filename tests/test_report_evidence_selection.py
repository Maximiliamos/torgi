from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path

import pytest


def load_script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "reports-source-evidence.py"
    spec = importlib.util.spec_from_file_location("reports_source_evidence", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def item(report_id=2, lot_id=4, external_id="bidexpert:1234"):
    return {"report_id": report_id, "lot_id": lot_id, "source_system": "bidexpert.ru", "external_id": external_id}


def test_exact_report_window_collapses_repeated_reports_not_different_sales():
    module = load_script()
    assert list(module.select_reports(
        [item(4), item(2), item(3, lot_id=5), item(1, lot_id=6)], first_report=2, last_report=3,
    )) == [4, 5]
    assert module.select_reports([item(4), item(2)], first_report=2, last_report=4)[4]["report_id"] == 4
    with pytest.raises(ValueError, match="Conflicting"):
        module.select_reports([item(4), item(2, external_id="bidexpert:1111")], first_report=2, last_report=4)


def test_retry_needs_matching_content_and_source_identity_and_freshness():
    module = load_script()
    now = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)
    selected = {4: item()}
    normalized = {"source_system": "bidexpert.ru", "external_id": "bidexpert:1234", "title": "Лот"}
    valid = {**selected[4], "normalized": normalized, "sha256": module.normalized_sha256(normalized),
             "observed_at": now.isoformat()}
    assert module.reusable_observations([valid], selected, now) == [valid]
    assert module.reusable_observations([
        {**valid, "lot_id": 66}, {**valid, "external_id": "bidexpert:113"},
        {**valid, "normalized": {**normalized, "title": "Чужая карточка"}},
        {**valid, "observed_at": (now - timedelta(days=2)).isoformat()},
        {**valid, "observed_at": (now + timedelta(days=2)).isoformat()},
    ], selected, now) == []


def test_missing_fields_are_not_marked_as_observed_or_safe_to_clear():
    from bankrotai.domain import NormalizedLot

    module = load_script()
    lot = NormalizedLot(external_id="test:1", source="test", source_system="test.ru",
                        title="Участок и здание", description="", category="land", region_slug=None,
                        region_name=None, address=None, cadastral_number=None, vin=None, area=None,
                        start_price=100, current_price=None, auction_status="unknown", lot_url=None,
                        source_url=None, detail_level="detail", raw_data={
                            "cadastral_numbers": ["76:02:022201:38", "76:02:022201:39"],
                        })
    module.mark_positive_observations(lot)
    fields = set(lot.raw_data["repair_observed_fields"])
    assert {"start_price", "cadastral_number"} <= fields
    assert not fields.intersection({"address", "current_price", "auction_status", "auction_at"})


def test_refused_source_is_stopped_for_the_rest_of_the_cohort(monkeypatch):
    import httpx

    module = load_script()
    calls = []

    async def denied(report):
        calls.append(report["lot_id"])
        request = httpx.Request("GET", "https://bidexpert.ru/bids/1234")
        response = httpx.Response(403, request=request, text="private response")
        response.raise_for_status()

    monkeypatch.setattr(module, "fetch", denied)
    stopped = set()
    args = {"access_guard": lambda source: None}
    assert module.collect_observation(item(lot_id=4), stopped, **args)["error"] == "provider_http_403"
    assert module.collect_observation(item(lot_id=5), stopped, **args)["error"] == "source_stopped_after_access_refusal"
    assert calls == [4]


def test_diagnostic_checks_gate_before_contacting_provider(monkeypatch):
    module = load_script()

    async def unexpected_fetch(report):
        pytest.fail("Provider contacted despite configured pause")

    monkeypatch.setattr(module, "fetch", unexpected_fetch)
    result = module.collect_observation(item(), set(), access_guard=lambda source: "source_paused")
    assert "normalized" not in result
    assert result["error"] == "source_access_gate"


def test_retry_only_preserves_confirmed_refusals_for_exact_matching_rows():
    module = load_script()
    row = item()
    assert module.previously_refused_sources([{**row, "error": "provider_http_403"}], {4: row}) == {"bidexpert.ru"}
    assert not module.previously_refused_sources([{**row, "error": "provider_http_403"}], {4: item(external_id="other")})
    assert not module.previously_refused_sources([{**row, "error": "source_access_gate"}], {4: row})
