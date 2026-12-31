import pytest

from bankrotai.services.map_property_eligibility import map_property_eligible, map_property_rejection_reason


@pytest.mark.parametrize("values", [
    {"category": "car", "title": "Volkswagen Caravelle 2008"},
    {"category": "equipment", "title": "Оборудование в нежилом здании"},
    {"category": "receivables", "title": "Право требования, залог — квартира"},
    {"category": "commercial_room", "title": "Право заключения договора аренды помещения"},
    {"category": "land", "title": "Право аренды земельного участка"},
    {"category": "land", "title": "Лот №1 (первичные) Продажа права аренды земельного участка"},
    {"category": "land", "title": "Лот №2: Аренда земельного участка"},
    {"category": "commercial_room", "title": "Лот 3. Право аренды помещения"},
    {"category": "land", "title": "Земельный участок", "auction_type": "Аренда"},
    {"category": "land", "title": "Земельный участок", "official_transaction": "RENT"},
    {"category": "land", "title": "Земельный участок", "official_transaction": '{"code":"RENT"}'},
    {"category": "apartment", "title": "Старая карточка квартиры", "source_sale_eligible": False},
])
def test_legacy_nonproperty_projections_cannot_bypass_ingestion_filter(values):
    assert not map_property_eligible(values)


@pytest.mark.parametrize("values", [
    {"category": "apartment", "title": "Квартира"},
    {"category": "commercial_room", "title": "Лот №1 (первичные) Нежилое помещение",
     "description": "Продажа помещения; обременение: действующий арендатор"},
    {"category": "land", "title": "Земельный участок"},
    {"category": "land", "title": "Земельный участок", "official_transaction": "SALE"},
    {"category": "commercial_room", "title": "Нежилое помещение",
     "description": "Продажа помещения; обременение: действующий арендатор"},
])
def test_actual_sales_are_retained(values):
    assert map_property_eligible(values)


@pytest.mark.parametrize("title", [
    "Лот №1 (первичные) Продажа права аренды земельного участка",
    "Лот №2: Аренда земельного участка",
    "Лот 3. Право аренды помещения",
])
def test_rejected_rental_title_records_positive_exclusion_evidence_for_old_projection(title):
    from types import SimpleNamespace
    from bankrotai.services.source_eligibility_evidence import exclusion_reason
    assert exclusion_reason(SimpleNamespace(title=title,raw_data={}))=="explicit_rental_title"


@pytest.mark.parametrize("source", ["sistematorg.com", "aukcioncenter.ru"])
def test_trade_only_legacy_identifier_cannot_certify_an_individual_property(source):
    assert not map_property_eligible({"source_system":source,"external_id":source+":12345",
        "category":"land","title":"Земельный участок"})
    assert map_property_eligible({"source_system":source,"external_id":source+":12345:2",
        "category":"land","title":"Земельный участок"})


@pytest.mark.parametrize("title", ["Доля 1/2 в квартире", "Здание — объект культурного наследия"])
def test_fedresurs_shares_and_heritage_are_excluded_like_other_sources(title):
    row = {"identity_source_system": "fedresurs.ru", "category": "apartment", "title": title}
    assert not map_property_eligible(row)
    assert not map_property_eligible({**row, "identity_source_system": "torgi.gov.ru"})


@pytest.mark.parametrize("title", ["Право аренды земельного участка", "Доля в праве аренды помещения", "Аренда здания — объект культурного наследия"])
def test_fedresurs_still_excludes_lease_transactions(title):
    assert not map_property_eligible({"identity_source_system": "fedresurs.ru", "category": "land", "title": title})


@pytest.mark.parametrize(("changes", "reason"), [
    ({"source_sale_eligible": False, "source_geo_identity_available": False}, "source_sale_flag_false"),
    ({"source_geo_identity_available": False}, "geo_identity_unavailable"),
    ({"identity_source_system": "bidexpert.ru", "title": "Право аренды земельного участка"}, "bidexpert_lease_offer"),
    ({"official_transaction": "RENT"}, "sale_filter_rejected"),
    ({"category": "car", "title": "Volkswagen"}, "not_property_filter"),
    ({"official_transaction": "SALE"}, None),
])
def test_map_rejection_diagnostics_share_existing_gate(changes, reason):
    row = {"category": "land", "title": "Земельный участок", **changes}
    assert map_property_rejection_reason(row) == reason
    assert map_property_eligible(row) == (reason is None)
