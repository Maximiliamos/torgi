"""Anonymous reproduction of a parking unit misclassified as an address point."""
from sqlalchemy import select

from bankrotai.db import LotGeoSnapshot, ProcessedLot, SourceLot
from bankrotai.geo import CadastralObjectResult, apply_lot_geo_result
from bankrotai.logic import persist_lot
from bankrotai.services.geo_backfill import _cache_payload, _cached_result
from bankrotai.services.geo_parking_precision import REASON, parking_map_point_rejection
from bankrotai.services.map_property_eligibility import map_property_eligible, map_property_evidence_columns, map_source_join_condition
from bankrotai.services.map_builder import build_map_dataset
from bankrotai.services.sales_quality import scan
from bankrotai.db import utc_now
from test_gis_batch_persistence import make_lot, sessions
import pytest


ADDRESS = "Ярославская область, г. Ярославль, ул. Тестовая, д. 117, корп. 2, пом. 98"
BUILDING = "Ярославская область, г. Ярославль, ул. Тестовая, 117 к2"


def fixture(session, *, category="real_estate", title="Машино-место, площадь 14,1 кв. м"):
    lot = make_lot("torgi-russia:999999", "torgi-russia.ru")
    lot.title = title
    lot.description = f"{title}. Адрес объекта: {ADDRESS}"
    lot.address = ADDRESS
    lot.category = category
    lot.cadastral_number = None
    lot.raw_data = {"region_code": "76", "detail_identity_verified": True,
                    "detail_external_id": lot.external_id}
    lot.detail_level = "detail"
    row = persist_lot(session, lot)
    session.flush()
    return row, session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == row.id))


def result(source="photon", cadastre=None):
    return CadastralObjectResult(query=ADDRESS, address=BUILDING, source=source,
                                confidence="high", lat=57.62, lon=39.89, cadastral_number=cadastre)


@pytest.mark.parametrize("category", ["parking", "real_estate"])
@pytest.mark.parametrize("cached", [True, False])
def test_final_address_only_point_not_saved_for_exact_parking_unit(category, cached):
    factory = sessions()
    with factory() as session:
        row, _ = fixture(session, category=category)
        value = result()
        if cached:
            value = _cached_result(_cache_payload(value, observed_at=utc_now()))
        assert not apply_lot_geo_result(session, row, value)
        session.flush()
        assert value.error.endswith(REASON) and value.attempts[-1]["reason"] == REASON
        assert row.current_geo_lat is None and row.needs_geo_check
        assert session.scalar(select(LotGeoSnapshot)) is None


def test_existing_point_excluded_from_new_map_but_not_erased_or_sale_count_hidden():
    factory = sessions()
    with factory() as session:
        row, _ = fixture(session)
        row.current_geo_lat, row.current_geo_lon = 57.62, 39.89
        row.current_geo_source, row.current_geo_confidence = "photon", "high"
        row.needs_geo_check = False
        session.commit()
    with factory() as session:
        values = session.execute(select(*map_property_evidence_columns()).select_from(
            ProcessedLot).outerjoin(SourceLot, map_source_join_condition())).one()._mapping
        assert map_property_eligible(values)
        assert parking_map_point_rejection(values) == REASON
        from bankrotai.services.map_dataset_audit import _details
        assert _details(session, {session.scalar(select(ProcessedLot.id))}, "removed")[0]["current_evidence"] == REASON
        counts = scan(session)["counts"]["torgi-russia.ru"]
        assert counts["active"] == counts["geo_missing"] == counts["geo_validation"] == 1
    assert build_map_dataset(factory)["point_count"] == 0
    with factory() as session:
        row = session.scalar(select(ProcessedLot))
        assert (row.current_geo_lat, row.current_geo_lon) == (57.62, 39.89)
        assert row.current_geo_source == "photon" and not row.needs_geo_check


@pytest.mark.parametrize("title", ["Гараж", "Квартира и машино-место", "Машино-место и квартира",
                                     "Машино-место; квартира", "Машино-место, квартира"])
def test_whole_garage_or_mixed_subject_not_reclassified_as_parking_only(title):
    factory = sessions()
    with factory() as session:
        row, _ = fixture(session, category="parking", title=title)
        from bankrotai.services.geo_parking_precision import parking_result_rejection
        assert parking_result_rejection(row, result()) is None


def test_exclusive_audit_does_not_call_an_existing_bad_point_confirmed():
    from bankrotai.services.geo_loss_audit import classify
    for membership in (True, False):
        assert classify(dict(processed_lot_id=1, duplicate_of_id=None, processed_inactive=False,
                             has_geo=True, in_map=membership, map_exclusion=REASON)) == REASON


def test_unverified_identity_or_native_provider_not_blocked_by_new_specific_rule():
    from bankrotai.services.geo_parking_precision import parking_result_rejection
    factory = sessions()
    with factory() as session:
        row, source = fixture(session)
        # Native registry candidates remain subject to existing validation.
        assert parking_result_rejection(row, result("nspd", "76:23:010101:99")) is None
        source.raw_data = {"detail_identity_verified": True, "detail_external_id": "other"}
        assert parking_result_rejection(row, result()) is None


