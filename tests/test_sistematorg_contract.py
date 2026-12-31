from __future__ import annotations

from bankrotai.connectors.etp_sources.sistematorg_contract import (
    SistematorgReadonlyClient,
    classify_sistematorg_asset,
    parse_sistematorg_catalogue_page,
    parse_sistematorg_detail_lots,
    property_catalogue_lots,
)




def test_sistematorg_catalogue_keeps_trade_and_each_lot_identity() -> None:
    html = """
    <table><tr onclick="window.location='/trade_view.php?trade_nid=70001'">
      <td>20401-ОАОФ</td><td>09.11.2026</td><td>
      Всего лотов: 3.
      Лот № 1: Автомобиль LADA.
      Лот № 2: Земельный участок 76:12:0000123:456 площадью 1200 кв. м.
      Лот № 3: Право требования задолженности.
      </td></tr></table>
    """
    page = parse_sistematorg_catalogue_page(html, page=1)
    assert len(page.procedures) == 1
    procedure = page.procedures[0]
    assert procedure.trade_id == "70001"
    assert procedure.procedure_number == "20401-ОАОФ"
    assert [lot.lot_id for lot in procedure.lots] == ["1", "2", "3"]
    assert [lot.category for lot in procedure.lots] == ["vehicle", "land", "receivables"]

    property_lots = property_catalogue_lots(page)
    assert [lot.external_id for lot in property_lots] == ["sistematorg.com:70001:2"]
    assert property_lots[0].trade_id == "70001"
    assert property_lots[0].lot_id == "2"


def test_sistematorg_multi_lot_detail_never_copies_first_price() -> None:
    html = """
    <html><body>
    Идентификационный номер: 20401-ОАОФ
    Тип торгов: Аукцион с открытой формой представления цены
    Дата начала представления заявок на участие: 01.11.2026 10:00 (время московское)
    Дата окончания представления заявок на участие: 20.11.2026 10:00 (время московское)
    Дата проведения: 25.11.2026 10:00 (время московское)
    Всего лотов: 2.
    Лот № 1:
      Номер лота: 1
      Наименование имущества: Автомобиль LADA VESTA
      Сведения об имуществе: VIN XTAGFK110NY607362
      Начальная цена: 800 000.00 руб.
      Размер задатка: 80 000.00 руб.
      Статус торгов: Торги объявлены
    Лот № 2:
      Номер лота: 2
      Наименование имущества: Земельный участок
      Сведения об имуществе: кадастровый номер 76:12:0000123:456, площадь 1200 кв. м,
      расположен по адресу: Ярославская область, Некрасовский район
      Начальная цена: 1 950 000.50 руб.
      Шаг аукциона: 97 500.03 руб.
      Размер задатка: 195 000.05 руб.
      Статус торгов: Прием заявок
    </body></html>
    """
    lots = parse_sistematorg_detail_lots(
        html, detail_url="https://sistematorg.com/trade_view.php?trade_nid=70001"
    )
    assert [lot.external_id for lot in lots] == [
        "sistematorg.com:70001:1", "sistematorg.com:70001:2"
    ]
    assert [lot.start_price for lot in lots] == [800_000.0, 1_950_000.5]
    assert lots[0].category == "vehicle"
    assert lots[1].category == "land"
    multi = parse_sistematorg_detail_lots(
        html.replace("76:12:0000123:456", "76:12:0000123:456, 76:12:0000123:457"),
        detail_url=lots[1].source_url,
    )[1]
    assert multi.cadastral_number is None
    assert multi.raw_data["cadastral_numbers"] == ["76:12:0000123:456", "76:12:0000123:457"]
    assert not multi.raw_data.get("region_code")
    assert lots[1].cadastral_number == "76:12:0000123:456"
    assert lots[1].area == 1200
    assert lots[1].raw_data["price_trade_id"] == "70001"
    assert lots[1].raw_data["price_lot_id"] == "2"
    assert lots[1].raw_data["per_lot_detail_verified"] is True
    assert lots[1].application_start_at.isoformat() == "2026-11-01T10:00:00"
    assert lots[1].application_deadline.isoformat() == "2026-11-20T10:00:00"
    assert lots[1].auction_at.isoformat() == "2026-11-25T10:00:00"
    assert lots[1].auction_step_amount == 97_500.03
    assert lots[1].auction_type == "Аукцион с открытой формой представления цены"


