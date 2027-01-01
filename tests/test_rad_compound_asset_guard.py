"""Synthetic exact native RAD cards; no real source text or provider request."""
from datetime import datetime
import json

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, GeoFailure, LotGeoSnapshot, ProcessedLot, SourceLot, utc_now
from bankrotai.geo import CadastralObjectResult, apply_lot_geo_result
from bankrotai.services.geo_save_guard import final_geo_result_allowed
from bankrotai.services.rad_compound_asset_guard import (
    explicit_complex_buildings, verified_rad_compound_geo_reason,
)

LAND = "76:23:010101:1001"
A = "76:23:010101:1002"
B = "76:23:010101:1003"
T = "Имущественный комплекс"
LAND_CLAUSE = f"Земельный участок, кадастровый номер {LAND}"
A_CLAUSE = f"Нежилое здание, кадастровый номер {A}"
B_CLAUSE = f"Здание, кадастровый номер {B}"
COMPOUND = "; ".join((T, LAND_CLAUSE, A_CLAUSE, B_CLAUSE))
ADDR = "Ярославская область, г. Ярославль, ул. Тестовая, д. 10"
URL = "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=123456"
POLYGON = {"type": "Polygon", "coordinates": [[[39.7, 57.5], [39.9, 57.5], [39.9, 57.7], [39.7, 57.7], [39.7, 57.5]]]}


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    engine.dispose()


def card(s, description=COMPOUND, *, title=T, source_system="lot-online.ru", receipt=True, url=URL):
    p = ProcessedLot(
        source_system=source_system, external_id="lot-online:123456",
        title=title, description=description, category="land", region_code="76",
        cadastral_number=LAND, cadastral_numbers=[LAND], address=ADDR,
        auction_status="active", review_status="approved", rating=9.0,
    )
    c = CanonicalLot(canonical_key="synthetic-rad-bundle", title=title, category="land")
    s.add_all([p, c])
    s.flush()
    source = SourceLot(
        processed_lot_id=p.id, canonical_lot_id=c.id, source_system=source_system,
        external_id=p.external_id, title=title, description=description,
        category="land", region_code="76", cadastral_number=LAND, address=ADDR,
        is_active=True, is_archived=False, source_url=url, lot_url=url,
        raw_data={"detail_identity_verified": receipt, "detail_external_id": p.external_id,
                  "cadastral_numbers": [LAND], "url": url},
    )
    s.add(source)
    s.flush()
    return p, source


def point(provider="nspd"):
    return CadastralObjectResult(
        query=LAND if provider == "nspd" else ADDR,
        cadastral_number=LAND if provider == "nspd" else None,
        address=ADDR, lat=57.6, lon=39.8, source=provider, confidence="high",
        geometry_json=POLYGON if provider == "nspd" else None,
        has_boundary=provider == "nspd",
    )


@pytest.mark.parametrize("provider", ["nspd", "photon", "source_coordinates"])
def test_exact_native_multibuilding_card_never_persists_one_automatic_point(session, provider):
    p, source = card(session)
    assert explicit_complex_buildings(p.title, p.description) == frozenset({A, B})
    value = point(provider)
    assert final_geo_result_allowed(p, value)  # former scalar/address-only guard was insufficient
    assert verified_rad_compound_geo_reason(p, source, value) == "rad_compound_publication_point_mismatch"
    assert not apply_lot_geo_result(session, p, value)
    assert p.current_geo_lat is None and p.current_geo_lon is None and p.needs_geo_check
    assert p.review_status == "approved" and p.rating == 9.0
    assert p.cadastral_number == LAND and p.cadastral_numbers == [LAND]
    assert session.scalar(select(func.count()).select_from(LotGeoSnapshot)) == 0
    assert value.attempts[-1]["reason"] == "rad_compound_publication_point_mismatch"
    assert value.error == "validation:rad_compound_publication_point_mismatch"
    from bankrotai.services.geo_backfill import _classify_geo_failure
    assert _classify_geo_failure(value) == "validation"


@pytest.mark.parametrize("reference", [
    f"Смежное здание, кадастровый номер {B}",
    f"Залог нежилого здания, кадастровый номер {B}",
    f"Ограничение права на здание, кадастровый номер {B}",
    f"Здания, кадастровые номера {A}, {B}",
    A_CLAUSE,
    B_CLAUSE + ", не входит в состав лота",
    B_CLAUSE + ", не является предметом торгов",
    B_CLAUSE + ", приведено справочно",
])
def test_single_primary_building_and_references_are_not_a_proven_bundle(session, reference):
    description = "; ".join((T, LAND_CLAUSE, A_CLAUSE, reference))
    p, source = card(session, description)
    assert len(explicit_complex_buildings(p.title, p.description)) < 2
    assert verified_rad_compound_geo_reason(p, source, point()) is None
    assert apply_lot_geo_result(session, p, point())
    assert p.current_geo_lat == 57.6
    assert session.scalar(select(func.count()).select_from(LotGeoSnapshot)) == 1


