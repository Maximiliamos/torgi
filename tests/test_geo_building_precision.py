from copy import deepcopy

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.pool import StaticPool

from bankrotai.db import Base, CanonicalLot, GeoFailure, LotGeoSnapshot, MapDataset, MapTile, ProcessedLot, SourceLot
from bankrotai.geo import CadastralObjectResult
from bankrotai.services.geo_backfill import GeoWorkItem, _save_geo_item, _work_key, geocoding_progress
from bankrotai.services.geo_save_guard import save_geo_item_isolated
from bankrotai.services.map_builder import POINT_ZOOM, build_map_dataset, map_source_fingerprint
from bankrotai.services.map_runtime import _point_from_legacy_feature, _point_from_yandex_feature
from bankrotai.services.map_view import build_map_lot_detail, build_map_lots_response

CASES = [
    ("7323359", "01", "Республика Адыгея", "п. Новая Адыгея",
     "ул. Бжедугская", "Бжедугская улица", "47 корпус 3", "47 к3", "Новая Адыгея",
     "Адыгея", "W", 1372398694, 45.0145257, 38.9193715),
    ("7381489", "78", "Санкт-Петербург", "п. Парголово",
     "ул. Фёдора Абрамова", "улица Фёдора Абрамова", "20 корпус 1", "20 к1", "Парголово",
     "Санкт-Петербург", "R", 7026237, 60.0809455, 30.3408283),
]


def make_factory():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


def seed(session, case, *, commit=True):
    ident, region, name, locality, street, native_street, house, native_house, city, state, typ, osm_id, lat, lon = case
    address = f"{name}, {locality}, {street}, д. {house}"
    subject = "Недвижимое имущество (однокомнатная квартира)" if ident == "7323359" else "Квартира"
    title = f"{subject}, расположенная по адресу: {address}"
    lot = ProcessedLot(
        external_id="torgi-russia:" + ident, source="torgi-russia", source_system="torgi-russia.ru",
        title=title, description=title, category="real_estate", auction_status="active",
        region_code=region, region_name=name, address=address, needs_geo_check=True,
    )
    session.add(lot)
    session.flush()
    canonical = CanonicalLot(canonical_key="building-" + ident, title=title, category="real_estate", region_code=region)
    session.add(canonical)
    session.flush()
    source = SourceLot(
        canonical_lot_id=canonical.id, processed_lot_id=lot.id, external_id=lot.external_id,
        source_system=lot.source_system, title=lot.title, description=lot.description,
        address=lot.address, region_code=region, category=lot.category, is_active=True, is_archived=False,
        source_status="active", raw_data={"detail_identity_verified": True, "detail_external_id": lot.external_id},
    )
    failure = GeoFailure(lot_id=lot.id, status="queued", error_message="await exact building evidence")
    session.add_all([source, failure])
    if commit:
        session.commit()
    else:
        session.flush()
    # OSM building class value is synthetic; the two public native identities
    # and locators were observed, but the retained sanitized response omitted the value.
    feature = {"properties": {"countrycode": "RU", "osm_key": "building", "osm_value": "residential",
                   "osm_type": typ, "osm_id": osm_id, "type": "house", "state": state,
                   "city": city, "street": native_street, "housenumber": native_house},
               "geometry": {"type": "Point", "coordinates": [lon, lat]}}
    result = CadastralObjectResult(query=address, source="photon", confidence="high",
        address=f"{city}, {native_street}, {native_house}, {state}", lat=lat, lon=lon,
        info={"photon_native_feature": feature, "photon_building_unique": True})
    return lot, source, result


