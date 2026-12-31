import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, MapDataset, MapTile, ProcessedLot, SourceLot
from bankrotai.services.map_dataset_audit import compare, current_exclusion_reason, dataset_membership
from bankrotai.services.map_builder import POINT_ZOOM


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def version(db, name, ids, *, declared=None, status="ready"):
    dataset = MapDataset(version=name, status=status, point_count=len(ids) if declared is None else declared,
                         tile_count=1)
    db.add(dataset)
    db.flush()
    db.add(MapTile(dataset_id=dataset.id, z=POINT_ZOOM, x=1, y=1,
                   feature_count=len(ids), etag="x", payload_json={"features": [
                       {"kind": "lot", "id": i} for i in ids]}))
    db.flush()
    return dataset


def lot(db, n, **kwargs):
    row = ProcessedLot(id=n, external_id=f"private-{n}", source="demo", source_system="demo",
                       title="private title", description="private description",
                       category="land", address="private address", region_code="76", **kwargs)
    db.add(row)
    db.flush()
    return row


def test_exact_diff_current_evidence_and_no_private_fields(db):
    old, new = version(db, "old", [1, 2, 3, 4, 5, 6]), version(db, "new", [1, 7])
    lot(db, 1, auction_status="active")
    row = lot(db, 2, auction_status="active")
    canonical = CanonicalLot(canonical_key="test2", legacy_processed_lot_id=row.id, title="t", category="land")
    db.add(canonical)
    db.flush()
    db.add(SourceLot(canonical_lot_id=canonical.id, processed_lot_id=row.id, source_system="demo",
                     external_id=row.external_id, source_status="closed"))
    lot(db, 3, auction_status="active")
    lot(db, 4, auction_status="active", current_geo_lat=57.6261, current_geo_lon=39.8845,
        current_geo_source="manual", duplicate_of_id=1)
    lot(db, 5, auction_status="active", current_geo_lat=57.6261, current_geo_lon=39.8845,
        current_geo_source="manual")
    lot(db, 7, auction_status="active")
    db.flush()
    before = db.execute(select(MapDataset.id, MapDataset.is_current)).all()
    report = compare(db, old.version, new.version)
    assert (report["old_points"], report["new_points"], report["removed"], report["added"], report["retained"]) == (6, 2, 5, 1, 1)
    actual = {r["processed_lot_id"]: r["current_evidence"] for r in report["lots"]}
    assert actual[2] == "terminal_status_in_db"
    assert actual[3] == "missing_current_coordinates"
    assert actual[4] == "duplicate_projection"
    assert actual[5] == "no_current_exclusion_found_requires_historical_check"
    assert actual[6] == "processed_row_missing"
    assert actual[7] == "added_membership"
    assert sum(r["count"] for r in report["by_source"]) == 6
    assert sum(r["count"] for r in report["by_region"]) == 6
    assert "private" not in json.dumps(report)
    assert "not_historical_causation" in report["evidence_semantics"]
    assert db.execute(select(MapDataset.id, MapDataset.is_current)).all() == before
    assert not db.dirty and not db.new and not db.deleted


@pytest.mark.parametrize("ids,declared,status", [([1], 2, "failed"), ([1, 1], 2, "ready"), ([1], 1, "building")])
def test_unavailable_partial_or_duplicate_membership_fails_closed(db, ids, declared, status):
    dataset = version(db, "bad", ids, declared=declared, status=status)
    with pytest.raises(ValueError):
        dataset_membership(db, dataset)


def test_unknown_and_identical_versions_fail_closed(db):
    with pytest.raises(ValueError, match="not retained"):
        compare(db, "a", "b")
    with pytest.raises(ValueError, match="different"):
        compare(db, "a", "a")


@pytest.mark.parametrize(("evidence", "reason"), [
    ({"source_sale_eligible": False}, "source_sale_flag_false"),
    ({"source_geo_identity_available": False}, "geo_identity_unavailable"),
    ({"official_transaction": "RENT"}, "sale_filter_rejected"),
])
def test_diff_explains_property_rejection_before_region_checks(evidence, reason):
    row = {
        "id": 1, "duplicate_of_id": None, "processed_terminal": False,
        "source_terminal": False, "is_archived": False,
        "primary_source_archived": False, "primary_source_active": True,
        "centroid_lat": 57.62, "centroid_lon": 39.88,
        "region_code": "76", "category": "land", "title": "Земельный участок",
        **evidence,
    }
    assert current_exclusion_reason(row) == reason
