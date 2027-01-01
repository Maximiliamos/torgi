"""Source-specific complete primary subjects; all identities and values synthetic."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bankrotai.domain import NormalizedLot
from bankrotai.services.exact_primary_nonproperty import (
    candidate_primary_nonproperty,
    verified_primary_nonproperty,
)
from bankrotai.services.exact_asset_subject import unsafe_asset_geo_reason
from bankrotai.services.geo_save_guard import final_geo_result_allowed
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
from bankrotai.services.source_detail_geo_repair import _property_conflict
from bankrotai.services.source_eligibility_evidence import exclusion_reason

DDU_TITLE = "Реализация имущества Примеров А. Б. (право требования по ДДУ)."
DDU_DESC = (
    "Право требования по договору № X(1)Z участия в долевом строительстве жилого дома "
    "от 01.01.2024 г. на недвижимое имущество: квартира, общая площадь 30 кв.м., "
    "расположенная по адресу: г. Пример, дом 1, расположенная на 2 этаже 5- этажного жилого дома. "
    "Имущество в залоге."
)
AUSIB_TITLE = "Транспортное средство"
# The model, VIN-shaped and registration-shaped values are synthetic fixtures.
CAR = "легковой автомобиль, марка Example Model, VIN ZZZ00000000000000, 2000 года выпуска, гос.рег.знак А000АА 000"
AUSIB_LABEL = (
    "Сведения о предмете торгов Предмет торгов транспортное средство "
    "Cведения об имуществе (предприятии) должника, выставляемом на торги, "
    "его составе, характеристиках, описание "
)
AUSIB_DESC = (
    AUSIB_LABEL + CAR + " Порядок ознакомления с имуществом: по адресу г. Пример. "
    "Классификатор имущества: здания (помещения) жилые."
)


def lot(kind, **changes):
    if kind == "receivable":
        source, eid, title, description = "torgi-russia.ru", "torgi-russia:123456", DDU_TITLE, DDU_DESC
        raw = {"detail_identity_verified": True, "detail_external_id": eid, "cadastral_numbers": []}
    else:
        source, eid, title, description = "ausib.ru", "ausib.ru:123456:1", AUSIB_TITLE, AUSIB_DESC
        raw = {"detail_identity_verified": True, "detail_external_id": eid, "cadastral_numbers": [],
               "trade_id": "123456", "lot_number": 1, "detail_evidence_sha256": "a" * 64}
    item = NormalizedLot(external_id=eid, source=source, source_system=source,
        title=title, description=description, category="real_estate", region_slug=None,
        region_name=None, address=None, cadastral_number=None, vin=None, area=None,
        start_price=None, current_price=None, auction_status="active", lot_url=None,
        source_url=None, detail_level="detail", raw_data=raw)
    return replace(item, **changes)


@pytest.mark.parametrize("kind", ["receivable", "vehicle"])
def test_exact_native_subject_exclusion_requires_independent_identity(kind):
    item = lot(kind)
    assert candidate_primary_nonproperty(item) == kind
    assert verified_primary_nonproperty(item) == kind
    assert not is_sale_real_estate_lot(item)
    assert exclusion_reason(item) == "explicit_exact_native_primary_" + kind
    assert unsafe_asset_geo_reason(item) == "source_property_mismatch"
    current = SimpleNamespace(cadastral_number=None, cadastral_numbers=[])
    assert _property_conflict(current, item) == "source_property_mismatch"

    for raw in ({}, {**item.raw_data, "detail_identity_verified": False},
                {**item.raw_data, "detail_external_id": "wrong"}):
        suspect = replace(item, raw_data=raw)
        assert verified_primary_nonproperty(suspect) is None
        assert exclusion_reason(suspect) is None
        assert unsafe_asset_geo_reason(suspect) == "source_primary_subject_unverified"
    assert verified_primary_nonproperty(replace(item, detail_level="search")) is None
    assert candidate_primary_nonproperty(replace(item, source_system="other")) is None
    assert candidate_primary_nonproperty(replace(item, external_id="wrong")) is None
    assert candidate_primary_nonproperty(replace(item, cadastral_number="76:01:000001:1")) is None
    if kind == "vehicle":
        for change in ({"trade_id": "999999"}, {"lot_number": 2}, {"detail_evidence_sha256": "unverified"}):
            assert verified_primary_nonproperty(replace(item, raw_data={**item.raw_data, **change})) is None


@pytest.mark.parametrize("description", [
    DDU_DESC + " И земельный участок.",
    DDU_DESC + " Также квартира.",
    DDU_DESC + " В составе нежилое помещение.",
    DDU_DESC + "; гараж.",
    DDU_DESC.replace("на недвижимое имущество: квартира", "на имущество: квартира"),
    "Продается квартира, обременение: право требования по договору ДДУ.",
    "Право требования на квартиру, а также продается квартира.",
])
def test_ddub_mixed_property_and_generic_claims_stay_review(description):
    item = lot("receivable", description=description)
    assert verified_primary_nonproperty(item) is None
    assert is_sale_real_estate_lot(item)


@pytest.mark.parametrize("title", ["Квартира", "Имущество", "Торги по продаже имущества", "Квартира с правом требования по ДДУ"])
def test_ddub_requires_agreeing_title_not_generic_or_conflicting(title):
    assert verified_primary_nonproperty(lot("receivable", title=title)) is None


@pytest.mark.parametrize("description", [
    AUSIB_DESC.replace(CAR, CAR + ", а также земельный участок"),
    AUSIB_DESC.replace(CAR, CAR + ", и помещение"),
    AUSIB_DESC.replace(CAR, "Автомобиль и неописанное имущество"),
    AUSIB_DESC.replace(CAR, "Нежилое здание, хранится автомобиль"),
    AUSIB_DESC + " Предмет торгов земельный участок.",
    AUSIB_DESC.replace("Cведения об имуществе", "Произвольный текст"),
])
def test_ausib_only_complete_native_vehicle_subject_not_classifier_or_location(description):
    assert verified_primary_nonproperty(lot("vehicle", description=description)) is None


def test_projection_without_native_receipt_is_only_geo_review():
    for kind in ("receivable", "vehicle"):
        item = lot(kind)
        stored = SimpleNamespace(source_system=item.source_system, external_id=item.external_id,
            title=item.title, description=item.description, category=item.category,
            cadastral_number=None, cadastral_numbers=[], needs_geo_check=False)
        result = SimpleNamespace(lat=55.1, lon=37.1, source="photon", attempts=[], error=None)
        assert not final_geo_result_allowed(stored, result)
        assert result.error == "validation:source_primary_subject_unverified"
        assert stored.needs_geo_check


def test_torgi_ddub_native_enrichment_changes_only_exact_detail():
    import asyncio
    from unittest.mock import patch
    from bankrotai.connectors.registry.torgi_russia import TorgiRussiaConnector
    from bankrotai.torgi_russia import TorgiRussiaDetails

    item = lot("receivable", detail_level="search", description=DDU_TITLE, raw_data={})
    detail = TorgiRussiaDetails(description=DDU_DESC, detail_identity_verified=True,
                                detail_external_id=item.external_id)
    connector = TorgiRussiaConnector()
    with patch.object(connector.client, "fetch_lot_page", return_value=("", "")), \
         patch.object(connector.client, "parse_lot_page", return_value=detail):
        enriched = asyncio.run(connector.enrich_lot(item))
    assert enriched.category == "receivable"
    assert exclusion_reason(enriched) == "explicit_exact_native_primary_receivable"


def test_ausib_parser_exact_subject_overrides_wrong_classifier_not_mixed_property():
    from bankrotai.connectors.etp_sources.ausib import parse_lots
    from bankrotai.connectors.etp_sources.profiles import PROFILES
    profile = next(p for p in PROFILES if p.source_id == "ausib.ru")
    trade = "123456"
    general = f"""<p>Локальное время (время московское)</p>
    <script>changeLotsPage({trade}, 1, undefined);</script><table>
    <tr><td>Форма проведения торгов и подачи предложений</td><td>Открытый аукцион</td></tr>
    <tr><td>Начало предоставления заявок на участие</td><td>11.12.2026 10:00</td></tr>
    <tr><td>Окончание предоставления заявок на участие</td><td>26.01.2027 10:00</td></tr></table>""".encode()

    def fragment(body):
        return f"""<table id="lotNumber1"><tr><td colspan="2">Сведения о предмете торгов</td></tr>
        <tr><td>Предмет торгов</td><td>транспортное средство</td></tr>
        <tr><td>Cведения об имуществе (предприятии) должника, выставляемом на торги, его составе, характеристиках, описание</td><td>{body}</td></tr>
        <tr><td>Порядок ознакомления с имуществом</td><td>По адресу хранения</td></tr>
        <tr><td>Классификатор имущества</td><td>Здания (помещения) жилые</td></tr>
        <tr><td>Начальная цена продажи имущества</td><td>100 000 руб.</td></tr>
        <tr><td>Статус торгов</td><td>Идет прием заявок</td></tr>
        </table><p>Страницы: [1]</p>""".encode()

    items, _ = parse_lots(profile, general, fragment(CAR), trade=trade)
    assert items[0].category == "vehicle"
    assert exclusion_reason(items[0]) == "explicit_exact_native_primary_vehicle"
    mixed, _ = parse_lots(profile, general, fragment(CAR + " и земельный участок"), trade=trade)
    assert verified_primary_nonproperty(mixed[0]) is None
    assert mixed[0].category != "vehicle"
