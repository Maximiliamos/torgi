"""Both public GEO precision gates compose without hiding sale inventory."""
import pytest
from sqlalchemy import select

from bankrotai.db import MapDataset, MapTile, ProcessedLot, utc_now
from bankrotai.services.geo_backfill import _save_geo_item
from bankrotai.services.geo_parking_precision import REASON
from bankrotai.services.map_builder import POINT_ZOOM, build_map_dataset
from bankrotai.services.map_view import build_map_lot_detail, build_map_lot_statistics, build_map_lots_response
from bankrotai.services.quality import map_delivery_reconciliation_report
from bankrotai.services.sales_quality import scan
from test_geo_building_precision import CASES, seed
from test_geo_parking_precision import fixture
from test_gis_batch_persistence import sessions


def assert_composed_precision(session, confidence, *, parking=True):
    # Both predicates reject a legacy parking row with a forged/unproved
    # building marker. It must be subtracted and diagnosed just once.
    invalid, _ = fixture(session) if parking else fixture(session, title="Квартира")
    invalid.current_geo_lat, invalid.current_geo_lon = 57.62, 39.89
    invalid.current_geo_source, invalid.current_geo_confidence = "photon", confidence
    valid, _, value = seed(session, CASES[0], commit=False)
    assert _save_geo_item(session, valid, value) == (True, "photon_building")
    session.flush()
    expected = "building_precision_unverified" if confidence == "building" else REASON
    stats = build_map_lot_statistics(session, city_slug=None)
    assert stats["total"] == 2 and stats["mapped_total"] == 1
    response = build_map_lots_response(session, city_slug=None, limit=1, statistics=stats)
    assert [item["id"] for item in response["items"]] == [valid.id]
    assert response["items"][0]["geo_precision"] == "building"
    assert response["without_coordinates"] == 1 and not response["truncated"]
    hidden = build_map_lot_detail(session, invalid.id)
    assert hidden["lat"] is hidden["lon"] is hidden["geometry"] is None
    assert hidden.get("geo_precision_reason") == (REASON if parking else None)
    visible = build_map_lot_detail(session, valid.id)
    assert visible["geo_precision"] == "building" and visible["lat"] is not None
    counts = scan(session)["counts"]["torgi-russia.ru"]
    assert counts["active"] == 2 and counts["geo_missing"] == counts["geo_validation"] == 1
    dataset = MapDataset(version="composition-test", is_current=True, status="ready",
                         point_count=1, tile_count=1, published_at=utc_now())
    session.add(dataset)
    session.flush()
    session.add(MapTile(dataset_id=dataset.id, z=POINT_ZOOM, x=0, y=0, feature_count=1,
                        etag="a" * 64, payload_json={"features": [{"kind": "lot", "id": valid.id}]}))
    session.flush()
    report = map_delivery_reconciliation_report(session)
    assert report["db_eligible_count"] == 1
    assert report["spatially_rejected_count"] == 1 and report["spatial_rejection_reasons"] == {expected: 1}
    assert report["missing_from_dataset_count"] == report["extra_in_dataset_count"] == 0
    assert invalid.current_geo_lat == 57.62 and invalid.current_geo_lon == 39.89
    return valid.id


@pytest.mark.parametrize("confidence,parking", [("high", True), ("building", True), ("building", False)])
def test_combined_precision_guards_keep_map_and_quality_counts_consistent(confidence, parking):
    factory = sessions()
    with factory() as session:
        valid_id = assert_composed_precision(session, confidence, parking=parking)
        session.commit()
    assert build_map_dataset(factory)["point_count"] == 1
    with factory() as session:
        assert session.scalar(select(ProcessedLot).where(ProcessedLot.id == valid_id)).current_geo_confidence == "building"


@pytest.mark.parametrize("reason", [REASON, "source_primary_subject_unverified"])
def test_exact_subject_rejection_classified_as_validation_not_runtime_failure(reason):
    from types import SimpleNamespace
    from bankrotai.services.geo_backfill import _classify_geo_failure

    value = SimpleNamespace(error="validation:" + reason,
        attempts=[{"source": "photon", "valid": False, "reason": reason}])
    assert _classify_geo_failure(value) == "validation"
    value.attempts.append({"source": "photon", "valid": False, "reason": "timeout", "operational": True})
    assert _classify_geo_failure(value) == "operational"
