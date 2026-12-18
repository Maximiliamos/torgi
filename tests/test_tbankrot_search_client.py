import asyncio
from datetime import datetime

from bankrotai.connectors.registry.tbankrot import TBankrotConnector
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_address
from bankrotai.scrapers import ParsedLotData, TBankrotClient, TBankrotSearchFilters
import json


def test_tbankrot_search_params_match_site_form_fields():
    filters = TBankrotSearchFilters(
        search_text="квартира",
        region="999",
        price_min=100000,
        price_max=2500000,
        lot_number="7523707",
        trade_type="public",
        photo_only=True,
        debtor="Иванов",
        auction_manager="Петров",
        organizer="Организатор",
        stop_words="доля",
        show_closed=True,
        show_paused=True,
        page=3,
    )

    params = TBankrotClient()._build_query_params(filters)

    assert ("p", "search") in params
    assert ("search", "квартира") in params
    assert ("region[]", "999") in params
    assert ("start_p1", "100000") in params
    assert ("start_p2", "2500000") in params
    assert ("num", "7523707") in params
    assert ("parent_cat", "2") in params
    assert ("sub_cat", "3,4,5") in params
    assert ("type_1", "on") in params
    assert ("type_2", "on") not in params
    assert ("photo", "1") in params
    assert ("debtor", "Иванов") in params
    assert ("au", "Петров") in params
    assert ("org", "Организатор") in params
    assert ("stop", "доля") in params
    assert ("show_closed", "1") in params
    assert ("show_paused", "1") in params
    assert ("page", "3") in params


def test_tbankrot_first_page_does_not_force_sort_or_page():
    params = TBankrotClient()._build_query_params(TBankrotSearchFilters())

    assert ("p", "search") in params
    assert not any(name == "sort" for name, _value in params)
    assert not any(name == "sort_order" for name, _value in params)
    assert not any(name == "page" for name, _value in params)


def test_tbankrot_can_select_one_real_estate_category():
    params = TBankrotClient()._build_query_params(
        TBankrotSearchFilters(category_codes="5")
    )

    assert ("parent_cat", "2") in params
    assert ("sub_cat", "5") in params


def test_tbankrot_regional_page_uses_slug_url_and_page_size_cookie():
    filters = TBankrotSearchFilters(region="1", page=1, page_size=100)
    client = TBankrotClient()

    params = client._build_query_params(filters)
    url = client._prepare_url(params, filters)
    client._set_page_item_count(filters.page_size)

    assert url.startswith("https://tbankrot.ru/torgi/r/respublika-adygeya?")
    assert ("p", "search") not in params
    assert ("region[]", "1") not in params
    assert ("sort", "created") in params
    assert ("sort_order", "desc") in params
    assert ("show_period", "all") in params
    assert ("page", "1") in params
    assert client.session.cookies.get("pageitemcount") == "100"


def test_tbankrot_regional_path_is_resolved_for_all_region_labels():
    client = TBankrotClient()

    assert client._regional_path("70") == "tulskaya-oblast"
    assert client._regional_path("87") == "respublika-tyva"
    assert client._regional_path("76") == "hanty-mansiyskiy-ao"


def test_tbankrot_tula_search_uses_regional_url_not_legacy_region_param():
    filters = TBankrotSearchFilters(region="70", page=1, page_size=100)
    client = TBankrotClient()

    params = client._build_query_params(filters)
    url = client._prepare_url(params, filters)

    assert url.startswith("https://tbankrot.ru/torgi/r/tulskaya-oblast?")
    assert ("p", "search") not in params
    assert ("region[]", "70") not in params
    assert ("show_period", "all") in params


def test_tbankrot_region_slug_uses_official_cadastral_region_code():
    client = TBankrotClient()

    assert client._official_region_code("Ярославская область") == "76"
    assert client._official_region_code("Тульская область") == "71"
    assert client._official_region_code("Ярославская область", "76:14:030102:303") == "76"


def test_tbankrot_region_filter_accepts_official_code_name_and_slug():
    assert TBankrotClient.normalize_region_filter("76") == "84"
    assert TBankrotClient.normalize_region_filter("Ярославская область") == "84"
    assert TBankrotClient.normalize_region_filter("yaroslavl") == "84"
    assert TBankrotClient.normalize_region_filter("84") == "84"


