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