@pytest.mark.parametrize("case", CASES)
def test_exact_two_house_points_are_explicitly_building_only(case):
    factory = make_factory()
    with factory() as session:
        lot, source, result = seed(session, case)
        assert _save_geo_item(session, lot, result) == (True, "photon_building")
        session.commit()
        snapshot = session.scalar(select(LotGeoSnapshot))
        assert snapshot is not None
        assert snapshot.geo_source == "photon" and snapshot.geo_method == "address"
        assert snapshot.geo_confidence == lot.current_geo_confidence == "building"
        assert snapshot.metadata_json["cadastral_number"] is None
        assert snapshot.metadata_json["info"]["provider_confidence"] == "high"
        assert snapshot.metadata_json["info"]["building_source_lot_id"] == source.id
        assert snapshot.metadata_json["info"]["photon_native_feature"]["properties"]["osm_id"] == case[11]
        assert not lot.needs_geo_check
        progress = geocoding_progress(session)
        assert progress["all_sales_building_only"] == 1
        assert progress["geocoded"] == 1 and progress["eligible_now"] == 0
        from bankrotai.services.geo_cadastral_retention import _verified_snapshot
        assert not _verified_snapshot(lot, snapshot)
        detail = build_map_lot_detail(session, lot.id)
        assert detail["geo_precision"] == "building"
        viewport = build_map_lots_response(session, city_slug=None, west=result.lon - 0.1, east=result.lon + 0.1,
            south=result.lat - 0.1, north=result.lat + 0.1, limit=10, defer_statistics=True)
        assert viewport["items"][0]["geo_precision"] == "building"
        before = map_source_fingerprint(session)
        lot.current_geo_confidence = "high"
        session.flush()
        assert map_source_fingerprint(session) != before
        session.rollback()
        assert lot.current_geo_confidence == "building"
    built = build_map_dataset(factory)
    assert built["point_count"] == 1 and built["promotion_status"] == "published"
    with factory() as session:
        tile = session.scalar(select(MapTile).where(MapTile.z == POINT_ZOOM))
        legacy = tile.payload_json["features"][0]
        native = tile.payload_json["yandex"]["features"][0]
        assert legacy["geo_precision"] == native["properties"]["geo_precision"] == "building"
        assert "Дом подтверждён" in native["properties"]["hintContent"]
        assert _point_from_legacy_feature(legacy).as_payload_point()["geo_precision"] == "building"
        assert _point_from_yandex_feature(native).as_payload_point()["geo_precision"] == "building"


