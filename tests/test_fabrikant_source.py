from __future__ import annotations

from datetime import datetime
import asyncio
from pathlib import Path

import pytest
import requests

from bankrotai.connectors.etp_sources.common import EtpSourceProfile, SourceSchemaError
from bankrotai.connectors.etp_sources.fabrikant import (
    FabrikantConnector,
    external_id_from_lot_url,
    parse_catalogue_page,
    parse_detail_lot,
    procedure_urls,
    resolve_catalogue_page_lots,
)


FIXTURES = Path(__file__).parent / "fixtures" / "fabrikant"

FABRIKANT_PROFILE = EtpSourceProfile(
    source_id="fabrikant.ru",
    platform_name="Фабрикант",
    platform_code="fabrikant",
    listing_url=(
        "https://www.fabrikant.ru/procedure/search/sales"
        "?section_ids%5B%5D=6&page_limit=10"
    ),
    lot_url_pattern=(
        r"fabrikant\.ru/v2/trades/procedure/lot/view/"
        r"([^/?#]+)/([^/?#]+)/?"
    ),
    page_parameter="page_number",
    supports_get_pagination=True,
    allowed_hosts=("fabrikant.ru", "www.fabrikant.ru"),
)


class IsolatedFabrikantConnector(FabrikantConnector):
    profile = FABRIKANT_PROFILE


class FakeResponse:
    def __init__(self, content: bytes, url: str, status_code: int = 200) -> None:
        self.content = content
        self.url = url
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class RouteSession:
    def __init__(self, responses: dict[str, FakeResponse]) -> None:
        self.responses = responses
        self.headers: dict[str, str] = {}
        self.requested_urls: list[str] = []

    def get(self, url: str, *_args, **_kwargs) -> FakeResponse:
        self.requested_urls.append(url)
        try:
            return self.responses[url]
        except KeyError as exc:
            raise AssertionError(f"unexpected GET {url}") from exc


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_direct_lot_catalogue_with_stage_dates_and_duplicate_links():
    url = "https://www.fabrikant.ru/v2/trades/procedure/lot/view/PROC/LOT"
    links = f'<a href="{url}#first">1</a><a href="{url}?other">2</a>'
    catalogue = FakeResponse(links.encode(), FABRIKANT_PROFILE.listing_url)
    html = """Лот №1. Земельный участок - Ожидается начало нового этапа
    Дата начала этапа приема заявок 14.12.2026 10:00
    Дата завершения этапа приема заявок 19.12.2026 10:00
    Дата начала этапа приема заявок 19.12.2026 10:00
    Дата завершения этапа приема заявок 24.12.2026 10:00"""
    session = RouteSession({url: FakeResponse(html.encode(), url)})
    seen = set()
    lot, = resolve_catalogue_page_lots(
        FABRIKANT_PROFILE, catalogue, page=1, read_get=session.get, seen_procedures=seen
    )
    assert lot.external_id == "fabrikant.ru:PROC:LOT"
    assert lot.application_start_at.isoformat() == "2026-12-14T10:00:00"
    assert lot.application_deadline.isoformat() == "2026-12-24T10:00:00"
    assert lot.auction_at is None
    assert not resolve_catalogue_page_lots(
        FABRIKANT_PROFILE, catalogue, page=2, read_get=session.get, seen_procedures=seen
    )
    assert session.requested_urls == [url]
    broken = parse_detail_lot(FABRIKANT_PROFILE, html.split("24.12")[0], detail_url=url)
    assert broken.application_deadline is None and broken.application_start_at is None


def test_procedure_route_is_not_an_individual_fabrikant_lot() -> None:
    procedure = "https://www.fabrikant.ru/v2/trades/procedure/view/PROC_token-1"
    html = f'<a href="{procedure}">Земельный участок</a>'

    assert external_id_from_lot_url(procedure) is None
    assert procedure_urls(html, base_url=FABRIKANT_PROFILE.listing_url) == [procedure]


