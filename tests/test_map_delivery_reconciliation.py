from datetime import timedelta
import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.core import utc_now
from bankrotai.db import Base, CanonicalLot, MapDataset, MapTile, ProcessedLot, SourceLot
from bankrotai.services.quality import map_delivery_reconciliation_report


def _mapped_lot(external_id: str) -> ProcessedLot:
    return ProcessedLot(
        external_id=external_id,
        source="test",
        source_system="test",
        title=external_id,
        description="",
        category="land",
        region_code="76",
        cadastral_number="76:23:010101:1",
        auction_status="active",
        current_geo_lat=57.6261,
        current_geo_lon=39.8845,
        current_geo_source="photon",
        current_geo_confidence="high",
    )


@pytest.mark.parametrize("include_invalid", [False, True])
def test_reconciliation_uses_publication_property_rules_without_waiving_extras(include_invalid):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        garage, vehicle, lease = [_mapped_lot(name) for name in ("garage", "vehicle", "lease")]
        garage.title, garage.category = "Гараж для автомобиля с земельным участком", "real_estate"
        vehicle.title, vehicle.category = "Грузовой автомобиль МАЗ", "real_estate"
        lease.title, lease.category = "Земельный участок", "land"
        session.add_all([garage, vehicle, lease])
        session.flush()
        canonical = CanonicalLot(canonical_key="rental", title=lease.title)
        session.add(canonical)
        session.flush()
        session.add(SourceLot(source_system=lease.source_system, external_id=lease.external_id,
                              processed_lot_id=lease.id, canonical_lot_id=canonical.id,
                              raw_data={"raw": {"typeTransaction": "RENT"}}))
        session.flush()
        members = [garage.id, vehicle.id] if include_invalid else [garage.id]
        dataset = MapDataset(version="test-r9", is_current=True, status="ready",
                             point_count=len(members), tile_count=1, published_at=utc_now())
        session.add(dataset)
        session.flush()
        session.add(MapTile(dataset_id=dataset.id, z=12, x=0, y=0, feature_count=len(members),
                            etag="a" * 64, payload_json={"features": [{"kind": "lot", "id": key} for key in members]}))
        session.commit()
        result = map_delivery_reconciliation_report(session)
        assert result["db_eligible_count"] == 1
        assert result["property_rejected_count"] == 2
        assert result["missing_from_dataset_count"] == 0
        assert result["extra_in_dataset_count"] == int(include_invalid)
        assert result["ok"] is not include_invalid


@pytest.mark.parametrize("recent", [False, True])
def test_source_only_exclusion_uses_decision_age_not_last_seen_time(recent):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    now = utc_now().replace(tzinfo=None)
    with Session(engine) as session:
        lot = _mapped_lot("source-only-exclusion")
        lot.last_update = now - timedelta(hours=3)
        canonical = CanonicalLot(canonical_key="source-only", title=lot.title)
        session.add_all([lot, canonical])
        session.flush()
        checked = now if recent else now - timedelta(hours=2)
        session.add(SourceLot(source_system=lot.source_system, external_id=lot.external_id,
                              canonical_lot_id=canonical.id, processed_lot_id=None, last_seen_at=now,
                              raw_data={"source_sale_eligibility": False,
                                        "source_sale_eligibility_evidence": {"checked_at_utc": checked.isoformat()}}))
        dataset = MapDataset(version="source-only", is_current=True, status="ready", point_count=1, tile_count=1,
                             created_at=now - timedelta(hours=1), published_at=now)
        session.add(dataset)
        session.flush()
        session.add(MapTile(dataset_id=dataset.id, z=12, x=0, y=0, feature_count=1, etag="a" * 64,
                            payload_json={"features": [{"kind": "lot", "id": lot.id}]}))
        session.commit()
        report = map_delivery_reconciliation_report(session)
        assert report["property_rejected_count"] == 1
        assert report["pending_post_dataset_extra_count"] == int(recent)
        assert report["extra_in_dataset_count"] == int(not recent)
        assert report["ok"] is recent


