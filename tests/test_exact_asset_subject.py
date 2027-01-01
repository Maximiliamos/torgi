from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, GeoFailure, ProcessedLot, SourceLot
from bankrotai.domain import NormalizedLot
from bankrotai.services.exact_asset_subject import (
    normalize_exact_apartment_detail,
    torgi_russia_medical_equipment,
    unsafe_asset_geo_reason,
)
from bankrotai.services.geo_save_guard import final_geo_result_allowed
from bankrotai.services.map_property_eligibility import map_property_eligible
from bankrotai.services.real_estate_filter import is_real_estate_lot
from bankrotai.services.source_detail_geo_repair import repair_source_details_for_geo
from bankrotai.services.source_eligibility_evidence import exclusion_reason

LOCATION = "Местонахождение: г. Москва, ул. Скотопрогонная, дом 35, стр. 2"
ANALYZER = "Автоматический иммунохемилюминесцентный анализатор CL-6000i (sn: TEST)"
LOADER = "Автозагрузчик CAL8000 для объединения автоматических гематологических анализаторов BC-6800Plu (sn: TEST)."
CAD = "69:40:0400077:362"
TITLE = ("Жилое помещение (однокомнатная квартира) с кадастровым номером "
         + CAD + ", площадью 32,8 кв. м., расположенная по адресу: г. Тверь, ул. Дарвина, д. 4, корп.2")
ADDRESS = "г. Тверь, ул. Дарвина, д. 4, корп.2"


def lot(**changes):
    item = NormalizedLot(
        external_id="sistematorg.com:68178:1", source="sistematorg", source_system="sistematorg.com",
        title=TITLE, description="Описание квартиры", category="real_estate", region_slug=None,
        region_name=None, address=ADDRESS, cadastral_number=None, vin=None, area=None,
        start_price=None, current_price=None, auction_status="active", lot_url=None,
        source_url=None, detail_level="detail",
        raw_data={"trade_id": 68178, "lot_id": 1, "individual_lot_identity_verified": True,
                  "per_lot_detail_verified": True, "is_property_lot": True, "cadastral_numbers": []},
    )
    return replace(item, **changes)


@pytest.mark.parametrize(("ident", "subject"), [
    ("7375112", ANALYZER), ("7375101", LOADER), ("7375100", ANALYZER),
    ("7375102", LOADER), ("7375104", LOADER),
])
def test_five_exact_medical_primary_objects(ident, subject):
    item = lot(source_system="torgi-russia.ru", external_id="torgi-russia:" + ident,
               title=subject + " " + LOCATION, description="Осмотр оборудования по предварительной записи",
               address="Москва, Скотопрогонная, 35с2", raw_data={})
    assert torgi_russia_medical_equipment(item)
    assert not is_real_estate_lot(item)
    assert exclusion_reason(item) == "explicit_torgi_russia_primary_medical_equipment"
    assert not map_property_eligible({"identity_source_system": item.source_system,
        "identity_external_id": item.external_id, "title": item.title, "description": item.description,
        "category": item.category, "address": item.address})
    stored = SimpleNamespace(**{name: getattr(item, name) for name in (
        "source_system", "external_id", "title", "description", "category", "cadastral_number")},
        cadastral_numbers=[], current_geo_lat=55.1, current_geo_lon=37.1, needs_geo_check=False)
    result = SimpleNamespace(lat=55.72635, lon=37.70048, source="photon", attempts=[], error=None)
    assert not final_geo_result_allowed(stored, result)
    assert result.error == "validation:source_property_mismatch"
    assert (stored.current_geo_lat, stored.current_geo_lon) == (55.1, 37.1)


@pytest.mark.parametrize(("title", "description", "cad"), [
    (LOADER + " и нежилое помещение " + LOCATION, "", None),
    (LOADER + " " + LOCATION, "В составе продаётся здание", None),
    (LOADER + " " + LOCATION + "; также продаётся дом", "", None),
    (ANALYZER + " " + LOCATION, "", CAD),
    ("Автоматический анализатор неизвестной модели " + LOCATION, "", None),
    ("Нежилое помещение, в котором расположен " + ANALYZER, "", None),
])
def test_mixed_or_ambiguous_subject_not_excluded(title, description, cad):
    assert not torgi_russia_medical_equipment(lot(
        title=title, description=description, cadastral_number=cad,
        source_system="torgi-russia.ru", external_id="torgi-russia:1",
    ))