def test_catalogue_apex_link_uses_the_same_canonical_procedure_without_a_redirect():
    html = '<a href="https://fabrikant.ru/v2/trades/procedure/view/PROC_token-1">Lot</a>'
    assert procedure_urls(html, base_url=FABRIKANT_PROFILE.listing_url) == [
        'https://www.fabrikant.ru/v2/trades/procedure/view/PROC_token-1']
    assert procedure_urls('<a href="https://fabrikant.ru.evil.test/v2/trades/procedure/view/foreign">X</a>',
                          base_url=FABRIKANT_PROFILE.listing_url) == []


def test_fabrikant_catalogue_census_preserves_filter_and_form_contract() -> None:
    page = parse_catalogue_page(
        fixture("catalogue_page.html"),
        base_url=FABRIKANT_PROFILE.listing_url,
        page=1,
    )

    assert page.has_next_page is True
    assert page.visible_page_numbers == (2,)
    assert ("status", "active", "select") in page.selected_controls
    assert ("status", "", "Все состояния", "select_option") in page.available_filter_options
    assert ("status", "active", "Активные", "select_option") in page.available_filter_options
    assert ("status", "closed", "Завершенные", "select_option") in page.available_filter_options
    assert page.form_contracts == (("get", "/procedure/search/sales"),)


def test_fabrikant_lot_route_has_unambiguous_two_token_identity() -> None:
    href = (
        "https://www.fabrikant.ru/v2/trades/procedure/lot/view/"
        "PROC-token_1/LOT-token_2"
    )
    assert external_id_from_lot_url(href) == (
        "fabrikant.ru:PROC-token_1:LOT-token_2"
    )


def test_fabrikant_detail_reads_lot_price_status_and_property_fields() -> None:
    url = (
        "https://www.fabrikant.ru/v2/trades/procedure/lot/view/"
        "PROC-token_1/LOT-token_2"
    )
    lot = parse_detail_lot(
        FABRIKANT_PROFILE,
        fixture("detail_active.html"),
        detail_url=url,
    )

    assert lot.external_id == "fabrikant.ru:PROC-token_1:LOT-token_2"
    assert lot.start_price == 555_345
    assert lot.current_price is None
    assert lot.auction_status == "active"
    assert lot.category == "real_estate"
    assert lot.cadastral_number == "62:24:0010110:419"
    assert lot.area == 57.9
    assert lot.address == "Тестовая область, г. Тест, ул. Проверочная, д. 1"
    assert lot.application_deadline.isoformat() == "2026-08-12T10:00:00"
    assert lot.auction_at.isoformat() == "2026-08-13T11:00:00"
    assert lot.auction_type is None
    assert lot.raw_data["detail_start_price_verified"] is True
    assert lot.raw_data["detail_status_verified"] is True


def test_fabrikant_public_offer_schedule_does_not_replace_lot_initial_price() -> None:
    lot = parse_detail_lot(
        FABRIKANT_PROFILE,
        fixture("detail_public_offer.html"),
        detail_url=(
            "https://www.fabrikant.ru/v2/trades/procedure/lot/view/"
            "PUBLIC-OFFER/LOT-1"
        ),
    )
    assert lot.start_price == 45_000
    assert lot.current_price is None
    assert lot.auction_type == "Публичное предложение"
    assert lot.auction_at is None


def test_exact_public_offer_fetch_proves_no_separate_auction():
    from bankrotai.services.source_auction_facts import (
        auction_timing_kind, has_public_offer_period, needs_date_refresh,
    )

    external_id = "fabrikant.ru:PUBLIC-OFFER:LOT-1"
    detail_url = "https://www.fabrikant.ru/v2/trades/procedure/lot/view/PUBLIC-OFFER/LOT-1"
    # Exact template shape observed on a native lot 2026-12-24: the
    # reduction schedule continues across several consecutive periods.
    html = """<h2>Публичное предложение продавца №5598679-1</h2>
      <div>Публичное предложение продавца</div>
      <div>Название процедуры на ЭТП</div>
      <h2>Лот №1. Земельный участок - Прием заявок</h2>
      <div>Этап понижения</div><div>Номер этапа</div>"""
    boundaries = ("19.11.2026", "26.11.2026", "03.12.2026", "10.12.2026",
                  "17.12.2026", "24.12.2026", "11.01.2027", "18.01.2027")
    for start, end in zip(boundaries, boundaries[1:]):
        html += (f"<div>Дата начала этапа приема заявок {start} 12:00</div>"
                 f"<div>Дата завершения этапа приема заявок {end} 12:00</div>")
    session = RouteSession({detail_url: FakeResponse(html.encode(), detail_url)})
    lot = asyncio.run(IsolatedFabrikantConnector(session=session).fetch_lot(external_id))
    assert session.requested_urls == [detail_url]
    assert lot.external_id == external_id
    assert lot.auction_type == "Публичное предложение"
    assert lot.application_start_at == datetime(2026, 11, 19, 12)
    assert lot.application_deadline == datetime(2027, 1, 18, 12)
    assert lot.auction_at is None
    assert auction_timing_kind(lot) == "public_offer"
    assert has_public_offer_period(lot)
    assert not needs_date_refresh(lot)