@pytest.mark.parametrize("variant", ["nonRAD", "unverified", "foreign_url", "mismatched_description", "noncomplex_title"])
def test_narrow_scope_does_not_claim_unproven_native_composition(session, variant):
    p, source = card(session,
        title="Продажа здания" if variant == "noncomplex_title" else T,
        source_system="another.example" if variant == "nonRAD" else "lot-online.ru",
        receipt=variant != "unverified",
        url="https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=99999"
            if variant == "foreign_url" else URL)
    if variant == "mismatched_description":
        source.description = "; ".join((T, LAND_CLAUSE, A_CLAUSE))
    assert verified_rad_compound_geo_reason(p, source, point()) is None


def test_manual_review_and_existing_history_are_not_destroyed(session):
    p, source = card(session)
    p.current_geo_lat, p.current_geo_lon = 57.61, 39.81
    p.current_geo_source = "nspd"
    p.current_geo_observed_at = datetime(2026, 12, 1)
    assert not apply_lot_geo_result(session, p, point())
    assert (p.current_geo_lat, p.current_geo_lon) == (57.61, 39.81)
    assert session.scalar(select(func.count()).select_from(LotGeoSnapshot)) == 0
    assert verified_rad_compound_geo_reason(p, source, point("manual")) is None
    assert apply_lot_geo_result(session, p, point("manual"))
    assert session.scalar(select(func.count()).select_from(LotGeoSnapshot)) == 1

@pytest.mark.parametrize("separator", ["; ", "\n"])
def test_detached_explicit_exclusion_does_not_prove_second_building(session, separator):
    description = COMPOUND + separator + "не входит в состав лота"
    p, source = card(session, description)
    assert explicit_complex_buildings(p.title, p.description) == frozenset({A})
    assert verified_rad_compound_geo_reason(p, source, point()) is None
    assert apply_lot_geo_result(session, p, point())


def test_detached_singular_exclusion_preserves_two_other_proven_buildings(session):
    third = "76:23:010101:1004"
    description = COMPOUND + "; не входит в состав лота; Здание, кадастровый номер " + third
    p, source = card(session, description)
    assert explicit_complex_buildings(p.title, p.description) == frozenset({A, third})
    assert verified_rad_compound_geo_reason(p, source, point()) == "rad_compound_publication_point_mismatch"
    assert not apply_lot_geo_result(session, p, point())


@pytest.mark.parametrize("detached", ["не входят в состав лота", "не входит в состав лота и другое имущество"])
def test_ambiguous_detached_exclusion_cannot_prove_bundle(session, detached):
    description = COMPOUND + "; " + detached
    p, source = card(session, description)
    assert not explicit_complex_buildings(p.title, p.description)
    assert verified_rad_compound_geo_reason(p, source, point()) is None


def test_successful_fallback_then_final_native_rejection_is_not_network_wait(session):
    from bankrotai.services.geo_backfill import _save_geo_item

    p, _ = card(session)
    value = point("photon")
    value.attempts = [
        {"source": "nspd", "valid": False, "reason": "connection_error", "operational": True},
        {"source": "photon", "valid": True, "reason": "validated"},
    ]
    saved, reason = _save_geo_item(session, p, value)
    session.flush()
    assert not saved and reason == "source_input_identity:rad_compound_publication_point_mismatch"
    failure = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == p.id))
    assert failure is not None and failure.status != "network_wait"
    assert failure.attempt_count == 1
    assert json.loads(failure.error_message)["classification"] == "validation"
    assert p.current_geo_lat is None
    assert session.scalar(select(func.count()).select_from(LotGeoSnapshot)) == 0


def test_real_final_network_failure_is_not_masked_by_earlier_native_rejection():
    from bankrotai.services.geo_backfill import _classify_geo_failure

    value = point("photon")
    value.attempts = [{"source": "nspd", "valid": False, "reason": "connection_error", "operational": True}]
    assert _classify_geo_failure(value) == "operational"
    value.error = "validation:rad_compound_publication_point_mismatch"
    value.attempts = [
        {"source": "source_input_identity", "valid": False,
         "reason": "rad_compound_publication_point_mismatch"},
        {"source": "nspd", "valid": False, "reason": "connection_error", "operational": True},
    ]
    assert _classify_geo_failure(value) == "operational"


def test_ik12_reports_actual_final_native_rejection_not_validated(session, monkeypatch):
    from bankrotai.services import geo_backfill

    p, _ = card(session)
    lot_id = p.id
    session.add(GeoFailure(
        lot_id=lot_id, status="queued", attempt_count=6,
        error_message=json.dumps({"error": "No validated coordinates", "attempts": [
            {"source": "nspd_cadastral", "valid": False, "reason": "no_coordinates"}]}),
        last_failed_at=utc_now(), next_retry_at=utc_now(),
    ))
    session.commit()
    engine = session.get_bind()
    candidate = point("ik12_cadastral")
    candidate.query = candidate.cadastral_number = LAND
    monkeypatch.setattr(geo_backfill.IK12_GEOCODER, "search_by_cadastral_number", lambda _kn: candidate)
    result = geo_backfill.recover_nspd_failures_with_ik12(lambda: Session(engine), limit=1)
    assert result["processed"] == result["failed"] == 1
    assert result["recovered"] == 0
    assert result["failure_reasons"] == {"source_input_identity:rad_compound_publication_point_mismatch": 1}
    session.expire_all()
    existing = session.scalar(select(GeoFailure).where(GeoFailure.lot_id == lot_id))
    assert existing is not None and existing.attempt_count == 6 and existing.status == "queued"
    assert session.get(ProcessedLot, lot_id).current_geo_lat is None
