from datetime import datetime
import re
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
import pytest
from bs4 import BeautifulSoup

from bankrotai.scraper_contracts import LotOnlineSearchFilters
from bankrotai.domain import NormalizedLot
from bankrotai.scrapers import LotOnlineClient, is_sale_real_estate_lot


def identified_detail_fixture(response):
    """Put reduced field fixtures inside the real exact-product envelope."""
    document = BeautifulSoup(response.content, "lxml")
    title = document.title.get_text() if document.title else ""
    parts = urlsplit(response.url)
    native = parse_qs(parts.query).get("product_id", [parts.path.rsplit("/", 1)[-1]])[0]
    body = document.body or document
    form = document.new_tag("form", attrs={"name": f"product_form_{native}"})
    heading = document.new_tag("h1", attrs={"class": "ty-product-block-title"})
    heading.string = title
    form.append(heading)
    form.append(document.new_tag("input", attrs={"name": f"product_data[{native}][product_id]", "value": native}))
    for node in list(body.contents):
        form.append(node.extract())
    response.content = str(form).encode("utf-8")


LISTING_HTML = """
<html><body>
  <div class="ty-grid-list__item">
    <input name="product_data[1759164][product_id]" value="1759164">
    <img class="ty-pict cm-image" data-src="https://catalog.lot-online.ru/cdn/bkr/353x254/lot-1759164.jpg">
    <a class="product-title"
       href="/index.php?dispatch=products.view&amp;product_id=1759164"
       title="Земельный участок, Ярославская область, кадастровый номер 76:23:010101:42">
       Земельный участок...
    </a>
    <span class="ty-price-num">7&nbsp;090&nbsp;000</span>
    <span class="ty-grid-list__product-code">РАД-453717</span>
  </div>
  <div class="ty-pagination">
    <span class="ty-pagination__selected">1</span>
    <a href="/index.php?dispatch=categories.view&amp;category_id=1&amp;page=2">2</a>
  </div>
</body></html>
"""


def test_builds_public_catalogue_query_for_yaroslavl() -> None:
    filters = LotOnlineSearchFilters(
        search_text="склад",
        region_feature="24392",
        archive_mode="false",
        page=2,
        page_size=96,
    )

    params = LotOnlineClient()._build_query_params(filters)

    assert params["dispatch"] == "categories.view"
    assert params["category_id"] == "1"
    assert params["features_hash"] == "171-24392"
    assert params["filter_fields[is_archive]"] == "false"
    assert params["filter_fields[is_aggregator]"] == "all"
    assert params["q"] == "склад"
    assert params["page"] == "2"


def test_yaroslavl_region_accepts_official_code_and_name() -> None:
    for value in ("76", "Ярославская область", "yaroslavl"):
        params = LotOnlineClient()._build_query_params(LotOnlineSearchFilters(region_feature=value))
        assert params["features_hash"] == "171-24392"


def test_parses_listing_card_into_normalized_lot() -> None:
    filters = LotOnlineSearchFilters(region_feature="24392", archive_mode="false")

    lots, meta = LotOnlineClient()._parse_listing_html(LISTING_HTML, filters=filters)

    assert len(lots) == 1
    lot = lots[0]
    assert lot.external_id == "lot-online:1759164"
    assert lot.source_system == "lot-online.ru"
    assert lot.region_slug == "76"
    assert lot.region_name == "Ярославская область"
    assert lot.start_price is None and lot.current_price is None
    assert lot.raw_data["listing_display_price"] == 7_090_000
    assert lot.auction_status == "active"
    assert lot.procedure_number == "РАД-453717"
    assert lot.cadastral_number == "76:23:010101:42"
    assert lot.raw_data["image_url"] == "https://catalog.lot-online.ru/cdn/bkr/353x254/lot-1759164.jpg"
    assert lot.raw_data["image_urls"] == ["https://catalog.lot-online.ru/cdn/bkr/353x254/lot-1759164.jpg"]
    assert lot.platform_name == "РАД / ЛОТ-ОНЛАЙН"
    assert meta == {"has_more": True, "total_pages": 2, "catalogue_pagination": "more"}