@pytest.mark.parametrize("bad", [
    "missing_source", "wrong_identity", "mixed", "title_kn", "field_kn", "property_address",
    "missing_feature", "wrong_house", "wrong_region", "wrong_type", "wrong_coords", "old_point", "medical",
    "not_house", "ancillary", "substring_locality", "geometry", "boundary", "terminal", "mixed_units", "official_rent",
    "mixed_car", "mixed_numeric_units", "nested_kn", "nested_kn_key", "blank_osm_value", "parking_marker",
])
def test_no_building_save_on_invalid_current_proof(bad):
    factory = make_factory()
    with factory() as session:
        lot, source, result = seed(session, CASES[0])
        f = result.info["photon_native_feature"]
        if bad == "missing_source":
            session.delete(source)
        elif bad == "wrong_identity":
            source.raw_data = {"detail_identity_verified": True, "detail_external_id": "other"}
        elif bad == "mixed":
            lot.title += " и земельный участок"
            source.title = lot.title
        elif bad == "title_kn":
            lot.title += " Кадастровый номер 01:01:1234567:123"
            source.title = lot.title
        elif bad == "field_kn":
            lot.cadastral_number = "01:01:1234567:123"
        elif bad == "property_address":
            source.address += " другой объект"
        elif bad == "medical":
            lot.title = source.title = "Автоматический иммунохемилюминесцентный анализатор"
            result.confidence = "building"
        elif bad == "missing_feature":
            result.info = {}
        elif bad == "wrong_house":
            f["properties"]["housenumber"] = "47 к2"
        elif bad == "wrong_region":
            f["properties"]["state"] = "Краснодарский край"
        elif bad == "wrong_type":
            f["properties"]["osm_key"] = "amenity"
        elif bad == "not_house":
            f["properties"]["type"] = "street"
        elif bad == "ancillary":
            f["properties"]["osm_value"] = "garage"
        elif bad == "substring_locality":
            f["properties"]["city"] += " район"
        elif bad == "geometry":
            result.geometry_json = {"type": "Polygon", "coordinates": []}
        elif bad == "boundary":
            result.has_boundary = True
        elif bad == "terminal":
            source.source_status = "closed"
        elif bad == "mixed_units":
            lot.title += ", нежилое помещение"
            source.title = lot.title
        elif bad == "mixed_car":
            lot.title = source.title = lot.title + "; автомобиль"
        elif bad == "mixed_numeric_units":
            lot.title = source.title = lot.title + " и 2 квартиры"
        elif bad == "nested_kn":
            source.raw_data = {**source.raw_data, "raw": {"lotDescription": "Кадастровый номер 01:01:1234567:123"}}
        elif bad == "nested_kn_key":
            source.raw_data = {**source.raw_data, "raw": {"objects": {"01:01:1234567:123": "claimed object"}}}
        elif bad == "blank_osm_value":
            f["properties"]["osm_value"] = " "
        elif bad == "parking_marker":
            # An anonymized parking-in-building locator is not proof of a parking stall.
            lot.title = source.title = "Машино-место, площадь 14.1 кв.м"
            result.confidence = "building"
        elif bad == "official_rent":
            source.raw_data = {**source.raw_data, "raw": {"typeTransaction": {"code": "RENT"}}}
        elif bad == "wrong_coords":
            f["geometry"]["coordinates"][0] += 0.1
        elif bad == "old_point":
            lot.current_geo_lat, lot.current_geo_lon = 45.0, 38.9
        session.flush()
        prior = (lot.current_geo_lat, lot.current_geo_lon)
        success, _reason = _save_geo_item(session, lot, result)
        assert not success
        assert (lot.current_geo_lat, lot.current_geo_lon) == prior
        assert session.scalar(select(LotGeoSnapshot)) is None
        from bankrotai.services.geo_backfill import _classify_geo_failure
        assert _classify_geo_failure(result) == "validation"


def test_stale_work_key_does_not_save_building():
    factory = make_factory()
    with factory() as s:
        lot, source, result = seed(s, CASES[0])
        item = GeoWorkItem(lot.id, None, None, lot.address, lot.title, lot.description,
                           lot.region_name, lot.region_code, source_system=lot.source_system,
                           external_id=lot.external_id, category=lot.category)
        key = _work_key(item)
        lot.address = lot.address.replace("47 корпус 3", "47 корпус 4")
        s.commit()
    assert save_geo_item_isolated(factory, key, item, {key: result}) == (False, "geo_input_changed")
    with factory() as s:
        assert s.scalar(select(LotGeoSnapshot)) is None


def test_legacy_unmarked_confidence_not_backfilled():
    factory = make_factory()
    with factory() as session:
        lot, _source, result = seed(session, CASES[0])
        lot.current_geo_lat, lot.current_geo_lon = result.lat, result.lon
        lot.current_geo_source = "photon"
        lot.current_geo_confidence = "high"
        session.commit()
        detail = build_map_lot_detail(session, lot.id)
        assert "geo_precision" not in detail
        assert geocoding_progress(session)["all_sales_building_only"] == 0
        result = deepcopy(result)
        result.info = {}
        assert _save_geo_item(session, lot, result)[0] is False


