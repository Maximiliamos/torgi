import asyncio

import pytest

from bankrotai.bidexpert import BidExpertClient
from bankrotai.connectors.registry.bidexpert import BidExpertConnector
from bankrotai.scraper_contracts import BidExpertSearchFilters


def test_bidexpert_real_sample_excludes_leases_and_keeps_real_estate() -> None:
    # Exact public card structure taken from bidexpert_realty_search.html.
    html = """
    <div class="bid-item"><a href="https://bidexpert.ru/bids/lot/?n=1072129"><div class="lot-num">Лот №1072129</div>
      <div class="title">Лот № 1 Объект аренды, площадь 159,30 кв.м.</div>
      <div class="start-price">1 215 911 ₽</div><div class="application-submit-end"><span>21-09-2026, 13:00 (29 дней)</span></div></a></div>
    <div class="bid-item"><a href="https://bidexpert.ru/bids/lot/?n=1072939"><div class="lot-num">Лот №1072939</div>
      <div class="title">Земельный участок площадью 284 кв.м, кадастровый номер: 64:17:190312:13, по адресу: Саратовская область, г. Красный Кут, ул. Комсомольская, д. 36.</div>
      <div class="start-price">2 126 167 ₽</div><div class="application-submit-end"><span>22-09-2026, 14:00 (30 дней)</span></div></a></div>
    <span class="pages">Страница 1 из 465</span>
    """
    lots = BidExpertClient().parse_listing_html(html, filters=BidExpertSearchFilters(category="realty"))
    assert lots
    assert all("аренды" not in lot.title.lower() for lot in lots)
    known = next(lot for lot in lots if lot.external_id == "bidexpert:1072939")
    assert known.cadastral_number == "64:17:190312:13"
    assert known.address == "Саратовская область, г. Красный Кут, ул. Комсомольская, д. 36"
    assert known.start_price == 2126167.0
    assert known.application_deadline and known.application_deadline.year == 2026


def test_bidexpert_excludes_explicit_lease_transactions_but_keeps_sale_encumbrances() -> None:
    html = """
    <div class="bid-item"><a href="/bids/lot/?n=1"><div class="title">К аренде предлагаются нежилые помещения площадью 404 кв. м.</div></a></div>
    <div class="bid-item"><a href="/bids/lot/?n=2"><div class="title">Предмет аукциона – размер ежегодной арендной платы за земельный участок.</div></a></div>
    <div class="bid-item"><a href="/bids/lot/?n=3"><div class="title">Здание продаётся, земельный участок под ним находится в аренде.</div></a></div>
    """
    lots = BidExpertClient().parse_listing_html(html, filters=BidExpertSearchFilters(category="realty"))

    assert [lot.external_id for lot in lots] == ["bidexpert:3"]


def test_bidexpert_all_cursor_scans_realty_then_land() -> None:
    class Client:
        def search_lots(self, filters):
            return [], {"has_more": False, "total_pages": 1}

    connector = BidExpertConnector()
    connector.client = Client()
    first = asyncio.run(connector.search(BidExpertSearchFilters(category="all")))
    second = asyncio.run(connector.search(BidExpertSearchFilters(category="all"), first.next_cursor))

    assert first.metadata["category_phase"] == "realty"
    assert first.metadata["requested_category_group"] == "realty"
    assert first.next_cursor == "land:1"
    assert second.metadata["category_phase"] == "land"
    assert second.metadata["requested_category_group"] == "land"
    assert second.next_cursor is None