def test_sistematorg_public_offer_periods_stay_bound_to_the_lot() -> None:
    html = """
    <html><body>
    Идентификационный номер: 19169-ОТПП
    Вид торгов: Публичное предложение
    Всего лотов: 2.
    Лот № 1:
      Номер лота: 1
      Наименование имущества: Право требования к ООО Альфа
      Сведения об имуществе: дебиторская задолженность
      Начальная цена: 100 000.00 руб.
      Размер задатка: 10 000.00 руб.
      Статус торгов: Прием заявок
      Периоды проведения торгов
      01.11.2026 10:00 05.11.2026 10:00 100 000.00 10 000.00
      05.11.2026 10:01 10.11.2026 10:00 90 000.00 9 000.00
    Лот № 2:
      Номер лота: 2
      Наименование имущества: Земельный участок
      Сведения об имуществе: кадастровый номер 50:01:0000001:22
      Начальная цена: 2 000 000.00 руб.
      Размер задатка: 200 000.00 руб.
      Статус торгов: Прием заявок
      Периоды проведения торгов
      01.11.2026 10:00 05.11.2026 10:00 2 000 000.00 200 000.00
      05.11.2026 10:01 10.11.2026 10:00 1 800 000.00 180 000.00
    </body></html>
    """
    lots = parse_sistematorg_detail_lots(
        html, detail_url="https://sistematorg.com/trade_view.php?trade_nid=63098"
    )
    second = lots[1]
    assert second.start_price == 2_000_000
    assert second.current_price is None
    assert second.public_offer_schedule == [
        {
            "application_start_at": "2026-11-01T10:00:00",
            "application_deadline": "2026-11-05T10:00:00",
            "price": "2000000.00",
            "deposit": "200000.00",
        },
        {
            "application_start_at": "2026-11-05T10:01:00",
            "application_deadline": "2026-11-10T10:00:00",
            "price": "1800000.00",
            "deposit": "180000.00",
        },
    ]
    assert second.raw_data["public_offer_schedule_verified"] is True


def test_sistematorg_issue_1065_negative_fixture_rights_are_not_property() -> None:
    # Sanitized from the first-party multi-lot shape documented for trade_nid=63098.
    values = [
        "Право требования задолженности по договору займа",
        "Дебиторская задолженность юридического лица",
        "Право требования к контрагенту",
        "Право требования денежных средств",
        "Дебиторская задолженность",
        "Право требования по исполнительному листу",
    ]
    assert [classify_sistematorg_asset(value) for value in values] == [
        "receivables"
    ] * 6


def test_room_title_is_not_reclassified_as_land_from_its_incidental_legal_description():
    page='''<html><body>Идентификационный номер: 20401-ОАОФ Всего лотов: 1.
    Лот № 1: Номер лота: 1 Наименование имущества: помещение жилое
    Сведения об имуществе: квартира 76:23:010101:1, право использования земельного участка.
    Начальная цена: 150 000.00 руб. Статус торгов: Прием заявок
    Официальная карточка индивидуального имущества с описанием и ценой.</body></html>'''
    lots=parse_sistematorg_detail_lots(page,detail_url='https://sistematorg.com/trade_view.php?trade_nid=70001')
    assert len(lots)==1 and lots[0].category=='real_estate' and lots[0].start_price==150000