def test_local_photon_wrapper_carries_native_proof_without_external_fallback(monkeypatch):
    from bankrotai.geo import CADASTRAL_GEOCODER, NOMINATIM_GEOCODER, PHOTON_GEOCODER
    from bankrotai.services.geo_feature_precision import photon_result
    factory = make_factory()
    with factory() as session:
        lot, _source, result = seed(session, CASES[1])
        feature = result.info["photon_native_feature"]
        monkeypatch.setattr(PHOTON_GEOCODER, "geocode", lambda address: photon_result(feature, 10, "20к1", native_building_unique=True))
        monkeypatch.setattr(NOMINATIM_GEOCODER, "geocode", lambda _: pytest.fail("external fallback"))
        native = CADASTRAL_GEOCODER.search_by_address(lot.address, allow_nominatim=False)
        assert native.source == "photon"
        assert native.info["photon_native_feature"] == feature
        assert _save_geo_item(session, lot, native) == (True, "photon_building")


def test_building_snapshot_not_inherited_across_publications():
    from bankrotai.logic import _promote_active_projection
    factory = make_factory()
    with factory() as session:
        old, _source, result = seed(session, CASES[1])
        new, _other, _result = seed(session, CASES[0])
        assert _save_geo_item(session, old, result)[0]
        session.commit()
        new.duplicate_of_id = old.id
        old.is_archived = True
        _promote_active_projection(session, archived_primary=old, active_projection=new)
        session.flush()
        assert new.current_geo_lat is None and new.current_geo_lon is None
        assert new.needs_geo_check and new.geo_input_hash is None
        assert session.scalar(select(LotGeoSnapshot).where(LotGeoSnapshot.lot_id == new.id)) is None


def test_stale_building_snapshot_not_shown_by_detail():
    from datetime import timedelta
    factory = make_factory()
    with factory() as session:
        lot, _source, result = seed(session, CASES[0])
        assert _save_geo_item(session, lot, result)[0]
        session.commit()
        lot.current_geo_observed_at += timedelta(seconds=1)
        session.flush()
        detail = build_map_lot_detail(session, lot.id)
        assert "geo_precision" not in detail and detail["lat"] is None


@pytest.mark.parametrize("tamper", ["deleted", "wrong_source", "wrong_input_hash", "wrong_snapshot_method",
                                   "wrong_native_point", "malformed_native_point", "wrong_native_street", "wrong_native_state", "wrong_native_house",
                                   "blank_native_value", "malformed_source_bool", "string_source_bool", "numeric_source_bool",
                                   "malformed_unique_bool", "string_unique_bool", "nested_raw_kn",
                                   "nested_raw_mixed", "nested_raw_multi_units", "changed_raw_key",
                                   "source_title", "terminal_source", "later_invalid_snapshot"])