def test_bidexpert_address_keeps_common_abbreviations_and_house_number() -> None:
    samples = {
        36190: (
            "Продажа имущества по адресу: Российская Федерация, Смоленская область, "
            "д. Пигулино, ул. Нижняя, земельный участок 86А.",
            "Российская Федерация, Смоленская область, д. Пигулино, ул. Нижняя, земельный участок 86А",
        ),
        36183: (
            "Объект расположен по адресу: Саратовская область, Новоузенский район, "
            "с. Куриловка, ул. Центральная, д. 12.",
            "Саратовская область, Новоузенский район, с. Куриловка, ул. Центральная, д. 12",
        ),
        36182: (
            "Недвижимость по адресу: Ивановская область, Заволжский район, "
            "д. Новлянское, ул. Полевая, д. 7.",
            "Ивановская область, Заволжский район, д. Новлянское, ул. Полевая, д. 7",
        ),
        36167: (
            "Лот по адресу: Саратовская область, г. Новоузенск, ул. Рабочая, д. 3.",
            "Саратовская область, г. Новоузенск, ул. Рабочая, д. 3",
        ),
        36152: (
            "Имущество по адресу: Волгоградская область, ст. Кумылженская, "
            "ул. Советская, д. 20.",
            "Волгоградская область, ст. Кумылженская, ул. Советская, д. 20",
        ),
    }
    html = "".join(
        f'<div class="bid-item"><a href="/bids/lot/?n={lot_id}">'
        f'<div class="title">{title}</div></a></div>'
        for lot_id, (title, _expected) in samples.items()
    )

    lots = BidExpertClient().parse_listing_html(html, filters=BidExpertSearchFilters(category="realty"))

    assert {lot.external_id: lot.address for lot in lots} == {
        f"bidexpert:{lot_id}": expected for lot_id, (_title, expected) in samples.items()
    }


def test_bidexpert_isolates_adjacent_cards_and_builds_working_absolute_url() -> None:
    html = """
    <div class="lots-wrapper">
      <div class="bid-item">
        <a href="/bids/lot/?n=1120320">
          <div class="title">Чужой земельный участок</div>
          <div>315 957 ₽</div>
        </a>
      </div>
      <div class="bid-item">
        <a href="/bids/lot/?n=1121014">
          <div class="title">Нежилое помещение, кадастровый номер 50:46:0010101:10</div>
          <div class="start-price">4 250 000 ₽</div>
        </a>
      </div>
    </div>
    """
    lots = BidExpertClient().parse_listing_html(
        html, filters=BidExpertSearchFilters(category="realty")
    )

    reported = next(lot for lot in lots if lot.external_id == "bidexpert:1121014")
    assert reported.title.startswith("Нежилое помещение")
    assert "Чужой земельный" not in reported.description
    assert reported.start_price == 4_250_000
    assert reported.lot_url == "https://bidexpert.ru/bids/lot/?n=1121014"
    assert reported.source_url == reported.lot_url


def test_bidexpert_title_region_is_persisted_when_address_and_cadastre_are_absent() -> None:
    html = """
    <div class="bid-item"><a href="/bids/lot/?n=944718">
      <div class="title">Лот №944718 Липецкая область Прием заявок Земельные участки земельный участок</div>
      <div class="application-submit-end"><span>24-02-2027, 21:00</span></div>
    </a></div>
    """
    lot = BidExpertClient().parse_listing_html(
        html, filters=BidExpertSearchFilters(category="land")
    )[0]
    assert lot.region_slug == "48"
    assert lot.region_name == "Липецкая область"
    assert lot.raw_data["region_code"] == "48"

def test_bidexpert_detail_uses_lot_card_location_not_footer_or_related_cards() -> None:
    html = """
    <html><head><title>
      Информация о праве граждан участвовать в аукционе, лот №944717
    </title></head><body>
      <div class="section-title">Земельный участок</div>
      <div class="bid-card">
        <div class="bid-card-content-item">
          <div class="title">Описание лота:</div>
          <div class="content">земельный участок</div>
        </div>
        <div class="bid-card-content-item">
          <div class="title">Месторасположение:</div>
          <div class="content">
            Липецкая область, обл Липецкая, м.о. Липецкий, с Ивово, ул Лесная
          </div>
        </div>
      </div>
      <div class="bids-card-description">
        Чужой земельный участок, кадастровый номер 22:43:020001:1274
      </div>
      <div class="footer">
        Адрес 117545, г. Москва, ш. Варшавское, д. 129 к. 3
      </div>
    </body></html>
    """
    lot = BidExpertClient().parse_detail_html(
        html,
        lot_id="944717",
        endpoint="https://bidexpert.ru/bids/lot/?n=944717",
    )

    assert lot.address == (
        "Липецкая область, обл Липецкая, м.о. Липецкий, с Ивово, ул Лесная"
    )
    assert lot.region_slug == "48"
    assert lot.region_name == "Липецкая область"
    assert lot.cadastral_number is None
    assert "Москва" not in lot.address
    assert lot.raw_data["source"] == "bidexpert_detail_html"


