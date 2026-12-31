from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, LotGeoSnapshot
from bankrotai.domain import NormalizedLot
from bankrotai.logic import persist_lot


@pytest.fixture
def context():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = NormalizedLot(
            external_id="retention:1", source="fedresurs", source_system="fedresurs.ru",
            title="Земельный участок", description="Описание", category="land",
            region_slug="76", region_name="Ярославская область",
            address="Ярославль", cadastral_number="76:23:010101:1", vin=None,
            area=100, start_price=100, current_price=100, auction_status="active",
            lot_url="https://fedresurs.ru/biddings/1", source_url="https://fedresurs.ru/biddings/1",
            detail_level="detail", raw_data={},
        )
        record = persist_lot(session, lot)
        record.current_geo_lat, record.current_geo_lon = 57.63, 39.87
        record.current_geo_source, record.current_geo_confidence = "nspd", "high"
        record.current_geo_observed_at = datetime(2026, 12, 4, 10)
        record.needs_geo_check = False
        record.geo_input_hash = "old-input"
        snapshot = LotGeoSnapshot(
            lot_id=record.id, geo_source="nspd", geo_method="cadastral", geo_confidence="high",
            centroid_lat=57.63, centroid_lon=39.87, observed_at=record.current_geo_observed_at,
            metadata_json={
                "query": lot.cadastral_number, "cadastral_number": lot.cadastral_number,
                "verified_response_sha256": "a" * 64,
                "primary_source_url": "https://nspd.gov.ru/api/geoportal/v2/search/geoportal?query=76%3A23%3A010101%3A1",
                "primary_checked_at_utc": "2026-12-04T09:59:59+00:00",
            },
        )
        session.add(snapshot)
        session.commit()
        yield session, lot, record, snapshot
    engine.dispose()


def test_text_edit_keeps_exact_registry_point_and_original_observation(context):
    session, lot, record, snapshot = context
    lot.description = "Уточнён порядок осмотра и контакт организатора"
    lot.address = "г. Ярославль"
    updated = persist_lot(session, lot)
    assert updated.id == record.id
    assert (updated.current_geo_lat, updated.current_geo_lon) == (57.63, 39.87)
    assert updated.current_geo_observed_at == snapshot.observed_at
    assert updated.needs_geo_check and updated.geo_input_hash is None
    assert snapshot.metadata_json["primary_checked_at_utc"] == "2026-12-04T09:59:59+00:00"


def test_legacy_current_registry_point_requires_stored_registry_identity(context):
    session, lot, record, snapshot = context
    snapshot.metadata_json = {"query": lot.cadastral_number, "cadastral_number": lot.cadastral_number,
        "source": "nspd", "status": "GEOCODED", "info": {"Кадастровый номер": lot.cadastral_number}}
    session.commit()
    lot.description = "Новые сведения о порядке осмотра"
    updated = persist_lot(session, lot)
    assert updated.current_geo_lat == 57.63
    assert updated.current_geo_observed_at == snapshot.observed_at and updated.needs_geo_check


@pytest.mark.parametrize("change", [
    "cadastre", "missing_sha", "wrong_query", "foreign_host", "wrong_path", "credentials",
    "naive_time", "future_time", "wrong_point", "wrong_observation", "low_confidence",
    "address_source", "error", "wrong_region", "missing_point",
])
def test_spatial_changes_or_unproven_snapshots_still_clear_projection(context, change):
    session, lot, record, snapshot = context
    metadata = dict(snapshot.metadata_json)
    if change == "cadastre":
        lot.cadastral_number = "76:23:010101:2"
    elif change == "missing_sha":
        metadata.pop("verified_response_sha256")
    elif change == "wrong_query":
        metadata["query"] = "76:23:010101:2"
    elif change == "foreign_host":
        metadata["primary_source_url"] = metadata["primary_source_url"].replace("nspd.gov.ru", "example.com")
    elif change == "wrong_path":
        metadata["primary_source_url"] = metadata["primary_source_url"].replace("/api/geoportal/v2/search/geoportal", "/")
    elif change == "credentials":
        metadata["primary_source_url"] = metadata["primary_source_url"].replace("https://", "https://user:pass@")
    elif change == "naive_time":
        metadata["primary_checked_at_utc"] = "2026-12-04T09:59:59"
    elif change == "future_time":
        metadata["primary_checked_at_utc"] = "2026-12-05T09:59:59+00:00"
    elif change == "wrong_point":
        snapshot.centroid_lat = 58
    elif change == "wrong_observation":
        snapshot.observed_at = datetime(2026, 12, 3, 10)
    elif change == "low_confidence":
        snapshot.geo_confidence = "low"
    elif change == "address_source":
        record.current_geo_source = snapshot.geo_source = "photon"
    elif change == "error":
        metadata["error"] = "Registry refused this lookup"
    elif change == "wrong_region":
        record.region_code = "14"
    else:
        record.current_geo_lat = None
    snapshot.metadata_json = metadata
    session.commit()
    lot.description = "Изменён текст"
    updated = persist_lot(session, lot)
    assert updated.current_geo_lat is None and updated.current_geo_lon is None
    assert updated.needs_geo_check
    assert snapshot.centroid_lon == 39.87