@pytest.mark.parametrize("html", [
    "<div>Дата начала этапа приема заявок 03.11.2026 09:00</div>"
    "<div>Дата завершения этапа приема заявок 10.11.2026 09:00</div>",
    "<h3>Этап понижения</h3><div>Дата начала этапа приема заявок 03.11.2026 09:00</div>",
    "<h3>Этап понижения</h3><div>Дата начала этапа приема заявок 03.11.2026 09:00</div>"
    "<div>Дата завершения этапа приема заявок 10.11.2026 09:00</div>"
    "<div>Дата и время начала аукциона не указана</div>",
    "<div>Описание: этап понижения согласно документам</div>"
    "<div>Дата начала этапа приема заявок 03.11.2026 09:00</div>"
    "<div>Дата завершения этапа приема заявок 10.11.2026 09:00</div>",
])
def test_unproven_or_conflicting_offer_stage_remains_unknown(html):
    from bankrotai.services.source_auction_facts import needs_date_refresh

    lot = parse_detail_lot(
        FABRIKANT_PROFILE, "<h2>Лот №1. Земельный участок - Прием заявок</h2>" + html,
        detail_url="https://www.fabrikant.ru/v2/trades/procedure/lot/view/PUBLIC-OFFER/LOT-1",
    )
    assert lot.auction_type is None
    assert lot.auction_at is None
    assert needs_date_refresh(lot)


def test_fabrikant_ended_status_is_explicit_not_application_date_inference() -> None:
    html = """
    <html><body>
      <h2>Лот №1. Нежилое помещение - Закончено (несостоявшаяся процедура)</h2>
      <div>Предмет договора Нежилое помещение площадью 19,2 м²</div>
      <div>Категория объекта Нежилые помещения</div>
      <div>Начальная цена предмета договора Цена без НДС:
      800 000,00 Рубль (RUB)</div>
      <div>Дата и время окончания приема заявок 01.07.2026 10:00</div>
    </body></html>
    """
    lot = parse_detail_lot(
        FABRIKANT_PROFILE,
        html,
        detail_url=(
            "https://www.fabrikant.ru/v2/trades/procedure/lot/view/"
            "ENDED-PROC/ENDED-LOT"
        ),
    )
    assert lot.auction_status == "closed"
    assert lot.application_deadline.isoformat() == "2026-07-01T10:00:00"


def test_fabrikant_review_stage_remains_unknown_without_terminal_marker() -> None:
    html = """
    <html><body>
      <h2>Лот №2. Оборудование - Рассмотрение заявок и подведение итогов</h2>
      <div>Предмет договора Производственное оборудование</div>
      <div>Категория объекта Оборудование</div>
      <div>Начальная цена договора 100 000,00 Рубль (RUB)</div>
    </body></html>
    """
    lot = parse_detail_lot(
        FABRIKANT_PROFILE,
        html,
        detail_url=(
            "https://www.fabrikant.ru/v2/trades/procedure/lot/view/"
            "REVIEW-PROC/REVIEW-LOT"
        ),
    )
    assert lot.auction_status == "unknown"