def test_sistematorg_single_lot_1166_compact_fallback_remains_strict() -> None:
    html = """
    <html><body><h1>Торги по продаже квартиры</h1>
    Всего лотов: 1. Лот № 1: квартира 50:16:0302009:4559.
    Начальная цена 4 609 800.00 руб. Размер задатка 460 980 руб.
    Статус торгов: Торги объявлены.
    Официальная карточка процедуры с подробным описанием имущества.
    </body></html>
    """
    lots = parse_sistematorg_detail_lots(
        html, detail_url="https://sistematorg.com/trade_view.php?trade_nid=36750"
    )
    assert len(lots) == 1
    assert lots[0].external_id == "sistematorg.com:36750:1"
    assert lots[0].start_price == 4_609_800


def test_sistematorg_pagination_terminal_logic_is_source_local() -> None:
    page_one = """
    <form id="tradesearch" method="GET" action="">
      <input name="trade_number" value="">
      <input type="hidden" name="pagenum" value="">
      <a onclick="pagenum_send(2)">2</a>
    </form>
    """
    terminal = """
    <form id="tradesearch" method="GET" action="">
      <input name="trade_number" value="">
      <input type="hidden" name="pagenum" value="847">
    </form>
    """
    assert SistematorgReadonlyClient.has_next_page(page_one, 1) is True
    assert SistematorgReadonlyClient.has_next_page(terminal, 847) is False

def test_sistematorg_landmark_postal_address_is_asset_scoped() -> None:
    html = """
    <html><body>
    Идентификационный номер: 21001-ОАОФ
    Тип торгов: Аукцион с открытой формой представления цены
    Всего лотов: 1.
    Лот № 1:
      Номер лота: 1
      Наименование имущества: Земельный участок, жилое помещение (здание)
      Сведения об имуществе: Здание жилое. Кадастровый номер: 02:53:120401:131.
      Местоположение: Республика Башкортостан, р-н. Шаранский, с. Сюньбаш,
      ул. Центральная, д. 16. Площадь: 19.7.
      Земельный участок. Кадастровый номер: 02:53:120401:62.
      Местоположение установлено относительно ориентира, расположенного в границах участка.
      Почтовый адрес ориентира: Республика Башкортостан, р-н. Шаранский,
      с. Сюньбаш, ул. Центральная, д. 16. Площадь: 3288
      Начальная цена: 317 700.00 руб.
      Размер задатка: 31 770.00 руб.
      Статус торгов: Прием заявок
    </body></html>
    """
    lot = parse_sistematorg_detail_lots(
        html, detail_url="https://sistematorg.com/trade_view.php?trade_nid=66720"
    )[0]
    assert lot.address == (
        "Республика Башкортостан, р-н. Шаранский, с. Сюньбаш, "
        "ул. Центральная, д. 16"
    )
    assert "ориентира:" not in lot.address.casefold()
    assert lot.cadastral_number is None
    assert lot.raw_data["cadastral_numbers"] == ["02:53:120401:131", "02:53:120401:62"]



def structural_section(lot_id,price,*,number=None):
    number=lot_id if number is None else number
    return f'''<table><tr><th><span class="lot_header"><span class="lot_title">
    Лот № {lot_id}: Лот №{lot_id}: Земельный участок
    </span></span></th></tr>
    <tr><td>Номер лота</td><td>{number}</td></tr>
    <tr><td>Наименование имущества</td><td>Лот №{lot_id}: Земельный участок</td></tr>
    <tr><td>Сведения об имуществе</td><td>Лот №{lot_id}: Земельный участок площадью 1000 кв.м.</td></tr>
    <tr><td>Начальная цена</td><td>{price} руб.</td></tr>
    <tr><td>Статус торгов</td><td>Торги объявлены</td></tr></table>'''


def test_structural_headers_do_not_treat_title_and_description_mentions_as_extra_lots():
    html='Всего лотов: 2. '+structural_section(1,100000)+structural_section(2,200000)
    html+='<span class="lot_header">Извещения о торгах в печатной форме</span>'
    lots=parse_sistematorg_detail_lots(html,detail_url='https://sistematorg.com/trade_view.php?trade_nid=66404')
    assert [x.external_id for x in lots]==['sistematorg.com:66404:1','sistematorg.com:66404:2']
    assert [x.start_price for x in lots]==[100000,200000]
    assert all('BANKROTAI_SISTEMA' not in x.description for x in lots)