def test_tbankrot_normalized_lot_keeps_site_region_code_in_raw_data():
    item = ParsedLotData(
        external_id="1",
        title="Земельный участок",
        url="https://tbankrot.ru/item?id=1",
        cadastral_number="76:14:030102:303",
    )

    lot = TBankrotClient()._normalize_parsed_lot(
        item,
        filters=TBankrotSearchFilters(region="84"),
        raw_endpoint="https://tbankrot.ru/torgi/r/yaroslavskaya-oblast",
    )

    assert lot.region_slug == "76"
    assert lot.region_name == "Ярославская область"
    assert lot.raw_data["tbankrot_region_code"] == "84"
    assert lot.raw_data["region_code"] == "76"


def test_tbankrot_search_all_uses_total_pages_even_when_page_size_cookie_is_ignored():
    class FakeClient(TBankrotClient):
        def search_filtered_lots(self, filters):
            lots = [
                type("Lot", (), {"external_id": f"lot-{filters.page}-{idx}"})()
                for idx in range(2)
            ]
            return lots, {"total_pages": 3}

    lots, meta = FakeClient().search_all_lots(
        TBankrotSearchFilters(region="70", page_size=100),
        max_items=None,
    )

    assert len(lots) == 6
    assert meta["pages_loaded"] == 3
    assert meta["stop_reason"] == "last_page"


def test_tbankrot_listing_html_normalizes_to_lot():
    html = """
    <div class="lot_container">
      <div class="lot" data-id="7523707"></div>
      <p class="lot_title"><a href="/item?id=7523707">Toyota Camry 2021 г.</a></p>
      <a class="lot_num">Лот 7523707</a>
      <div class="lot_description"><div class="text">Адрес: г. Ярославль, ул. Ленина, 1</div></div>
      <div class="lot_prices"><div class="current_price"><span>1 824 000,00 ₽</span></div></div>
      <div class="inline_dates"><div class="date">Идут торги</div><div class="date">Осталось 5 дней</div></div>
    </div>
    """

    client = TBankrotClient()
    lots = client._parse_listing_html(
        html,
        filters=TBankrotSearchFilters(region="84"),
        raw_endpoint="https://tbankrot.ru/?p=search&region%5B%5D=84",
    )

    assert len(lots) == 1
    lot = lots[0]
    assert lot.external_id == "tbankrot:7523707"
    assert lot.source == "tbankrot"
    assert lot.source_system == "tbankrot.ru"
    assert lot.region_name == "Ярославская область"
    assert lot.current_price == 1824000.0
    assert lot.lot_url == "https://tbankrot.ru/item?id=7523707"
    assert lot.raw_data["raw_endpoint"].startswith("https://tbankrot.ru/")


def test_tbankrot_listing_normalizes_application_and_auction_dates():
    html = """
    <div class="lot_container">
      <div class="lot" data-id="7842289"></div>
      <p class="lot_title"><a href="/item?id=7842289">Нежилое помещение</a></p>
      <div class="lot_description"><div class="text">Ярославль, ул. Бахвалова, 3а</div></div>
      <div class="inline_dates">
        <div class="date" title="Приём заявок до: 18.08.26 15:00">Приём заявок</div>
        <div class="date" title="Начало торгов: 21.08.26 10:00">Торги</div>
      </div>
    </div>
    """

    lot = TBankrotClient()._parse_listing_html(html)[0]

    assert lot.application_deadline == datetime(2026, 8, 18, 15, 0)
    assert lot.auction_at == datetime(2026, 8, 21, 10, 0)
    assert lot.auction_timezone == "Europe/Moscow"


def test_tbankrot_stage_end_is_not_treated_as_whole_public_offer_end():
    html = """
    <div class="lot_container">
      <div class="lot" data-id="7991236"></div>
      <p class="lot_title"><a href="/item?id=7991236">Земельный участок</a></p>
      <div class="lot_description"><div class="text">Ярославская область</div></div>
      <div class="inline_dates">
        <div class="date">Идут торги</div>
        <div class="date" title="Окончание этапа: 14.09.26 10:00">1/19 Осталось 6 дней</div>
      </div>
    </div>
    """

    lot = TBankrotClient()._parse_listing_html(html)[0]

    assert lot.application_deadline is None
    assert lot.auction_at is None
    assert lot.next_price_reduction_at == datetime(2026, 9, 14, 10, 0)