def test_fabrikant_catalogue_expands_procedure_to_individual_lot_detail() -> None:
    listing = FABRIKANT_PROFILE.listing_url
    procedure = "https://www.fabrikant.ru/v2/trades/procedure/view/PROC-A"
    detail = "https://www.fabrikant.ru/v2/trades/procedure/lot/view/PROC-A/LOT-A"

    session = RouteSession({
        listing: FakeResponse(
            fixture("catalogue_page.html").encode("utf-8"),
            listing,
        ),
        procedure: FakeResponse(
            fixture("procedure_page.html").encode("utf-8"),
            procedure,
        ),
        detail: FakeResponse(
            fixture("detail_active.html").encode("utf-8"),
            detail,
        ),
    })
    connector = IsolatedFabrikantConnector(session=session)

    result = asyncio.run(connector.search({}))

    assert result.next_cursor == "2"
    assert [lot.external_id for lot in result.items] == [
        "fabrikant.ru:PROC-A:LOT-A"
    ]
    assert result.items[0].start_price == 555_345
    assert result.items[0].auction_status == "active"
    assert result.items[0].raw_data["trade_id"] == "PROC-A"
    assert result.items[0].raw_data["lot_id"] == "LOT-A"
    assert session.requested_urls == [listing, procedure, detail]


def test_fabrikant_catalogue_fails_closed_when_procedure_has_no_lot_route() -> None:
    listing = FABRIKANT_PROFILE.listing_url
    procedure = "https://www.fabrikant.ru/v2/trades/procedure/view/PROC-ONLY"
    catalogue = f'<a href="{procedure}">Процедура</a>'.encode()
    procedure_html = (
        b"<html><body><h2>Lot data but no canonical lot link</h2></body></html>"
    )
    session = RouteSession({
        listing: FakeResponse(catalogue, listing),
        procedure: FakeResponse(procedure_html, procedure),
    })
    connector = IsolatedFabrikantConnector(session=session)

    with pytest.raises(SourceSchemaError, match="individual lot route"):
        asyncio.run(connector.search({}))


def test_modern_search_buttons_prove_next_and_terminal_and_echo_requested_page():
    def html(page, disabled=''):
        return f'''<ul class="rc-pagination" data-slot="pagination">
        <li class="rc-pagination-item rc-pagination-item-active" title="{page}">{page}</li>
        <li class="rc-pagination-next" aria-disabled="{str(bool(disabled)).lower()}">
        <button aria-label="next page" {disabled}></button></li></ul>'''
    first=parse_catalogue_page(html(1),base_url=FABRIKANT_PROFILE.listing_url,page=1)
    assert first.has_next_page and 'page_number=2' in first.next_url
    last=parse_catalogue_page(html(100,'disabled'),base_url=FABRIKANT_PROFILE.listing_url,page=100)
    assert not last.has_next_page and last.next_url is None
    with pytest.raises(ValueError,match='different selected page'):
        parse_catalogue_page(html(1),base_url=FABRIKANT_PROFILE.listing_url,page=2)


def test_procedure_lot_pagination_expands_only_the_same_procedure():
    from bankrotai.connectors.etp_sources.fabrikant import lot_urls
    from bankrotai.connectors.etp_sources.fabrikant_pagination import read_procedure_lot_urls
    procedure='https://www.fabrikant.ru/v2/trades/procedure/view/PROC-A'
    first=f'<a href="{procedure.replace("/view/", "/lot/view/")}/LOT-A">A</a><ul class="pagination"><li><a href="?page=2">2</a></li></ul>'
    second=f'<a href="{procedure.replace("/view/", "/lot/view/")}/LOT-B">B</a><ul class="pagination"><li><a href="?page=1">1</a></li></ul>'
    session=RouteSession({procedure:FakeResponse(first.encode(),procedure),
                         procedure+'?page=2':FakeResponse(second.encode(),procedure+'?page=2')})
    urls=read_procedure_lot_urls(procedure,read_get=session.get,extract_lot_urls=lot_urls)
    assert len(urls)==2 and urls[0].endswith('/LOT-A') and urls[1].endswith('/LOT-B')
    assert session.requested_urls==[procedure,procedure+'?page=2']
    foreign=first.replace('?page=2','https://evil.test/v2/trades/procedure/view/PROC-A?page=2')
    session.responses[procedure]=FakeResponse(foreign.encode(),procedure)
    with pytest.raises(ValueError,match='identity or origin'):
        read_procedure_lot_urls(procedure,read_get=session.get,extract_lot_urls=lot_urls)


