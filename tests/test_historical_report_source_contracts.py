import asyncio
from dataclasses import asdict

from bankrotai.connectors.registry.tbankrot import TBankrotConnector
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_address
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
from bankrotai.services.torgi_gov_normalization import normalize_torgi_gov_property_address
from bankrotai.tbankrot_detail import parse_tbankrot_detail_html

_URL = "https://tbankrot.ru/item?id=100001"
_NON_PRICE = '''
  <div><p class="h6">Шаг аукциона</p><p class="green semibold">23 454,35 руб</p></div>
  <div><p class="h6">Задаток</p><p class="red semibold">46 908,70 руб</p></div>
'''
_CURRENT_PRICE = '''
  <div><p class="h6">Текущая цена</p><p class="green semibold">350 000,00 руб</p></div>
'''


def _detail(inner):
    return parse_tbankrot_detail_html(f'''
    <div class="lot_head"><h1>Торги №100001 - Земли лесного фонда</h1></div>
    <section id="lot_info" data-id="100001">
        <div class="lot_text">Лот №1 (первичные) Количество и породный состав древесины</div>
        <div class="price_info">
          <div class="start_price"><span class="sum">469 087,00</span></div>
          <div class="cur_price">{inner}</div>
        </div>
    </section>
    ''', _URL)


def test_tbankrot_preserves_independent_amount_types():
    parsed = _detail(_NON_PRICE)
    assert parsed["current_price"] is None
    assert parsed["start_price"] == 469087
    assert parsed["auction_step_amount"] == 23454.35
    assert parsed["deposit_amount"] == 46908.70
    assert _detail(_NON_PRICE + _CURRENT_PRICE)["current_price"] == 350000


def test_exact_tbankrot_uses_asset_description_and_recognizes_previously_misread_step(monkeypatch):
    connector = TBankrotConnector()
    monkeypatch.setattr(connector.client, "fetch_detail_fields", lambda _: _detail(_NON_PRICE))
    seed = NormalizedLot(
        external_id="tbankrot:100001", source="tbankrot", source_system="tbankrot.ru",
        title="Земли лесного фонда", description="Торги", category="land", region_slug=None,
        region_name=None, address=None, cadastral_number=None, vin=None, area=None,
        start_price=None, current_price=23454.35, auction_status="active",
        lot_url=_URL, source_url=_URL, detail_level="search", raw_data={},
    )
    different = NormalizedLot(**{**asdict(seed), "current_price": 123456})
    enriched = asyncio.run(connector.enrich_lot(seed))
    assert enriched.current_price is None
    assert enriched.raw_data["detail_current_price_rejected_as_auction_step"] == 23454.35
    assert enriched.category == "commodity"
    assert not is_sale_real_estate_lot(enriched)
    assert asyncio.run(connector.enrich_lot(different)).current_price == 123456


def test_property_address_excludes_legal_record_without_losing_house_or_apartment():
    location = "Тестовая область, г. Пример, ул. Примерная, д. 41г"
    assert extract_address(
        f"местоположение: {location}. Ограничение права и обременение объекта недвижимости: Запрет регистрации"
    ) == location
    assert normalize_torgi_gov_property_address(
        f"{location}, кв. 48. П.1768-ПТ от 23.11.26. Собственник: Имя. Цена: 100 руб",
        cadastral_number=None,
    ) == location + ", кв. 48"
    assert extract_address(f"адрес: {location}, кв. 48. Собственник: Имя") == location + ", кв. 48"
