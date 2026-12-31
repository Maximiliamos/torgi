"""Synthetic end-to-end canary: native publication + independently saved receipts."""
from types import SimpleNamespace
from datetime import timedelta

from bankrotai.services.geo_bundle_asset_canary import build_asset_canary
from test_cadastral_bundle_audit import A, B, NOW, ADDR1, POLYGON2, clause, receipt


def inputs():
    row = SimpleNamespace(id=1, source_system="example", external_id="synthetic", is_archived=False,
                          duplicate_of_id=None, auction_status="active", address=None,
                          cadastral_number=None, current_geo_lat=None, current_geo_lon=None,
                          cadastral_numbers=[A, B], region_code="76")
    source = SimpleNamespace(id=2, processed_lot_id=1, source_system="example", external_id="synthetic",
                             is_active=True, is_archived=False, address=None, cadastral_number=None,
                             raw_data={"cadastral_numbers": [A, B]}, region_code="76", last_seen_at=NOW,
                             description=clause("Земельный участок", A, ADDR1) + "; " + clause("Здание", B, ADDR1))
    return row, source


def test_two_separate_points_not_publication_point():
    row, source = inputs()
    before = build_asset_canary(row, source, {}, now=NOW)
    assert before["status"] == "awaiting_object_evidence"
    result = build_asset_canary(row, source, {
        A: receipt(A, "Земельный участок", ADDR1),
        B: receipt(B, "Здание", ADDR1, POLYGON2),
    }, now=NOW)
    assert result["verified_objects"] == 2
    assert result["status"] == "all_objects_verified"
    assert len({tuple(obj["point"]) for obj in result["objects"]}) == 2
    assert result["publication_point"] is None and result["queue_tasks_created"] == 0
    assert row.current_geo_lat is None and row.current_geo_lon is None


def test_partial_and_expired_do_not_claim_complete():
    row, source = inputs()
    result = build_asset_canary(row, source, {
        A: receipt(A, "Земельный участок", ADDR1),
        B: receipt(B, "Здание", ADDR1, checked=NOW - timedelta(days=2)),
    }, now=NOW)
    assert result["verified_objects"] == 1
    assert result["status"] == "partial_objects_verified"
    assert result["objects"][1]["point"] is None


def test_role_unknown_and_source_drift_fail_closed():
    row, source = inputs()
    source.description = f"Список: {A}, {B}"
    assert build_asset_canary(row, source, {}, now=NOW)["status"] == "blocked"
    row, source = inputs()
    source.raw_data = {"cadastral_numbers": [A]}
    assert build_asset_canary(row, source, {}, now=NOW)["status"] == "blocked"
    row, source = inputs()
    source.external_id = "wrong"
    assert build_asset_canary(row, source, {}, now=NOW)["status"] == "blocked"


def test_wrong_provider_identity_and_duplicate_features_rejected():
    row, source = inputs()
    result = build_asset_canary(row, source, {
        A: receipt(B, "Земельный участок", ADDR1),
        B: receipt(B, "Здание", ADDR1, duplicate=True),
    }, now=NOW)
    assert result["verified_objects"] == 0
    assert all(obj["point"] is None for obj in result["objects"])