@pytest.mark.parametrize("change", ["text", "cadastre", "region", "unverified", "extra_number"])
def test_batch_preserves_only_verified_same_object(context, change):
    from bankrotai.db import LotSyncRun
    from bankrotai.services.batch_persistence import persist_changed_lots_batch

    session, lot, record, snapshot = context
    session.add(LotSyncRun(id="batch", status="running", trigger_type="test", total_sources=1))
    lot.description = "Изменился порядок осмотра"
    if change == "cadastre":
        lot.cadastral_number = "76:23:010101:2"
    elif change == "region":
        lot.raw_data["region_code"] = "50"
    elif change == "unverified":
        snapshot.metadata_json = {}
    elif change == "extra_number":
        lot.raw_data["cadastral_numbers"] = ["76:23:010101:2"]
    session.commit()
    persist_changed_lots_batch(session, [lot], "batch")
    session.commit()
    assert record.needs_geo_check and record.geo_input_hash is None
    if change == "text":
        assert (record.current_geo_lat, record.current_geo_lon) == (57.63, 39.87)
        assert record.current_geo_observed_at == snapshot.observed_at
    else:
        assert record.current_geo_lat is None and record.current_geo_lon is None
        assert record.current_geo_observed_at is None


@pytest.mark.parametrize("reviewed", [False, True])
@pytest.mark.parametrize("change", ["text", "secondary_cadastre", "region_only"])
def test_single_refresh_retains_exact_point_only_for_unchanged_spatial_identity(context, reviewed, change):
    session, lot, record, snapshot = context
    if reviewed:
        record.review_status = "approved"
    if change == "text":
        lot.description = "Additional viewing information"
    elif change == "secondary_cadastre":
        lot.raw_data["cadastral_numbers"] = ["76:23:010101:1", "76:23:010101:2"]
    else:
        lot.raw_data["region_code"] = "50"
    session.commit()
    updated = persist_lot(session, lot)
    session.commit()
    assert updated.needs_geo_check and updated.geo_input_hash is None
    assert updated.review_status == ("approved" if reviewed else None)
    if change == "text":
        assert (updated.current_geo_lat, updated.current_geo_lon) == (57.63, 39.87)
        assert updated.current_geo_observed_at == snapshot.observed_at
    else:
        assert updated.current_geo_lat is None and updated.current_geo_lon is None
        assert updated.current_geo_observed_at is None
    assert snapshot.centroid_lat == 57.63


@pytest.mark.parametrize("reviewed", [False, True])
@pytest.mark.parametrize("geo_source", ["nspd", "manual"])
def test_canonical_region_code_alias_does_not_clear_point(context, reviewed, geo_source):
    session, lot, record, snapshot = context
    if reviewed:
        record.review_status = "approved"
    # Existing historic region code may include whitespace.
    record.region_code = " 76"
    record.current_geo_source = geo_source
    session.commit()
    lot.raw_data["region_code"] = "76"
    result = persist_lot(session, lot)
    session.commit()
    assert result.region_code == "76"
    assert result.current_geo_source == geo_source
    assert (result.current_geo_lat, result.current_geo_lon) == (57.63, 39.87)
    assert result.current_geo_observed_at == snapshot.observed_at


def test_reviewed_region_name_alias_preserves_exact_point(context):
    from bankrotai.regions import REGIONS_BY_CODE, normalize_region_code
    session, lot, record, snapshot = context
    record.review_status = "approved"
    session.commit()
    lot.region_name = REGIONS_BY_CODE["76"].aliases[0]
    assert lot.region_name != record.region_name
    assert normalize_region_code(lot.region_name) == "76"
    lot.description = "Updated description"
    result = persist_lot(session, lot)
    assert result.current_geo_lat == 57.63
    assert result.needs_geo_check and result.geo_input_hash is None


def test_conflicting_late_region_change_clears_manual_projection_not_history(context):
    session, lot, record, snapshot = context
    record.current_geo_source = "manual"
    snapshot.geo_source = "manual"
    snapshot.geo_method = "manual_override"
    session.commit()
    lot.raw_data["region_code"] = "14"
    result = persist_lot(session, lot)
    assert result.current_geo_lat is None and result.needs_geo_check
    assert snapshot.centroid_lat == 57.63 and snapshot.geo_source == "manual"


def test_batch_region_name_alias_retains_verified_point(context):
    from bankrotai.db import LotSyncRun
    from bankrotai.regions import REGIONS_BY_CODE
    from bankrotai.services.batch_persistence import persist_changed_lots_batch
    session, lot, record, snapshot = context
    session.add(LotSyncRun(id="batch", status="running", trigger_type="test", total_sources=1))
    lot.region_name = REGIONS_BY_CODE["76"].aliases[0]
    lot.description = "Refreshed text"
    session.commit()
    persist_changed_lots_batch(session, [lot], "batch")
    session.commit()
    assert record.current_geo_lat == 57.63
    assert record.current_geo_observed_at == snapshot.observed_at
    assert record.needs_geo_check and record.geo_input_hash is None


def test_unrecognized_region_alias_is_not_proven_equal():
    from bankrotai.services.geo_cadastral_retention import same_region_value
    assert not same_region_value("76", "unknown-name")
    assert not same_region_value("unknown-old", "unknown-new")
    assert not same_region_value("76", "14")