def test_modern_own_lot_subject_and_future_intake_are_read_without_navigation_category():
    page='''<nav>Каталог торгов Закупки</nav><div>Лот №1. Земельный участок - Ожидается начало приема заявок</div>
    <div>Предмет торгов Земельный участок 76:23:010101:1 Описание предмета торгов Проверенный участок</div>
    <div>Начальная цена предмета договора 100 000,00 Рубль (RUB)</div>
    <div>Дата и время начала приема заявок 25.11.2026 10:00</div>'''
    lot=parse_detail_lot(FABRIKANT_PROFILE,page,detail_url='https://www.fabrikant.ru/v2/trades/procedure/lot/view/PROC-A/LOT-A')
    assert lot.category=='land' and lot.auction_status=='scheduled' and lot.start_price==100000
    assert lot.application_start_at.isoformat()=='2026-11-25T10:00:00'


def test_audit_reads_first_procedure_one_exact_detail_and_never_follows_paginator():
    listing = FABRIKANT_PROFILE.listing_url
    proc_root = "https://www.fabrikant.ru/v2/trades/procedure/view/"
    lot_root = "https://www.fabrikant.ru/v2/trades/procedure/lot/view/"
    proc = proc_root + "chosen"
    detail = lot_root + "chosen/selected"
    responses = {
        listing: FakeResponse(f'<a href="{proc}">procedure</a><a href="{proc_root}ignore">ignore</a>'.encode(), listing),
        proc: FakeResponse((
            f'<a href="{lot_root}foreign/earlier">foreign</a>'
            f'<a href="{detail}">selected</a><a href="{lot_root}chosen/ignore">second</a>'
            f'<div class="pagination"><a href="{proc}?page=2">next</a></div>'
        ).encode(), proc),
        detail: FakeResponse("Лот №1. Земельный участок - Приём заявок".encode(), detail),
    }
    session = RouteSession(responses)
    connector = IsolatedFabrikantConnector(session=session)
    guard = []
    page = asyncio.run(connector.audit_sample(before_request=lambda: guard.append(len(session.requested_urls))))
    assert session.requested_urls == [listing, proc, detail]
    assert guard == [0, 1, 2]
    assert page.metadata["audit_request_count"] == 3
    assert page.metadata["audit_catalogue_rows"] == page.metadata["audit_candidate_count"] == 2
    assert page.metadata["audit_detail_observed"]
    assert page.items[0].external_id == "fabrikant.ru:chosen:selected"
    assert not page.metadata.get("source_end_verified")

    session.requested_urls.clear()
    page = asyncio.run(connector.audit_sample(detail=False))
    assert not page.items and session.requested_urls == [listing]
    assert page.metadata["audit_candidate_count"] == 0
    assert not page.metadata["audit_detail_observed"]


def test_audit_source_refusal_never_retries():
    from bankrotai.connectors.etp_sources.common import SourceAccessError

    listing = FABRIKANT_PROFILE.listing_url
    refused = RouteSession({listing: FakeResponse(b"", listing, status_code=403)})
    with pytest.raises(SourceAccessError, match="403"):
        asyncio.run(IsolatedFabrikantConnector(session=refused).audit_sample())
    assert refused.requested_urls == [listing]


def test_exact_date_label_requires_clock_and_does_not_borrow_next_label():
    from bankrotai.connectors.etp_sources.fabrikant import parse_detail_fields

    item = parse_detail_fields("""
        <h2>Лот №1. Земельный участок - Прием заявок</h2>
        <div>Дата и время начала приема заявок 01.07.2026</div>
        <div>Дата и время окончания приема заявок 02.07.2026 14:00:30</div>
        <div>Дата и время начала аукциона не указана</div>
        <div>Дата и время подведения итогов 03.07.2026 11:00</div>
    """)
    assert item.application_start_at is None
    assert item.application_deadline == datetime(2026, 7, 2, 14, 0, 30)
    assert item.auction_at is None