def test_invalid_building_projection_excluded_from_api_fingerprint_and_coverage(tamper):
    factory = make_factory()
    with factory() as session:
        lot, owner, result = seed(session, CASES[0])
        assert _save_geo_item(session, lot, result)[0]
        session.commit()
        id_ = lot.id
        before = map_source_fingerprint(session) if tamper in {"deleted", "wrong_input_hash"} else None
        snap = session.scalar(select(LotGeoSnapshot))
        assert snap is not None
        if tamper == "deleted":
            session.delete(snap)
        elif tamper == "wrong_source":
            snap.metadata_json = {**snap.metadata_json, "source_identity": {
                "source_system": lot.source_system, "external_id": "other publication"}}
        elif tamper == "wrong_input_hash":
            lot.geo_input_hash = "0" * 64
        elif tamper == "wrong_snapshot_method":
            snap.geo_method = "cadastral"
        elif tamper == "wrong_native_point":
            data = deepcopy(snap.metadata_json)
            data["info"]["photon_native_feature"]["geometry"]["coordinates"][0] += 0.01
            snap.metadata_json = data
        elif tamper == "malformed_native_point":
            data = deepcopy(snap.metadata_json)
            data["info"]["photon_native_feature"]["geometry"]["coordinates"][0] = "invalid"
            snap.metadata_json = data
        elif tamper in {"wrong_native_street", "wrong_native_state", "wrong_native_house", "blank_native_value"}:
            data = deepcopy(snap.metadata_json)
            field, replacement = {"wrong_native_street": ("street", "ул. Иная"),
                "wrong_native_state": ("state", "Краснодарский край"),
                "wrong_native_house": ("housenumber", "999"), "blank_native_value": ("osm_value", "")}[tamper]
            data["info"]["photon_native_feature"]["properties"][field] = replacement
            snap.metadata_json = data
        elif tamper in {"malformed_source_bool", "string_source_bool", "numeric_source_bool"}:
            value = {"malformed_source_bool": "garbage", "string_source_bool": "true", "numeric_source_bool": 1}[tamper]
            owner.raw_data = {**owner.raw_data, "detail_identity_verified": value}
            flag_modified(owner, "raw_data")  # Python True == 1; force actual JSON tamper.
        elif tamper in {"malformed_unique_bool", "string_unique_bool"}:
            data = deepcopy(snap.metadata_json)
            data["info"]["photon_building_unique"] = "garbage" if tamper == "malformed_unique_bool" else "true"
            snap.metadata_json = data
        elif tamper == "nested_raw_kn":
            owner.raw_data = {**owner.raw_data, "raw": {"lotDescription": "Кадастровый номер 01:01:1234567:123"}}
        elif tamper in {"nested_raw_mixed", "nested_raw_multi_units"}:
            value = "Квартира; автомобиль" if tamper == "nested_raw_mixed" else "Квартира и 2 квартиры"
            owner.raw_data = {**owner.raw_data, "raw": {"lotDescription": value}}
        elif tamper == "changed_raw_key":
            owner.raw_data = {**owner.raw_data, "transport_metadata": "new evidence"}
        elif tamper == "source_title":
            owner.title += " изменилось описание объекта"
        elif tamper == "terminal_source":
            owner.source_status = "closed"
        elif tamper == "later_invalid_snapshot":
            session.add(LotGeoSnapshot(lot_id=lot.id, geo_source="photon", geo_method="address",
                geo_confidence="building", observed_at=snap.observed_at, centroid_lat=snap.centroid_lat,
                centroid_lon=snap.centroid_lon, metadata_json={}))
        session.commit()
        detail = build_map_lot_detail(session, id_)
        assert "geo_precision" not in detail and detail["lat"] is None
        from bankrotai.services.geo_building_projection import public_geo_projection_condition
        assert session.scalar(select(ProcessedLot.id).where(
            ProcessedLot.id == id_, public_geo_projection_condition())) is None
        if before is not None:
            viewport = build_map_lots_response(session, city_slug=None, west=result.lon - 0.1, east=result.lon + 0.1,
                south=result.lat - 0.1, north=result.lat + 0.1, limit=10, defer_statistics=True)
            assert viewport["returned"] == 0
            progress = geocoding_progress(session)
            assert progress["all_sales_building_only"] == 0
            assert progress["all_sales_with_coordinates"] == 0
            assert progress["eligible_now"] == 0
            assert progress["all_sales_building_unverified"] == 1
            assert map_source_fingerprint(session) != before


def test_unrelated_source_timestamp_does_not_invalidate_raw_building_proof():
    from datetime import timedelta
    from bankrotai.services.geo_building_projection import public_geo_projection_condition

    factory = make_factory()
    with factory() as session:
        lot, owner, result = seed(session, CASES[0])
        assert _save_geo_item(session, lot, result)[0]
        session.commit()
        owner.last_seen_at += timedelta(hours=1)
        session.commit()
        assert session.scalar(select(ProcessedLot.id).where(
            ProcessedLot.id == lot.id, public_geo_projection_condition())) == lot.id