def test_bidexpert_detail_ignores_conditional_cadastral_number_and_keeps_asset_address() -> None:
    html = """
    <html><head><title>
      Земельный участок с условным кадастровым номером 67:14:1380101:ЗУ1,
      лот №919738
    </title></head><body>
      <div class="section-title">
        Земельный участок с условным кадастровым номером 67:14:1380101:ЗУ1
      </div>
      <div class="bid-card">
        <div class="bid-card-content-item">
          <div class="title">Описание лота:</div>
          <div class="content">
            Земельный участок с условным кадастровым номером 67:14:1380101:ЗУ1
            площадь 1231 по адресу Российская Федерация, Смоленская область,
            Починковский муниципальный округ, напротив д. 40
          </div>
        </div>
        <div class="bid-card-content-item">
          <div class="title">Месторасположение:</div>
          <div class="content">
            Смоленская область, обл Смоленская, м.о. Починковский, д Шанталово
          </div>
        </div>
      </div>
    </body></html>
    """
    lot = BidExpertClient().parse_detail_html(
        html,
        lot_id="919738",
        endpoint="https://bidexpert.ru/bids/lot/?n=919738",
    )

    assert lot.cadastral_number is None
    assert lot.address is not None
    assert "Смоленская область" in lot.address
    assert "ЗУ1" not in (lot.cadastral_number or "")


def test_bidexpert_connector_exposes_exact_detail_without_bulk_enrichment() -> None:
    connector = BidExpertConnector()
    sentinel = object()
    calls = []

    def fake_fetch(external_id):
        calls.append(external_id)
        return sentinel

    connector.client.fetch_lot_detail = fake_fetch
    result = asyncio.run(connector.fetch_lot("bidexpert:944717"))

    assert result is sentinel
    assert calls == ["bidexpert:944717"]
    assert "detail" in connector.capabilities
    assert "detail_enrichment" not in connector.capabilities


def test_bidexpert_detail_prefers_current_procedure_stage_and_named_dates() -> None:
    html = '''<html><head><title>Лот №1113211</title></head><body>
    <div class="section-title">Нежилое помещение</div>
    <div class="bid-card"><div class="bid-card-content-item">
      <div class="title">Статус:</div><div class="content">Опубликован</div>
    </div></div>
    <div class="stages-list">
      <div class="stage-item"><div class="title">Прием заявок</div>
        <div class="date">19-10-2026, 12:00</div><div class="date">10-12-2026, 23:55</div></div>
      <div class="stage-item"><div class="title">Дата проведения торгов:</div>
        <div class="date">09-11-2026, 06:00</div></div>
      <div class="stage-item current"><div class="title">Процедура завершена</div></div>
    </div></body></html>'''
    lot = BidExpertClient().parse_detail_html(html, lot_id="1113211", endpoint="https://bidexpert.ru/bids/lot/?n=1113211")
    assert lot.auction_status == "closed"
    assert lot.application_start_at.isoformat() == "2026-10-19T12:00:00"
    assert lot.application_deadline.isoformat() == "2026-12-10T23:55:00"
    assert lot.auction_at.isoformat() == "2026-11-09T06:00:00"



@pytest.mark.parametrize("card_status,stage_title,date,expected", [
    ("Прием заявок", "Дата проведения торгов:", "19-11-2026, 06:00", "active"),
    ("Приём заявок", "Дата проведения торгов:", "01-01-2020, 06:00", "active"),
    ("Прием заявок", "Дата проведения торгов:", "01-01-2099, 06:00", "active"),
    ("Опубликован", "Дата проведения торгов:", "19-11-2026, 06:00", "unknown"),
    ("Прием заявок", "Прием заявок завершен", "19-11-2026, 06:00", "unknown"),
    ("Прием заявок", "Процедура завершена", "19-11-2026, 06:00", "closed"),
    ("Торги отменены", "Дата проведения торгов:", "19-11-2026, 06:00", "closed"),
])
def test_highlighted_date_does_not_hide_explicit_card_status_or_imply_closure(card_status,stage_title,date,expected):
    html=f"""<html><head><title>Лот №123456</title></head><body>
    <div class="section-title">Земельный участок</div>
    <div class="bid-card"><div class="bid-card-content-item">
    <div class="title">Статус:</div><div class="content">{card_status}</div></div></div>
    <div class="stages-list"><div class="stage-item current">
    <div class="title">{stage_title}</div><div class="date">{date}</div></div></div>
    </body></html>"""
    parsed=BidExpertClient().parse_detail_html(html,lot_id="123456",endpoint="https://bidexpert.ru/bids/lot/?n=123456")
    assert parsed.auction_status==expected
    assert parsed.raw_data["current_stage_evidence"]
    if expected=="active":
        assert parsed.raw_data["detail_status_evidence"]==card_status