def test_tbankrot_detail_extracts_distinct_current_start_and_minimum_prices():
    html = """
    <div class="price_info">
      <div class="start_price"><p class="h6">начальная цена</p><p class="sum ajax">4 500 000 ₽</p></div>
      <div class="cur_price"><p class="h6">текущая цена</p><p class="green semibold">4 275 000 ₽</p></div>
      <div class="min_price"><p class="h6">минимальная цена</p><p class="semibold">450 000 ₽</p></div>
    </div>
    <div class="lot_photo only_biz" style="background-image:url('/img/blur/blur_7991236.jpg')"></div>
    <img class="lot-image" data-src="/uploads/7991236/real.jpg">
    """

    fields = TBankrotClient().parse_detail_html(html, "https://tbankrot.ru/item?id=7991236")

    assert fields["start_price"] == 4_500_000
    assert fields["current_price"] == 4_275_000
    assert fields["minimum_price"] == 450_000
    assert fields["image_urls"] == ["https://tbankrot.ru/uploads/7991236/real.jpg"]


def test_tbankrot_detail_does_not_publish_paid_blurred_placeholder_as_photo():
    html = """
    <div class="lot_photo only_biz" style="background-image:url('/img/blur/blur_7991236.jpg')"></div>
    """

    fields = TBankrotClient().parse_detail_html(html, "https://tbankrot.ru/item?id=7991236")

    assert fields["image_urls"] == []


def test_tbankrot_detail_extracts_deadline_and_auction_date() -> None:
    html = """
    <div>Дата окончания заявок: 18.03.2021 23:59</div>
    <div>Дата проведения: 22.03.2021 10:00</div>
    <div>Торги завершены</div>
    """

    fields = TBankrotClient().parse_detail_html(html, "https://tbankrot.ru/item?id=7896849")

    assert fields["application_deadline"] == datetime(2021, 3, 18, 23, 59)
    assert fields["auction_at"] == datetime(2021, 3, 22, 10, 0)
    assert fields["auction_status"] == "closed"


def test_tbankrot_enrichment_repairs_missing_detail_fields(monkeypatch) -> None:
    connector = TBankrotConnector()
    monkeypatch.setattr(connector.client, "fetch_detail_fields", lambda _url: {
        "detail_identity_verified": True,
        "detail_external_id": "tbankrot:7896849",
        "start_price": 3_500_000,
        "current_price": 3_342_780,
        "application_deadline": datetime(2026, 10, 20, 18, 0),
        "auction_at": datetime(2026, 10, 23, 10, 0),
        "auction_status": "closed",
        "image_urls": [],
        "detail_url": "https://tbankrot.ru/item?id=7896849",
    })
    lot = NormalizedLot(
        external_id="tbankrot:7896849",
        source="tbankrot",
        source_system="tbankrot.ru",
        title="Квартира",
        description="",
        category="real_estate",
        region_slug="50",
        region_name="Московская область",
        address="Московская область, г. Электросталь, ул. Мира, д. 2",
        cadastral_number="50:46:0020401:120",
        vin=None,
        area=45.6,
        start_price=None,
        current_price=3_342_780,
        auction_status="unknown",
        lot_url="https://tbankrot.ru/item?id=7896849",
        source_url="https://tbankrot.ru/item?id=7896849",
        detail_level="search",
        raw_data={},
    )

    enriched = asyncio.run(connector.enrich_lot(lot))

    assert enriched.start_price == 3_500_000
    assert enriched.application_deadline == datetime(2026, 10, 20, 18, 0)
    assert enriched.auction_at == datetime(2026, 10, 23, 10, 0)
    assert enriched.auction_status == "closed"
    assert enriched.detail_level == "detail"
    assert enriched.raw_data["detail_dates_verified"] is True