@pytest.mark.parametrize(("label", "expected"), [
    ("Прием заявок (приостановлен)", "paused"),
    ("Прием заявок закрыт", "unknown"),
    ("Прием заявок завершен", "unknown"),
])
def test_fabrikant_explicit_intake_modifiers_take_precedence(label, expected):
    from bankrotai.connectors.etp_sources.fabrikant import parse_detail_fields

    item = parse_detail_fields(f"<h2>Лот №1. Земельный участок - {label}</h2>")
    assert item.auction_status == expected


def test_waiting_for_next_offer_stage_does_not_publish_period_price_as_lot_price():
    from bankrotai.connectors.etp_sources.fabrikant import parse_detail_fields

    item = parse_detail_fields("""
        <h2>Лот №1. Земельный участок - Ожидается начало нового этапа</h2>
        <div>Дата начала этапа приема заявок 21.12.2026 15:00</div>
        <div>Начальная цена 100 000,00 Рубль (RUB)</div>
        <div>Текущая цена 90 000,00 Рубль (RUB)</div>
        <div>Дата завершения этапа приема заявок 25.01.2027 15:00</div>
        <div>Дата и время подведения итогов 26.01.2027 15:00</div>
    """)
    assert item.auction_status == "scheduled"
    assert item.application_start_at == datetime(2026, 12, 21, 15)
    assert item.application_deadline == datetime(2027, 1, 25, 15)
    assert item.start_price is item.current_price is item.auction_at is None


_NATIVE_STAGE_URL = ("https://www.fabrikant.ru/v2/trades/procedure/lot/view/"
                     "WaTr0FXoYj6NAbPnaafm3w/AM5H4FEXPXlG2c8aVyR7zg")

def test_native_fabrikant_offer_stage_prices_are_separate_and_pause_preserved():
    from bankrotai.services.price_schedule import active_schedule_period
    lot = parse_detail_lot(FABRIKANT_PROFILE, fixture("native_paused_offer_stages.html"), detail_url=_NATIVE_STAGE_URL)
    assert lot.external_id == "fabrikant.ru:WaTr0FXoYj6NAbPnaafm3w:AM5H4FEXPXlG2c8aVyR7zg"
    assert lot.auction_status == "paused"
    assert lot.start_price is lot.current_price is lot.next_interval_price is lot.next_price_reduction_at is None
    assert lot.auction_at is None
    assert not lot.raw_data["detail_start_price_verified"]
    assert lot.raw_data["fabrikant_native_stage_schedule_verified"] is True
    assert lot.public_offer_schedule is not None and len(lot.public_offer_schedule) == 7
    assert lot.public_offer_schedule[0] == {"stage_number": "1", "application_start_at": "2026-12-04T12:00:00",
        "application_deadline": "2026-12-09T12:00:00", "price": "1899000.00", "deposit": "189900.00"}
    assert lot.public_offer_schedule[-1]["price"] == "759600.00"
    assert active_schedule_period(lot.public_offer_schedule, now=datetime(2026, 12, 31, 12)) is None


@pytest.mark.parametrize("old,new", [
    ('proposal_stages[0][proposal_date_start]', 'proposal_stages[1][proposal_date_start]'),
    ('1796374800', '1796378400'),
    ('(RUB)', '(USD)'),
    ('class="stage-2"', 'class="stage-1"'),
    ('data-lot-idc="AM5H4FEXPXlG2c8aVyR7zg"', 'data-lot-idc="foreign-lot"'),
    ('WaTr0FXoYj6NAbPnaafm3w', 'WaTr0FXoYj6NabPnaafm3w'),
    ('1 709 100,00', '2 709 100,00'),
])
def test_native_fabrikant_offer_invalid_stage_sequence_is_not_published(old, new):
    html = fixture("native_paused_offer_stages.html").replace(old, new, 1)
    lot = parse_detail_lot(FABRIKANT_PROFILE, html, detail_url=_NATIVE_STAGE_URL)
    assert lot.public_offer_schedule is None
    assert lot.auction_status == "paused"
    assert lot.start_price is lot.current_price is None
    assert lot.raw_data["fabrikant_native_stage_schedule_verified"] is False