def test_bidexpert_zero_is_not_published_as_a_sale_price():
    client = BidExpertClient()
    detail = client.parse_detail_html("""
    <title>Лот №14</title><div class="section-title">Извещение о земельном участке</div>
    <div class="bid-card"><div class="bid-card-content-item">
      <span class="title">Начальная цена</span><span class="value">0,00 ₽</span>
    </div></div>""", lot_id="14", endpoint="fixture")
    listing = client.parse_listing_html("""
    <div class="bid-item"><a href="/bids/lot/?n=14"><div class="title">Земельный участок</div>
      <div class="start-price">0 ₽</div></a></div>""", filters=BidExpertSearchFilters(category="land"))
    assert detail.start_price is None
    assert listing[0].start_price is None


def test_title_deadline_never_replaces_the_native_lot_id_and_sources_are_canonical():
    html = """
    <div class="bid-item">
      <a href="https://bidexpert.ru/bids/lot/?n=1512">
        <span class="title">Участок. Подача заявок до: 14-01-2027, 09:00 (МСК)</span>
      </a>
      <a href="/bids/lot/?n=1512" aria-label="фото"></a>
      <a href="https://outside.test/bids/lot/?n=777">Не лот этого источника</a>
    </div>
    <div class="bid-item"><a href="/bids/lot/?n=23&amp;n=27">Противоречивый ID</a></div>
    <div class="bid-item"><a href="https://bidexpert.ru@outside.test/bids/lot/?n=4">Не лот</a></div>
    <div class="bid-item"><a href="https://outside.test/bids/lot/?n=5">Не лот</a></div>
    """
    lots = BidExpertClient().parse_listing_html(html, filters=BidExpertSearchFilters())
    assert [lot.external_id for lot in lots] == ["bidexpert:1512"]
    assert lots[0].source_url == "https://bidexpert.ru/bids/lot/?n=1512"
    assert lots[0].application_deadline.isoformat() == "2027-01-14T09:00:00"