def test_independent_structured_asset_bundle_is_not_parking_only():
    from bankrotai.services.geo_parking_precision import parking_result_rejection
    with sessions()() as session:
        row, source = fixture(session)
        row.cadastral_numbers = ["76:23:010101:99", "76:23:010101:101"]
        source.raw_data = {**source.raw_data, "cadastral_numbers": row.cadastral_numbers}
        assert parking_result_rejection(row, result()) is None


@pytest.mark.parametrize("token,expected", [(True, True), ("true", False), (1, False), ("malformed", False),
                                            ({"flag": True}, False), ([], False), (None, False)])
def test_json_types_are_strict_and_safe_for_map_evidence(token, expected):
    with sessions()() as session:
        row, source = fixture(session)
        row.current_geo_lat, row.current_geo_lon = 57.62, 39.89
        row.current_geo_source = "photon"
        source.raw_data = {**source.raw_data, "detail_identity_verified": token}
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(source, "raw_data")
        session.flush()
        values = session.execute(select(*map_property_evidence_columns()).select_from(
            ProcessedLot).outerjoin(SourceLot, map_source_join_condition())).one()._mapping
        assert bool(parking_map_point_rejection(values)) is expected


def test_direct_map_statistics_list_limit_and_detail_match_tile_eligibility():
    from datetime import timedelta
    from bankrotai.services.map_view import build_map_lot_statistics, build_map_lots_response, build_map_lot_detail
    factory = sessions()
    with factory() as session:
        invalid, _ = fixture(session)
        invalid.current_geo_lat, invalid.current_geo_lon = 57.62, 39.89
        invalid.current_geo_source, invalid.current_geo_confidence = "photon", "high"
        invalid.last_update = utc_now()
        control = ProcessedLot(external_id="anonymous-control", source_system="example", title="Здание",
                               category="commercial_building", auction_status="active",
                               current_geo_lat=57.60, current_geo_lon=39.80,
                               current_geo_source="photon", current_geo_confidence="high",
                               last_update=utc_now() - timedelta(days=1))
        session.add(control)
        session.commit()
        stats = build_map_lot_statistics(session, city_slug=None)
        assert stats["total"] == 2 and stats["mapped_total"] == 1
        response = build_map_lots_response(session, city_slug=None, limit=1, statistics=stats)
        assert [row["id"] for row in response["items"]] == [control.id]
        assert not response["truncated"] and response["without_coordinates"] == 1
        detail = build_map_lot_detail(session, invalid.id)
        assert detail["lat"] is detail["lon"] is detail["geometry"] is None
        assert detail["geo_precision_reason"] == REASON and detail["confidence"] == "unknown"
        assert invalid.current_geo_lat == 57.62


@pytest.mark.parametrize("title", ["МАШИНОМЕСТО", "Продажа парковочного места", "ПАРКОВОЧНОЕ МеСтО"])
def test_reporting_title_prefilter_preserves_parking_decision(title):
    from bankrotai.services.geo_precision_reporting import geocoding_statistics

    with sessions()() as session:
        row, _ = fixture(session, title=title)
        row.current_geo_lat, row.current_geo_lon = 57.62, 39.89
        row.current_geo_source, row.current_geo_confidence = "photon", "high"
        row.needs_geo_check = False
        session.commit()
        evidence = session.execute(select(*map_property_evidence_columns()).select_from(
            ProcessedLot).outerjoin(SourceLot, map_source_join_condition())).one()._mapping
        assert geocoding_statistics(session)["precision_unverified"] == int(
            parking_map_point_rejection(evidence) == REASON
        )


def test_pending_geo_failure_counts_only_active_unlocated_rows():
    from bankrotai.db import GeoFailure
    from bankrotai.services.geo_precision_reporting import geocoding_statistics

    with sessions()() as db:
        lot, _ = fixture(db)
        lot.current_geo_lat = lot.current_geo_lon = None
        failure = GeoFailure(lot_id=lot.id, status="network_wait", error_message="offline")
        db.add(failure)
        db.commit()
        assert geocoding_statistics(db)["geocoding_failed"] == 1
        failure.status = "terminal"
        db.commit()
        stats = geocoding_statistics(db)
        assert stats["geocoding_failed"] == 0 and stats["geocoding_terminal"] == 1
        failure.status = "queued"
        lot.current_geo_lat, lot.current_geo_lon = 57.62, 39.89
        db.commit()
        assert geocoding_statistics(db)["geocoding_failed"] == 0
        lot.current_geo_lon = None
        lot.is_archived = True
        db.commit()
        stats = geocoding_statistics(db)
        assert stats["geocoding_failed"] == 0 and stats["unresolved_failure_records_all_lots"] == 1