def test_tbankrot_enrichment_fetches_detail_when_only_auction_date_is_missing(monkeypatch) -> None:
    connector = TBankrotConnector()
    calls = []
    monkeypatch.setattr(connector.client, "fetch_detail_fields", lambda url: (
        calls.append(url) or {
            "detail_identity_verified": True,
            "detail_external_id": "tbankrot:7896849",
            "start_price": 3_500_000,
            "current_price": 3_342_780,
            "application_deadline": datetime(2026, 10, 20, 18, 0),
            "auction_at": datetime(2026, 10, 23, 10, 0),
            "auction_status": "closed",
            "image_urls": [],
            "detail_url": url,
        }
    ))
    lot = NormalizedLot(
        external_id="tbankrot:7896849",
        source="tbankrot",
        source_system="tbankrot.ru",
        title="Квартира",
        description="",
        category="real_estate",
        region_slug="50",
        region_name="Московская область",
        address="Московская область, г. Электросталь, ул. Мира, д. 2",
        cadastral_number="50:46:0020401:120",
        vin=None,
        area=45.6,
        start_price=None,
        current_price=3_342_780,
        auction_status="closed",
        lot_url="https://tbankrot.ru/item?id=7896849",
        source_url="https://tbankrot.ru/item?id=7896849",
        detail_level="search",
        raw_data={},
        application_deadline=datetime(2026, 10, 20, 18, 0),
        auction_at=None,
    )

    enriched = asyncio.run(connector.enrich_lot(lot))

    assert calls == ["https://tbankrot.ru/item?id=7896849"]
    assert enriched.auction_at == datetime(2026, 10, 23, 10, 0)
    assert enriched.start_price == 3_500_000
    assert enriched.raw_data["detail_enrichment_version"] == 8


def test_tbankrot_address_stops_before_encumbrance_metadata() -> None:
    text = (
        'Адрес: Московская область, г. Электросталь, ул. Мира, д. 2, кв. 17 '
        'Обременение: Находится в залоге ПАО "Сбербанк"'
    )

    assert extract_address(text) == "Московская область, г. Электросталь, ул. Мира, д. 2, кв. 17"


def test_tbankrot_detail_recognizes_explicit_completed_status():
    html = """
    <h1>Торги №7842289 - Нежилое помещение</h1>
    <div class="lot_status">Торги завершены</div>
    """

    fields = TBankrotClient().parse_detail_html(html, "https://tbankrot.ru/item?id=7842289")

    assert fields["auction_status"] == "closed"


def test_tbankrot_regional_card_without_title_link_is_parsed():
    html = """
    <div class="lot_container">
      <div class="lot" data-id="7755288">
        <div class="lot_title">
          <a class="lot_num" href="/item?id=7755288">7755288</a>
          <a class="link_new_tab" href="/item?id=7755288"></a>
          <span class="lot_number">Лот 1</span>
        </div>
        <div class="lot_description"><div class="text">Легковой автомобиль LADA Vesta 2023 г.</div></div>
        <div class="lot_prices"><div class="current_price"><span>810 000,00 ₽</span></div></div>
      </div>
    </div>
    """

    lots = TBankrotClient()._parse_listing_html(
        html,
        filters=TBankrotSearchFilters(region="1"),
        raw_endpoint="https://tbankrot.ru/torgi/r/respublika-adygeya",
    )

    assert len(lots) == 1
    assert lots[0].external_id == "tbankrot:7755288"
    assert lots[0].title.startswith("Легковой автомобиль")
    assert lots[0].current_price == 810000.0


def test_tbankrot_online_search_keeps_only_real_estate(monkeypatch):
    html = """
    <div class="lot_container">
      <div class="lot" data-id="100">
      </div>
      <p class="lot_title"><a href="/item?id=100">Легковой автомобиль</a></p>
      <div class="lot_description"><div class="text">Автомобиль LADA Vesta</div></div>
    </div>
    <div class="lot_container">
      <div class="lot" data-id="200">
      </div>
      <p class="lot_title"><a href="/item?id=200">Нежилое здание</a></p>
      <div class="lot_description"><div class="text">Здание, кадастровый номер 76:01:000001:1</div></div>
    </div>
    """

    class Response:
        url = "https://tbankrot.ru/?p=search"
        text = html

        @staticmethod
        def raise_for_status():
            return None

    client = TBankrotClient()
    monkeypatch.setattr(client.session, "get", lambda *args, **kwargs: Response())

    lots, meta = client.search_filtered_lots(TBankrotSearchFilters())

    assert [lot.external_id for lot in lots] == ["tbankrot:100", "tbankrot:200"]
    assert meta["loaded"] == 2
    assert meta["warnings"]
    assert lots[0].raw_data["passes_investment_real_estate_filter"] is False
    assert lots[1].raw_data["passes_investment_real_estate_filter"] is True


def test_tbankrot_extracts_site_result_total() -> None:
    html = """
    <div class="search_result_col"><div><span>Найдено лотов:</span><b class="default">641</b></div></div>
    <span class="gray_upper">641 аукционов</span>
    """

    assert TBankrotClient()._extract_search_total(html) == 641