def test_verified_detail_refresh_recovers_named_fields_and_explicit_timezones(monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace
    from bankrotai.services.map_auction_dates import fetch_dates

    url = "https://bidexpert.ru/bids/lot/?n=1121014"
    connector = BidExpertConnector()
    html = """<html><title>Карточка, лот №1121014</title><body>
      <div class="bid-info"><div class="bid-card">
        <div class="bid-card-content-item"><div class="title">Дата и время начала приема заявок:</div>
          <div class="content">18.12.2026 в 00:00 (UTC)</div></div>
        <div class="bid-card-content-item"><div class="title">Окончание подачи заявлений:</div>
          <div class="content">19.01.2027, 11:30 +05:30</div></div>
        <div class="bid-card-content-item"><div class="title">Дата и время проведения торгов:</div>
          <div class="content">22.01.2027, 10:00 (МСК+2)</div></div>
        <div class="bid-card-content-item"><div class="title">Форма проведения торгов:</div>
          <div class="content">Электронный аукцион</div></div>
      </div></div>
      <section><div class="bid-info"><div class="bid-card-content-item"><div class="title">Дата торгов:</div>
          <div class="content">22.02.2027, 10:00 (МСК)</div></div></div></section>
      </body></html>"""
    monkeypatch.setattr(connector.client, "_get_detail_with_retry", lambda u: SimpleNamespace(text=html, url=u))
    row = SimpleNamespace(source_system="bidexpert.ru", external_id="bidexpert:1121014")
    detail = asyncio.run(fetch_dates(connector, row))
    assert detail.source_url == url
    assert (detail.application_start_at, detail.application_deadline, detail.auction_at) == (
        datetime(2026, 12, 18, 3), datetime(2027, 1, 19, 9), datetime(2027, 1, 22, 8),
    )


def test_known_bidexpert_notice_keeps_the_two_application_clocks_not_bidding_placeholder():
    from datetime import datetime

    html = """<title>Лот №1150655</title><div class="bid-info">
    <div class="bids-stages"><div class="stages-list">
      <div class="stage-item current"><div class="title">Прием заявок:</div><div class="dates">
        <div class="date-item"><div class="prefix">с</div><div class="date">04-12-2026, 03:00</div></div>
        <div class="date-item"><div class="prefix">по</div><div class="date">03-01-2027, 12:00</div></div>
      </div></div>
      <div class="stage-item"><div class="title">Дата проведения торгов:</div>
        <div class="date">23-12-2026, 00:00</div></div>
    </div></div><div class="bid-card">
      <div class="bid-card-content-item"><div class="title">Форма проведения торгов:</div>
        <div class="content">Сообщение о предоставлении (реализации)</div></div>
    </div></div>"""
    lot = BidExpertClient().parse_detail_html(html, lot_id="1150655", endpoint="fixture")
    assert lot.application_start_at == datetime(2026, 12, 4, 3)
    assert lot.application_deadline == datetime(2027, 1, 3, 12)
    assert lot.auction_at is None


@pytest.mark.parametrize("clock", ["22.01.2027", "22.01.2027 10:00 UTC-19", "22.01.2027 10:00 UTC+",
                                "22.01.2027 10:00 местное время", "22.01.2027 10:00 (YEKT)"])
def test_bidexpert_does_not_invent_invalid_auction_timestamp(clock):
    lot = BidExpertClient().parse_detail_html(f"""<title>Лот №491</title><div class="bid-card">
        <div class="bid-card-content-item"><div class="title">Дата торгов:</div>
          <div class="content">{clock}</div></div></div>""", lot_id="491", endpoint="fixture")
    assert lot.auction_at is None


@pytest.mark.parametrize("local_number", ["1", "10495", "218437"])
def test_bidexpert_local_lot_number_requires_independent_card_url(local_number):
    endpoint = "https://bidexpert.ru/bids/lot/?n=1145684"
    marker = f'<input name="page" type="hidden" value="{endpoint}"/>'
    html = f"""<html><head><title>ЛОТ № {local_number}, лот №1145684</title></head>
        <body>{marker}<div class="section-title">Земельный участок</div>
        <div class="bid-info"><div class="bid-card">
        <div class="bid-card-content-item"><div class="title">Описание лота:</div>
        <div class="content">Земельный участок, кадастровый номер 34:16:050002:898</div></div>
        </div></div></body></html>"""
    client = BidExpertClient()
    item = client.parse_detail_html(html, lot_id="1145684", endpoint=endpoint)
    assert item.external_id == "bidexpert:1145684"
    assert item.cadastral_number == "34:16:050002:898"
    for invalid in (
        html.replace(marker, ""), html.replace(marker, marker * 2),
        html.replace("n=1145684", "n=1145685"), html.replace("№1145684", "№1145685"),
        html.replace(f"№ {local_number},", "№ 1145687,"), html.replace(f"№ {local_number},", "№ 1, лот № 2,"),
    ):
        with pytest.raises(ValueError, match="identity mismatch"):
            client.parse_detail_html(invalid, lot_id="1145684", endpoint=endpoint)
    with pytest.raises(ValueError, match="identity mismatch"):
        client.parse_detail_html(html, lot_id="1", endpoint=endpoint)


@pytest.mark.parametrize(("amount", "expected"), [
    ("Начальная цена: 12 345,67 ₽", 12345.67),
    ("Задаток 10 000 ₽", None),
    ("1 500 ₽/мес.", None),
    ("12 000 ₽</div><div class='start-price'>14 000 ₽", None),
])
def test_legacy_price_requires_single_initial_amount(amount, expected):
    html = f"""<div class="bid-item"><a href="https://bidexpert.ru/bids/lot/?n=1072939">
        <div class="title">Нежилое помещение</div><div class="start-price">{amount}</div></a></div>"""
    lot, = BidExpertClient().parse_listing_html(html, filters=BidExpertSearchFilters())
    assert lot.start_price == expected