def test_repeated_real_structural_section_id_is_still_rejected():
    with pytest.raises(ValueError,match='duplicate_detail_lot_id'):
        parse_sistematorg_detail_lots(structural_section(1,100000)+structural_section(1,200000),
            detail_url='https://sistematorg.com/trade_view.php?trade_nid=66404')


def test_structural_header_must_match_independent_number_field():
    with pytest.raises(ValueError,match='lot_number_field_mismatch'):
        parse_sistematorg_detail_lots(structural_section(1,100000,number=2),
            detail_url='https://sistematorg.com/trade_view.php?trade_nid=66404')


def test_structural_section_cannot_omit_independent_number_field():
    html=structural_section(1,100000).replace('<tr><td>Номер лота</td><td>1</td></tr>','')
    with pytest.raises(ValueError,match='structural_section_has_no_lot_number_field'):
        parse_sistematorg_detail_lots(html,detail_url='https://sistematorg.com/trade_view.php?trade_nid=66404')
import pytest



def test_scheduled_catalogue_search_preserves_moscow_dates_from_labelled_columns(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from bankrotai.connectors.etp_sources.integration import SistematorgConnector

    html = """
    <table><thead><tr><th>Торги</th><th>Предмет торгов</th>
    <th>Окончание приема заявок</th><th>Начало приема заявок</th></tr></thead>
    <tbody><tr onclick="window.location='/trade_view.php?trade_nid=68253'">
    <td>20831-ОАОФ</td><td>Всего лотов: 1. Лот №1: Земельный участок 10.10.2023 08:00.</td>
    <td>03.02.2027 19:00 Время московское</td><td>21.12.2026 10:00 Время московское</td>
    </tr></tbody></table>
    """
    connector = SistematorgConnector()
    monkeypatch.setattr(connector.client, "fetch_catalogue_page", lambda _: SimpleNamespace(
        content=html.encode(), url="https://sistematorg.com/tradelist.php",
    ))
    result = asyncio.run(connector.search({}))
    assert len(result.items) == 1
    lot = result.items[0]
    assert lot.application_start_at.isoformat() == "2026-12-21T10:00:00"
    assert lot.application_deadline.isoformat() == "2027-02-03T19:00:00"
    assert lot.auction_timezone == "Europe/Moscow"


def test_sistematorg_detail_leaves_date_only_start_unset_and_public_offer_has_no_auction():
    html = """
    <html><body>
    Идентификационный номер: 68241-ОТПП
    Вид торгов: Публичное предложение
    Дата начала представления заявок на участие: 01.11.2026
    Дата окончания представления заявок на участие: 20.11.2026 00:00 (время московское)
    Дата проведения: 25.11.2026 10:00
    Всего лотов: 1.
    Лот № 1:
      Номер лота: 1
      Наименование имущества: Земельный участок
      Сведения об имуществе: кадастровый номер 76:12:0000123:456
      Начальная цена: 800 000.00 руб.
      Статус торгов: Торги объявлены
    </body></html>
    """
    [lot] = parse_sistematorg_detail_lots(html, detail_url="https://sistematorg.com/trade_view.php?trade_nid=68241")
    assert lot.application_start_at is None
    assert lot.application_deadline.isoformat() == "2026-11-20T00:00:00"
    assert lot.auction_at is None


def test_sistematorg_conflicting_lot_price_labels_are_unverified():
    from bankrotai.connectors.etp_sources.sistematorg_contract import _labelled_money
    label = r"начальная\s+цена"
    first = "Начальная цена: 1 000.00 руб."
    second = first.replace("1 000", "2 000")
    assert _labelled_money(first + " " + second, label) is None
    assert _labelled_money(first + " " + first, label) == 1000