def test_tbankrot_rejects_login_limited_nationwide_listing(monkeypatch) -> None:
    html = """
    <div class="search_result_col not_auth">
      <span>Найдено лотов:</span><b class="default">54 616</b>
    </div>
    <div class="blockModal"><p>Для просмотра лотов зарегистрируйтесь или войдите</p></div>
    <div class="lot_list_container blur">
      <div class="lot_container"><div class="lot" data-id="7962479"></div></div>
    </div>
    """

    class Response:
        url = "https://tbankrot.ru/?p=search&parent_cat=2&sub_cat=3%2C4%2C5"
        text = html

        @staticmethod
        def raise_for_status():
            return None

    client = TBankrotClient()
    monkeypatch.setattr(client.session, "get", lambda *args, **kwargs: Response())

    try:
        client.search_filtered_lots(TBankrotSearchFilters())
    except RuntimeError as exc:
        assert "access_limited" in str(exc)
        assert "54616" in str(exc)
        assert "only 1 cards" in str(exc)
    else:
        raise AssertionError("access-limited listing must not be treated as a complete page")


def test_tbankrot_loads_only_tbankrot_session_cookies(tmp_path) -> None:
    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text(json.dumps({"cookies": [
        {"name": "session", "value": "secret", "domain": ".tbankrot.ru", "path": "/"},
        {"name": "foreign", "value": "ignore", "domain": ".example.com", "path": "/"},
    ]}), encoding="utf-8")

    client = TBankrotClient(cookie_file=str(cookie_file))

    assert client.session.cookies.get("session", domain=".tbankrot.ru") == "secret"
    assert client.session.cookies.get("foreign") is None

def test_tbankrot_detail_recognizes_reported_paused_status() -> None:
    html = """
    <div class="lot_status">Торги приостановлены</div>
    <div class="price_info">
      <div class="start_price">
        <p class="h6">начальная цена</p>
        <p class="sum">3 731 400 ₽</p>
      </div>
      <div class="cur_price">
        <p class="h6">текущая цена</p>
        <p class="green semibold">2 611 980 ₽</p>
      </div>
      <div class="min_price">
        <p class="h6">минимальная цена</p>
        <p class="semibold">2 611 980 ₽</p>
      </div>
    </div>
    """

    fields = TBankrotClient().parse_detail_html(
        html,
        "https://tbankrot.ru/item?id=7903020",
    )

    assert fields["auction_status"] == "paused"
    assert fields["start_price"] == 3_731_400
    assert fields["current_price"] == 2_611_980
    assert fields["minimum_price"] == 2_611_980


def test_tbankrot_exact_panel_excludes_recommendation_status_and_address() -> None:
    html = '''<div class="lot_head"><h1>Торги №12345 - Квартира</h1></div>
    <div id="lot_info" data-id="12345">
      <span>Торги приостановлены</span>
      <div class="lot_text">Квартира, кадастровый номер 76:23:011201:3136</div>
      <div class="lot_address_line"><span class="value">Ярославль, ул. Труфанова, д.29</span></div>
    </div><div>Торги завершены. Адрес: Москва, ул. Чужая, д.1</div>'''
    fields = TBankrotClient().parse_detail_html(html, "https://tbankrot.ru/item?id=12345")
    assert fields["auction_status"] == "paused"
    assert fields["detail_identity_verified"]
    assert fields["cadastral_numbers"] == ["76:23:011201:3136"]
    assert "Москва" not in fields["address"]
    try:
        TBankrotClient().parse_detail_html(html, "https://tbankrot.ru/item?id=54321")
    except ValueError as exc:
        assert "identity mismatch" in str(exc)
    else:
        raise AssertionError("Foreign exact-ID panel must fail closed")


def test_application_end_and_price_are_not_proof_of_trade_completion_or_activity():
    client = TBankrotClient()
    for text in ("Текущая цена 1 000 000 ₽", "Прием заявок завершен", "Приём заявок окончен"):
        assert client.parse_detail_html("<div>" + text + "</div>", "https://tbankrot.ru/item?id=1")["auction_status"] == "unknown"
    for text, expected in (("Торги отменены", "closed"), ("Торги завершены", "closed"),
                           ("Прием заявок завершен. Идут торги", "active")):
        assert client.parse_detail_html("<div>" + text + "</div>", "https://tbankrot.ru/item?id=1")["auction_status"] == expected