def test_stock_identical_ingestion_metadata_refresh_preserves_building_proof():
    from datetime import datetime, timezone
    from bankrotai.services.geo_building_projection import public_geo_projection_condition
    from bankrotai.services.source_verification_metadata import ingestion_metadata

    factory = make_factory()
    with factory() as session:
        lot, owner, result = seed(session, CASES[0])
        original = dict(owner.raw_data)
        owner.raw_data = ingestion_metadata(original, original,
            run_id="12345678-1234-4234-8234-123456789abc", observed_at=datetime(2027, 1, 1, tzinfo=timezone.utc))
        session.commit()
        assert _save_geo_item(session, lot, result)[0]
        session.commit()
        query = select(ProcessedLot.id).where(ProcessedLot.id == lot.id, public_geo_projection_condition())
        assert session.scalar(query) == lot.id
        owner.raw_data = ingestion_metadata(original, owner.raw_data,
            run_id="12345678-1234-4234-8234-123456789def", observed_at=datetime(2027, 1, 2, 12, 31, 45, 123456, tzinfo=timezone.utc))
        session.commit()
        assert session.scalar(query) == lot.id
        assert not lot.needs_geo_check
        refreshed = dict(owner.raw_data)
        for invalid in ({"ingestion_run_id": "Квартира; автомобиль"},
                        {"ingestion_observed_at": {"lotDescription": "Квартира и 2 квартиры"}},
                        {"ingestion_run_id": None}, {"ingestion_observed_at": 20270101},
                        {"ingestion_observed_at": "2027-99-01T00:00:00+00:00"},
                        {"raw": {"ingestion_observed_at": "2027-01-01T00:00:00+00:00"}},
                        {"raw": {"ingestion_run_id": "Квартира; автомобиль"}}):
            owner.raw_data = {**refreshed, **invalid}
            session.commit()
            assert session.scalar(query) is None
        owner.raw_data = refreshed
        session.commit()
        assert session.scalar(query) == lot.id


def test_invalid_building_proof_cannot_replace_working_published_dataset():
    factory = make_factory()
    with factory() as session:
        lot, _owner, result = seed(session, CASES[0])
        assert _save_geo_item(session, lot, result)[0]
        session.commit()
    built = build_map_dataset(factory)
    assert built["promotion_status"] == "published"
    with factory() as session:
        snap = session.scalar(select(LotGeoSnapshot))
        session.delete(snap)
        session.commit()
    rejected = build_map_dataset(factory)
    assert rejected["promotion_status"] == "rejected" and rejected["point_count"] == 0
    with factory() as session:
        current = session.scalar(select(MapDataset).where(MapDataset.is_current.is_(True)))
        assert current.id == built["current_dataset_id"]


def test_stock_photon_ambiguity_never_supplies_building_native_proof(monkeypatch):
    from unittest.mock import Mock
    from bankrotai import geo
    factory = make_factory()
    with factory() as session:
        lot, _source, result = seed(session, CASES[0])
        one = result.info["photon_native_feature"]
        two = deepcopy(one)
        two["properties"]["osm_id"] += 1
        two["geometry"]["coordinates"][0] += 0.0001
        response = Mock()
        response.json.return_value = {"features": [one, two]}
        monkeypatch.setattr(geo, "require_provider", lambda *args, **kwargs: None)
        monkeypatch.setattr(geo, "record_provider_success", lambda *args, **kwargs: None)
        monkeypatch.setattr(geo.requests, "get", Mock(return_value=response))
        geocoder = geo.PhotonGeocoder("http://photon.test")
        legacy = geocoder.geocode(lot.address)
        assert legacy is not None
        assert "photon_native_feature" not in legacy
        # Existing non-unit semantics remain intact; building precision cannot
        # be certified/saved from a tie, not even with high confidence.
        monkeypatch.setattr(geo.PHOTON_GEOCODER, "geocode", lambda _: legacy)
        candidate = geo.CADASTRAL_GEOCODER.search_by_address(lot.address, allow_nominatim=False)
        assert _save_geo_item(session, lot, candidate)[0] is False
        assert session.scalar(select(LotGeoSnapshot)) is None
        response.json.return_value = {"features": [one, deepcopy(one)]}
        unique = geocoder.geocode(lot.address)
        assert unique is not None and unique["photon_native_feature"] == one