def test_map_delivery_reconciliation_matches_db_and_dataset() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        lot = _mapped_lot("one")
        session.add(lot)
        session.flush()
        dataset = MapDataset(
            version="20260930T000000000000Z-r6-bundle-s3",
            status="ready",
            is_current=True,
            point_count=1,
            tile_count=1,
            published_at=utc_now().replace(tzinfo=None),
        )
        session.add(dataset)
        session.flush()
        session.add(
            MapTile(
                dataset_id=dataset.id,
                z=12,
                x=2500,
                y=1300,
                feature_count=1,
                etag="a" * 64,
                payload_json={
                    "features": [
                        {
                            "kind": "lot",
                            "id": lot.id,
                            "lat": 57.6261,
                            "lon": 39.8845,
                        }
                    ]
                },
            )
        )
        session.commit()

        report = map_delivery_reconciliation_report(session)

    assert report["ok"] is True
    assert report["db_candidate_count"] == 1
    assert report["db_eligible_count"] == 1
    assert report["dataset_unique_lot_count"] == 1
    assert report["missing_from_dataset_count"] == 0
    assert report["extra_in_dataset_count"] == 0
    assert report["point_count_matches"] is True
    assert report["tile_count_matches"] is True
    assert report["manifest"] == {
        "checked": True,
        "ok": True,
        "not_applicable": True,
        "mode": "database_api",
    }


def test_map_delivery_reconciliation_exposes_missing_eligible_lot() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        present = _mapped_lot("present")
        missing = _mapped_lot("missing")
        missing.cadastral_number = "76:23:010101:2"
        session.add_all([present, missing])
        session.flush()
        missing_id = missing.id
        dataset = MapDataset(
            version="20260930T000000000000Z-r6-bundle-s3",
            status="ready",
            is_current=True,
            point_count=1,
            tile_count=1,
            published_at=utc_now().replace(tzinfo=None),
        )
        session.add(dataset)
        session.flush()
        session.add(
            MapTile(
                dataset_id=dataset.id,
                z=12,
                x=2500,
                y=1300,
                feature_count=1,
                etag="b" * 64,
                payload_json={"features": [{"kind": "lot", "id": present.id}]},
            )
        )
        session.commit()

        report = map_delivery_reconciliation_report(session)

    assert report["ok"] is False
    assert report["db_eligible_count"] == 2
    assert report["missing_from_dataset_count"] == 1
    assert report["missing_from_dataset_sample_lot_ids"] == [missing_id]



def test_map_delivery_reconciliation_ignores_post_dataset_geo_arrival() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        present = _mapped_lot("present")
        session.add(present)
        session.flush()
        dataset = MapDataset(
            version="20261007T000000000000Z-r6-bundle-s3",
            status="ready",
            is_current=True,
            point_count=1,
            tile_count=1,
            published_at=utc_now().replace(tzinfo=None),
        )
        session.add(dataset)
        session.flush()
        session.add(
            MapTile(
                dataset_id=dataset.id,
                z=12,
                x=2500,
                y=1300,
                feature_count=1,
                etag="c" * 64,
                payload_json={"features": [{"kind": "lot", "id": present.id}]},
            )
        )

        arrived = _mapped_lot("arrived-after-build")
        arrived.cadastral_number = "76:23:010101:3"
        arrived.current_geo_observed_at = dataset.created_at + timedelta(seconds=1)
        arrived.last_update = dataset.created_at + timedelta(seconds=1)
        session.add(arrived)
        session.commit()
        arrived_id = arrived.id

        report = map_delivery_reconciliation_report(session)

    assert report["ok"] is True
    assert report["live_missing_from_dataset_count"] == 1
    assert report["pending_post_dataset_missing_count"] == 1
    assert report["pending_post_dataset_missing_sample_lot_ids"] == [arrived_id]
    assert report["missing_from_dataset_count"] == 0


