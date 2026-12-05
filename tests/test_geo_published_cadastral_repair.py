from datetime import datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bankrotai.db import AuditLog, Base, CanonicalLot, LotGeoSnapshot, MapDataset, MapTile, ProcessedLot, SourceLot
from bankrotai.services.geo_published_cadastral_repair import restore_published_cadastral_points


@pytest.fixture
def context():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        lot = ProcessedLot(source_system="fedresurs.ru", external_id="one:1", title="Земельный участок",
            category="land", cadastral_number="76:23:010101:1", region_code="76",
            auction_status="active", review_status="approved", rating=78)
        dataset = MapDataset(version="retained-r12", is_current=True, published_at=datetime(2026, 11, 20))
        canonical = CanonicalLot(canonical_key="fedresurs:one:1", title=lot.title, category="land")
        s.add_all([lot, dataset, canonical]); s.flush()
        owner = SourceLot(source_system=lot.source_system, external_id=lot.external_id,
            canonical_lot_id=canonical.id, processed_lot_id=lot.id, title=lot.title, cadastral_number=lot.cadastral_number,
            source_status="active", is_archived=False, raw_data={})
        snapshot = LotGeoSnapshot(lot_id=lot.id, geo_source="nspd", geo_method="cadastral",
            geo_confidence="high", centroid_lat=57.63, centroid_lon=39.87,
            observed_at=datetime(2026, 11, 17), metadata_json={
                "query": lot.cadastral_number, "cadastral_number": lot.cadastral_number,
                "source": "nspd", "status": "GEOCODED", "info": {"Кадастровый номер": lot.cadastral_number},
            })
        tile = MapTile(dataset_id=dataset.id, z=12, x=1, y=1, feature_count=1, etag="old",
            payload_json={"features": [{"kind": "lot", "id": lot.id, "lat": 57.63, "lon": 39.87}]})
        s.add_all([owner, snapshot, tile]); s.commit()
        yield s, lot, owner, snapshot, dataset, tile
    engine.dispose()


def test_exact_published_registry_point_restores_without_new_observation_or_source_changes(context):
    s, lot, owner, snapshot, dataset, _ = context
    kwargs = dict(dataset_id=dataset.id, snapshot_ids=[snapshot.id])
    preview = restore_published_cadastral_points(s, **kwargs)
    assert preview["restorable"] == 1 and lot.current_geo_lat is None and not s.dirty
    restore_published_cadastral_points(s, **kwargs, apply=True, expected_plan_sha256=preview["plan_sha256"])
    s.rollback()
    assert lot.current_geo_lat is None
    restore_published_cadastral_points(s, **kwargs, apply=True, expected_plan_sha256=preview["plan_sha256"])
    s.commit()
    assert (lot.current_geo_lat, lot.current_geo_lon) == (57.63, 39.87)
    assert lot.current_geo_observed_at == datetime(2026, 11, 17)
    assert lot.review_status == "approved" and lot.rating == 78 and lot.auction_status == "active"
    assert owner.source_status == "active" and lot.needs_geo_check
    assert s.scalar(select(AuditLog)).action == "published_cadastral_projection_restore"
    assert s.scalar(select(LotGeoSnapshot)) == snapshot
    assert restore_published_cadastral_points(s, **kwargs)["restorable"] == 0


@pytest.mark.parametrize("change", ["owner", "cadastre", "published", "current", "archived", "identity",
    "address", "region", "newer", "later", "lease", "low_confidence"])
def test_unproven_or_ineligible_points_are_never_restored(context, change):
    s, lot, owner, snapshot, dataset, tile = context
    if change == "owner":
        owner.external_id = "other"
    elif change == "cadastre":
        owner.cadastral_number = "76:23:010101:2"
    elif change == "published":
        tile.payload_json = {"features": []}
    elif change == "current":
        lot.current_geo_lat = 57.64
    elif change == "archived":
        lot.is_archived = True
    elif change == "identity":
        snapshot.metadata_json = {**snapshot.metadata_json, "info": {"Кадастровый номер": "wrong"}}
    elif change == "address":
        snapshot.geo_source = "photon"
    elif change == "region":
        lot.region_code = "14"
    elif change == "newer":
        s.add(LotGeoSnapshot(lot_id=lot.id, geo_source="nspd", geo_method="cadastral",
            centroid_lat=57.64, centroid_lon=39.87, observed_at=datetime(2026, 12, 4),
            metadata_json=dict(snapshot.metadata_json)))
    elif change == "later":
        snapshot.observed_at = datetime(2026, 12, 4)
    elif change == "lease":
        lot.title = "Право аренды земельного участка"
    else:
        snapshot.geo_confidence = "low"
    s.commit()
    kwargs = dict(dataset_id=dataset.id, snapshot_ids=[snapshot.id])
    preview = restore_published_cadastral_points(s, **kwargs)
    assert preview["restorable"] == 0
    restore_published_cadastral_points(s, **kwargs, apply=True, expected_plan_sha256=preview["plan_sha256"])
    assert s.scalar(select(AuditLog)) is None


@pytest.mark.parametrize("change", ["snapshot", "owner", "tile", "projection"])
def test_stale_preview_rejected_before_projection_write(context, change):
    s, lot, owner, snapshot, dataset, tile = context
    kwargs = dict(dataset_id=dataset.id, snapshot_ids=[snapshot.id])
    preview = restore_published_cadastral_points(s, **kwargs)
    if change == "snapshot":
        snapshot.trace_reason = "Concurrent change"
    elif change == "owner":
        owner.source_status = "closed"
    elif change == "tile":
        tile.payload_json = {"features": []}
    else:
        lot.rating = 79
    s.flush()
    with pytest.raises(ValueError, match="stale"):
        restore_published_cadastral_points(s, **kwargs, apply=True, expected_plan_sha256=preview["plan_sha256"])
    assert lot.current_geo_lat is None and s.scalar(select(AuditLog)) is None