def test_exact_apartment_identity_required_before_normal_geocode():
    detail = lot()
    assert unsafe_asset_geo_reason(detail) == "source_cadastral_identity_unresolved"
    exact = normalize_exact_apartment_detail(detail)
    assert exact.cadastral_number == CAD
    assert exact.raw_data["cadastral_numbers"] == [CAD]
    assert exact.raw_data["region_code"] == "69"
    assert unsafe_asset_geo_reason(exact) is None
    assert unsafe_asset_geo_reason(exact, SimpleNamespace(
        source="photon", cadastral_number=None)) == "source_cadastral_result_unverified"
    assert unsafe_asset_geo_reason(exact, SimpleNamespace(
        source="nspd", cadastral_number=CAD)) is None
    assert detail.cadastral_number is None
    stored = SimpleNamespace(**{name: getattr(detail, name) for name in (
        "source_system", "external_id", "title", "description", "category", "cadastral_number")},
        cadastral_numbers=[], current_geo_lat=None, current_geo_lon=None, needs_geo_check=False)
    result = SimpleNamespace(lat=56.849, lon=35.903, source="photon", attempts=[], error=None)
    assert not final_geo_result_allowed(stored, result)
    assert result.error == "validation:source_cadastral_identity_unresolved"
    stored.cadastral_number = CAD
    stored.cadastral_numbers = [CAD]
    assert not final_geo_result_allowed(stored, result)
    assert result.error == "validation:source_cadastral_result_unverified"


@pytest.mark.parametrize("changes", [
    {"title": "Должник владеет " + TITLE},
    {"description": "Иное имущество 69:40:0400077:363"},
    {"description": "Также продаётся гараж"},
    {"cadastral_number": "69:40:0400077:363"},
    {"region_name": "Москва"},
    {"raw_data": {"individual_lot_identity_verified": True}},
    {"external_id": "sistematorg.com:68178:2"},
    {"detail_level": "search"},
])
def test_no_cadastral_inference_for_conflict_or_unverified_detail(changes):
    original = lot(**changes)
    assert normalize_exact_apartment_detail(original) is original


def test_stock_exact_source_detail_repair():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        detail = lot()
        current = ProcessedLot(
            external_id=detail.external_id, source=detail.source, source_system=detail.source_system,
            title=detail.title, description=detail.description, category=detail.category,
            auction_status="active", address=detail.address,
        )
        session.add(current)
        session.flush()
        canonical = CanonicalLot(canonical_key="test-exact-apartment", title=detail.title, category=detail.category)
        session.add(canonical)
        session.flush()
        owner = SourceLot(
            canonical_lot_id=canonical.id, processed_lot_id=current.id,
            external_id=detail.external_id, source_system=detail.source_system,
            title=detail.title, description=detail.description, raw_data=dict(detail.raw_data),
            category=detail.category, is_active=True, is_archived=False,
        )
        failure = GeoFailure(lot_id=current.id, status="deferred_no_match", attempt_count=3,
                             error_message="No validated coordinates")
        session.add_all([owner, failure])
        session.commit()
        id_ = current.id
        owner.raw_data = {**owner.raw_data, "cadastral_numbers": ["69:40:0400077:363"]}
        session.flush()
        conflict = repair_source_details_for_geo(session, details=[(id_, detail)])
        assert conflict["eligible"] == 0
        session.rollback()
        owner = session.get(SourceLot, owner.id)
        assert owner is not None
        canonical.cadastral_number = "69:40:0400077:363"
        session.flush()
        conflict = repair_source_details_for_geo(session, details=[(id_, detail)])
        assert conflict["eligible"] == 0
        session.rollback()
        plan = repair_source_details_for_geo(session, details=[(id_, detail)])
        assert plan["eligible"] == 1 and plan["updated"] == 0
        assert current.cadastral_number is None
        result = repair_source_details_for_geo(session, details=[(id_, detail)], apply=True)
        assert result["cadastres_filled"] == 1 and result["geo_requeued"] == 1
        assert current.cadastral_number == owner.cadastral_number == CAD
        assert current.region_code == owner.region_code == "69"
        assert owner.raw_data["cadastral_numbers"] == [CAD]
        assert current.current_geo_lat is None and current.current_geo_lon is None
        assert current.needs_geo_check
        session.rollback()
        current = session.get(ProcessedLot, id_)
        assert current is not None
        current.current_geo_lat, current.current_geo_lon = 56.849, 35.903
        session.flush()
        result = repair_source_details_for_geo(session, details=[(id_, detail)], apply=True)
        assert result["eligible"] == 0 and result["updated"] == 0
        assert current.cadastral_number is None
        assert (current.current_geo_lat, current.current_geo_lon) == (56.849, 35.903)