def test_search_retries_transient_dns_connection_failure() -> None:
    class Response:
        content = LISTING_HTML.encode("utf-8")
        url = "https://catalog.lot-online.ru/index.php?page=1"
        status_code = 200

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        headers: dict = {}

        def __init__(self) -> None:
            self.calls = 0

        def get(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                raise requests.ConnectionError("temporary DNS failure")
            return Response()

    session = Session()
    with patch("bankrotai.scrapers.time.sleep") as sleep:
        lots, _ = LotOnlineClient(session=session).search_lots(LotOnlineSearchFilters())

    assert len(lots) == 1
    assert session.calls == 2
    assert [call.args[0] for call in sleep.call_args_list] == [1]


def test_archive_mode_is_validated() -> None:
    client = LotOnlineClient()

    try:
        client._build_query_params(LotOnlineSearchFilters(archive_mode="invalid"))
    except ValueError as exc:
        assert "archive_mode" in str(exc)
    else:
        raise AssertionError("invalid archive mode must be rejected")


def test_sale_filter_rejects_shares_and_cultural_heritage() -> None:
    def lot(title: str) -> NormalizedLot:
        return NormalizedLot(
            external_id=title,
            source="test",
            source_system="test",
            title=title,
            description=title,
            category="real_estate",
            region_slug=None,
            region_name=None,
            address=None,
            cadastral_number=None,
            vin=None,
            area=None,
            start_price=None,
            current_price=None,
            auction_status="active",
            lot_url=None,
            source_url=None,
            detail_level="search",
            raw_data={},
        )

    assert not is_sale_real_estate_lot(lot("16/131 доля в праве на нежилое помещение"))
    assert not is_sale_real_estate_lot(lot("Объект культурного наследия — ансамбль усадьбы"))
    assert is_sale_real_estate_lot(lot("Нежилое помещение, г. Сасово, ул. Ленина, д. 7"))


def test_fetch_detail_fields_reads_structured_address_and_cadastre() -> None:
    class Response:
        content = """
        <html><head><title>Нежилое помещение</title></head><body>
          <dl>
            <div><dt>Адрес</dt><dd>Рязанская область, г. Сасово, ул. Ленина, д. 7</dd></div>
            <div><dt>Начало подачи заявок</dt><dd>20.08.2026 09:00</dd></div>
            <div><dt>Окончание подачи заявок</dt><dd>25.08.2026 в 18:00 (МСК)</dd></div>
            <div><dt>Дата проведения торгов</dt><dd>27.08.2026 10:30</dd></div>
          </dl>
          <div class="ty-product__full-description">
            Нежилое помещение, кадастровый номер 62:27:0010101:15
          </div>
        </body></html>
        """.encode("utf-8")
        url = "https://catalog.lot-online.ru/lot/1"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        headers: dict = {}

        @staticmethod
        def get(*_args, **_kwargs):
            return Response()

    identified_detail_fixture(Response)
    fields = LotOnlineClient(session=Session()).fetch_detail_fields(Response.url)

    assert fields["address"] == "Рязанская область, г. Сасово, ул. Ленина, д. 7"
    assert fields["cadastral_numbers"] == ["62:27:0010101:15"]
    assert fields["application_start_at"] == datetime(2026, 8, 20, 9, 0)
    assert fields["application_deadline"] == datetime(2026, 8, 25, 18, 0)
    assert fields["auction_at"] == datetime(2026, 8, 27, 10, 30)


def test_fetch_detail_fields_reads_current_listing_date_rows() -> None:
    class Response:
        content = """
        <dl>
          <div class="subsection row-request-date"><dt>Период приема заявок</dt><dd>
            <span>20.08.2026 17:00</span> - <span>03.09.2026 17:00</span>
          </dd></div>
          <div class="subsection row-auction-date"><dt>Дата и время аукциона</dt><dd>
            <span>20.08.2026 14:00</span> - <span>03.09.2026 14:00</span>
          </dd></div>
        </dl>
        """.encode("utf-8")
        url = "https://catalog.lot-online.ru/lot/2"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        headers: dict = {}

        @staticmethod
        def get(*_args, **_kwargs):
            return Response()

    identified_detail_fixture(Response)
    fields = LotOnlineClient(session=Session()).fetch_detail_fields(Response.url)

    assert fields["application_start_at"] == datetime(2026, 8, 20, 17, 0)
    assert fields["application_deadline"] == datetime(2026, 9, 3, 17, 0)
    assert fields["auction_at"] == datetime(2026, 8, 20, 14, 0)


def test_property_description_address_wins_over_unrelated_labelled_address() -> None:
    class Response:
        content = """
        <html><body>
          <dl><div><dt>Адрес</dt><dd>г Ярославль, ул 2-я Тверицкая, д 13</dd></div></dl>
          <div class="ty-product__full-description">
            Земельный участок, расположенный по адресу: Московская область,
            г. Ногинск, д. Боково, кадастровый номер 50:16:0102015:1318
          </div>
        </body></html>
        """.encode("utf-8")
        url = "https://catalog.lot-online.ru/lot/1161450"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        headers: dict = {}

        @staticmethod
        def get(*_args, **_kwargs):
            return Response()

    identified_detail_fixture(Response)
    fields = LotOnlineClient(session=Session()).fetch_detail_fields(Response.url)

    assert "Ногинск" in fields["address"]
    assert "Ярославль" not in fields["address"]
    assert fields["cadastral_numbers"] == ["50:16:0102015:1318"]


def test_lot_online_detail_trims_asset_composition_after_building_address() -> None:
    class Response:
        content = """
        <html><body>
          <div class="ty-product__full-description">
            Объект расположен по адресу: город Переславль-Залесский,
            улица Урицкого, дом 2в, с земельным участком, в составе:
            Нежилое здание, 1-этажное. Кадастровый номер 76:18:010101:12
          </div>
        </body></html>
        """.encode("utf-8")
        url = "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=1779676"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        headers: dict = {}

        @staticmethod
        def get(*_args, **_kwargs):
            return Response()

    identified_detail_fixture(Response)
    fields = LotOnlineClient(session=Session()).fetch_detail_fields(Response.url)

    assert fields["address"] == (
        "город Переславль-Залесский, улица Урицкого, дом 2в"
    )

def test_lot_online_real_property_title_overrides_unrelated_seller_address() -> None:
    # Reduced real product HTML: the generic "Адрес" field belongs to a
    # different party and must not displace the asset location in the title.
    class Response:
        content = """
        <html><head><title>Квартира пл.97,8 кв.м. по адресу: г. Москва,
        пр-кт Ленинградский, д. 52, кв. 108,
        к/н: 77:09:0004009:5974</title></head><body>
          <div class="ty-control-group product-list-field title">
            <label class="ty-control-group__label">Адрес</label>
            <span class="ty-control-group__item">
              115035, Г.МОСКВА, УЛ САДОВНИЧЕСКАЯ, Д. 72, СТР. 1
            </span>
          </div>
        </body></html>
        """.encode("utf-8")
        url = "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=1757493"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        headers: dict = {}

        @staticmethod
        def get(*_args, **_kwargs):
            return Response()

    identified_detail_fixture(Response)
    fields = LotOnlineClient(session=Session()).fetch_detail_fields(Response.url)

    assert "Ленинградский" in fields["address"]
    assert "52" in fields["address"]
    assert "САДОВНИЧЕСКАЯ" not in fields["address"].upper()
    assert fields["cadastral_numbers"] == ["77:09:0004009:5974"]


@pytest.mark.parametrize("own_dates", [True, False])
def test_detail_never_copies_recommendation_dates_or_assets(own_dates):
    own_timeline = """<dl><div class="row-request-date"><dt>Период приема заявок</dt>
      <dd>20.08.2026 09:00 - 25.08.2026 18:00</dd></div></dl>""" if own_dates else ""
    html = f"""<html><body>
      <form name="product_form_111">
        <h1 class="ty-product-block-title">Земельный участок</h1>
        <input name="product_data[111][product_id]" value="111">
        <div class="ty-product__full-description">Участок 76:23:010101:42</div>
        {own_timeline}
      </form>
      <form name="product_form_222">
        <input name="product_data[222][product_id]" value="222">
        <div class="ty-product__full-description">Чужой объект 77:01:0000001:999</div>
        <dl><div class="row-request-date"><dt>Период приема заявок</dt>
          <dd>01.12.2026 18:00 - 31.12.2026 18:00</dd></div></dl>
      </form></body></html>""".encode()
    fields = LotOnlineClient().parse_detail_fields(html, "https://catalog.lot-online.ru/lot/111")
    assert fields["detail_external_id"] == "lot-online:111"
    assert fields["detail_identity_verified"]
    assert fields["cadastral_numbers"] == ["76:23:010101:42"]
    assert fields["application_start_at"] == (datetime(2026, 8, 20, 9) if own_dates else None)
    assert fields["application_deadline"] == (datetime(2026, 8, 25, 18) if own_dates else None)


@pytest.mark.parametrize("mode", ["wrong_main", "missing_main", "redirect"])
def test_detail_rejects_other_main_product_even_if_requested_id_is_recommended(mode):
    native = "222" if mode == "wrong_main" else "111"
    heading = '<h1 class="ty-product-block-title">Участок</h1>' if mode != "missing_main" else ""
    html = f"""<form name="product_form_{native}">{heading}
        <input name="product_data[{native}][product_id]" value="{native}"></form>
        <form name="product_form_111"><input name="product_data[111][product_id]" value="111"></form>
        <p>Описание публикации объекта недвижимости и условий проведения торгов.</p>""".encode()
    final = "https://catalog.lot-online.ru/lot/222" if mode == "redirect" else "https://catalog.lot-online.ru/lot/111"
    from bankrotai.connectors.lot_online import LotOnlineClientError
    with pytest.raises(LotOnlineClientError, match="identity mismatch|main product form"):
        LotOnlineClient().parse_detail_fields(html, final, expected_external_id="lot-online:111",
                                              requested_url="https://catalog.lot-online.ru/lot/111")



@pytest.mark.parametrize(("rows", "start", "end"), [
    ("<dt>Срок приема заявок</dt><dd>25.12.2026 18:00</dd>",
     None, None),
    ("<dt>Окончание подачи заявок</dt><dd>25.12.2026 18:00</dd>",
     None, datetime(2026, 12, 25, 18)),
    ("<dt>Период приема заявок</dt><dd>01.12.2026 09:00 - 25.12.2026 18:00</dd>",
     datetime(2026, 12, 1, 9), datetime(2026, 12, 25, 18)),
    ("<dt>Окончание подачи заявок</dt><dd>25.12.2026</dd>",
     None, None),
])
def test_date_period_does_not_fabricate_a_missing_bound(rows, start, end):
    html = f'''<form name="product_form_111">
      <h1 class="ty-product-block-title">Земельный участок</h1>
      <input name="product_data[111][product_id]" value="111">
      <dl><div>{rows}</div>
      <div><dt>Дата проведения осмотра</dt><dd>21.12.2026 10:00</dd></div></dl>
      </form>'''.encode()
    fields = LotOnlineClient().parse_detail_fields(html, "https://catalog.lot-online.ru/lot/111")
    assert fields["application_start_at"] == start
    assert fields["application_deadline"] == end
    assert fields["auction_at"] is None


def test_lot_online_empty_detail_is_not_misreported_as_schema_mismatch():
    from bankrotai.connectors.lot_online import LotOnlineClientError

    with pytest.raises(LotOnlineClientError, match="detail page is empty or script-only"):
        LotOnlineClient().parse_detail_fields(
            b"<html><body><script>window.__NEXT_DATA__ = {}</script></body></html>",
            "https://catalog.lot-online.ru/lot/111",
            expected_external_id="lot-online:111",
        )


def test_lot_online_detail_schema_fingerprint_is_structural_not_value_based():
    url = "https://catalog.lot-online.ru/lot/111"
    html = """<form name="product_form_111">
      <h1 class="ty-product-block-title">Квартира</h1>
      <input name="product_data[111][product_id]" value="111">
      <dl><div class="row-auction-date"><dt>Дата торгов</dt><dd>20.12.2026 10:00</dd></div></dl>
    </form>""".encode("utf-8")
    changed_value = html.replace(b"20.12.2026", b"21.12.2026")
    changed_schema = html.replace(
        b"</dl>",
        "<div><dt>Адрес</dt><dd>г. Ярославль</dd></div></dl>".encode("utf-8"),
    )

    client = LotOnlineClient()
    first = client.parse_detail_fields(html, url, expected_external_id="lot-online:111")
    second = client.parse_detail_fields(changed_value, url, expected_external_id="lot-online:111")
    third = client.parse_detail_fields(changed_schema, url, expected_external_id="lot-online:111")
    other_lot = client.parse_detail_fields(
        html.replace(b"111", b"222"),
        "https://catalog.lot-online.ru/lot/222",
        expected_external_id="lot-online:222",
    )

    fingerprint = first["detail_schema_fingerprint"]
    assert re.fullmatch(r"[0-9a-f]{64}", fingerprint)
    assert second["detail_schema_fingerprint"] == fingerprint
    assert other_lot["detail_schema_fingerprint"] == fingerprint
    assert third["detail_schema_fingerprint"] != fingerprint
    assert first["requested_url"] == url