def test_map_delivery_reconciliation_ignores_post_dataset_removal_until_next_build() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        lot = _mapped_lot("archived-after-build")
        session.add(lot)
        session.flush()
        dataset = MapDataset(
            version="20261007T010000000000Z-r6-bundle-s3",
            status="ready",
            is_current=True,
            point_count=1,
            tile_count=1,
            published_at=utc_now().replace(tzinfo=None),
        )
        session.add(dataset)
        session.flush()
        session.add(
            MapTile(
                dataset_id=dataset.id,
                z=12,
                x=2500,
                y=1300,
                feature_count=1,
                etag="d" * 64,
                payload_json={"features": [{"kind": "lot", "id": lot.id}]},
            )
        )
        session.commit()

        lot.is_archived = True
        lot.archived_at = dataset.created_at + timedelta(seconds=1)
        lot.last_update = dataset.created_at + timedelta(seconds=1)
        session.commit()

        report = map_delivery_reconciliation_report(session)

    assert report["ok"] is True
    assert report["live_extra_in_dataset_count"] == 1
    assert report["pending_post_dataset_extra_count"] == 1
    assert report["extra_in_dataset_count"] == 0


def test_r7_reconciliation_excludes_ended_auctions_from_db_eligibility() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        active = _mapped_lot("current")
        closed = _mapped_lot("closed-auction")
        closed.auction_status = "closed"
        completed = _mapped_lot("completed-auction")
        completed.auction_status = "completed"
        session.add_all([active, closed, completed])
        session.flush()

        dataset = MapDataset(
            version="20261109T000000000000Z-r7-bundle-s3",
            status="ready",
            is_current=True,
            point_count=1,
            tile_count=1,
            published_at=utc_now().replace(tzinfo=None),
        )
        session.add(dataset)
        session.flush()
        session.add(MapTile(
            dataset_id=dataset.id,
            z=12,
            x=2500,
            y=1300,
            feature_count=1,
            etag="r7",
            payload_json={"features": [{"kind": "lot", "id": active.id}]},
        ))
        session.commit()

        report = map_delivery_reconciliation_report(session)

    assert report["ok"] is True
    assert report["db_candidate_count"] == 1
    assert report["db_eligible_count"] == 1
    assert report["dataset_unique_lot_count"] == 1
    assert report["missing_from_dataset_count"] == 0
    assert report["extra_in_dataset_count"] == 0


@pytest.mark.parametrize("source_flags", [
    {"is_active": False}, {"is_archived": True}, {"source_status": "Торги завершены"},
])
def test_closed_primary_must_be_absent_and_stale_points_still_fail(source_flags):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        active, closed = _mapped_lot("current"), _mapped_lot("former")
        canonical = CanonicalLot(canonical_key="former", title=closed.title)
        session.add_all([active, closed, canonical])
        session.flush()
        session.add(SourceLot(source_system=closed.source_system, external_id=closed.external_id,
                              canonical_lot_id=canonical.id, processed_lot_id=closed.id, **source_flags))
        session.flush()
        dataset = MapDataset(version="test-r15", is_current=True, status="ready",
                             point_count=1, tile_count=1, published_at=utc_now())
        session.add(dataset)
        session.flush()
        tile = MapTile(dataset_id=dataset.id, z=12, x=0, y=0, feature_count=1, etag="a" * 64,
                       payload_json={"features": [{"kind": "lot", "id": active.id}]})
        session.add(tile)
        session.commit()
        report = map_delivery_reconciliation_report(session)
        assert report["ok"] and report["db_eligible_count"] == 1
        tile.payload_json = {"features": [{"kind": "lot", "id": i} for i in (active.id, closed.id)]}
        tile.feature_count = dataset.point_count = 2
        session.commit()
        report = map_delivery_reconciliation_report(session)
        assert not report["ok"] and report["extra_in_dataset_count"] == 1
