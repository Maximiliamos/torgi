"""Regression: M-ETS machine-readable SKU is valid identity evidence within its lot panel.

Pure offline fixtures. No requests, DB access or source reconciliation.
"""
from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from bankrotai.connectors.registry.mets_public import MetsEvidenceError, parse_mets_lot


URL = "https://m-ets.ru/244025-5"
SKU = "244025-МЭТС-5"
META = f'<meta itemprop="sku" content="{SKU}">'
VISIBLE = f'<div class="lot-regnumber">Идентификационный номер: {SKU}</div>'


def _page(*, visible_identity: bool = True) -> str:
    # In the observed live layout, the verified SKU belongs to the primary
    # .lot-container, but the readable identifier lives outside that container.
    # Other .lot-container elements are unrelated recommendations.
    recommendations = "".join(
        '<div class="lot-container">'
        f'<h2 class="lot-title">Рекомендация {index}</h2>'
        '<div class="lot-cost-item"><div class="value">9 999 999 ₽</div>'
        '<div class="title">Начальная цена</div></div>'
        '</div>'
        for index in range(14)
    )
    return (
        '<html><body>'
        + (VISIBLE if visible_identity else '')
        + '<div class="lot-container">'
        + META
        + '<h2 class="lot-title">Земельный участок, г. Ярославль</h2>'
        + '<div class="lot-cost-item price">'
        + '<div class="value">6 220 123 ₽</div>'
        + '<div class="title">Начальная цена</div></div>'
        + '<div class="lot-cost-item status">'
        + '<div class="lot-status-name">Торги в стадии приема заявок</div></div>'
        + '<div class="lot-cost-item date">'
        + '<div class="title">Окончание приема заявок:</div>'
        + '<div class="value">20.11.2026 11:00</div></div>'
        + '</div>'
        + recommendations
        + '</body></html>'
    )


@pytest.mark.parametrize("visible_identity", [False, True])
def test_unique_scoped_sku_is_sufficient_without_visible_id(visible_identity: bool) -> None:
    html = _page(visible_identity=visible_identity)
    soup = BeautifulSoup(html, "html.parser")
    sku = soup.select_one('[itemprop="sku"][content]')
    assert sku is not None
    primary = sku.find_parent(class_="lot-container")
    assert primary is not None
    assert SKU not in primary.get_text(" ", strip=True)
    assert len(soup.select(".lot-container")) == 15

    lot = parse_mets_lot(html, URL)

    assert lot.external_id == "244025-5"
    assert lot.title == "Земельный участок, г. Ярославль"
    assert lot.start_price == 6_220_123
    assert lot.auction_status == "active"
    assert lot.application_deadline.isoformat() == "2026-11-20T11:00:00"
    assert "Рекомендация" not in lot.title
    assert lot.lot_url == URL


def test_other_sku_is_never_accepted_even_with_visible_matching_id() -> None:
    html = _page().replace(META, '<meta itemprop="sku" content="244025-МЭТС-6">')
    with pytest.raises(MetsEvidenceError, match="SKU"):
        parse_mets_lot(html, URL)


def test_current_procedure_timeline_outside_primary_lot_supplies_dates():
    primary = BeautifulSoup(_page(), "html.parser").select_one(".lot-container")
    timeline = '''<noindex><div class="lot-info-block info-type_3">
      <div class="lot-info-item"><div class="title">Форма проведения торгов и подачи предложений</div><div class="value">Открытый аукцион</div></div>
      <div class="lot-info-item"><div class="title">Начало предоставления заявок на участие</div><div class="value">01.11.2026 10:00</div></div>
      <div class="lot-info-item"><div class="title">Окончание предоставления заявок на участие</div><div class="value">20.11.2026 11:00</div></div>
      <div class="lot-info-item"><div class="title">Дата и время проведения торгов</div><div class="value">21.11.2026 12:00</div></div>
      <div class="lot-info-item"><div class="title">Дата и время подведения результатов торгов</div><div class="value">25.11.2026 18:00</div></div>
    </div></noindex>'''
    page = '<div class="competitions-block">' + str(primary) + timeline + '</div>'
    lot = parse_mets_lot(page, URL)
    assert lot.application_start_at.isoformat() == "2026-11-01T10:00:00"
    assert lot.application_deadline.isoformat() == "2026-11-20T11:00:00"
    assert lot.auction_at.isoformat() == "2026-11-21T12:00:00"
    assert lot.auction_type == "Открытый аукцион"
    alternate = page.replace("Начало предоставления заявок на участие", "Дата и время начала подачи заявок")
    alternate = alternate.replace("Окончание предоставления заявок на участие", "Дата и время окончания приема заявок")
    parsed = parse_mets_lot(alternate, URL)
    assert parsed.application_start_at == lot.application_start_at
    assert parsed.application_deadline == lot.application_deadline
    public = page.replace('Дата и время проведения торгов', 'Посторонняя дата')
    assert parse_mets_lot(public, URL).auction_at is None
    # A separate procedure's timeline is not associated with our SKU.
    unrelated = str(primary) + '<div class="competitions-block">' + timeline + '</div>'
    assert parse_mets_lot(unrelated, URL).auction_at is None


def test_multiple_identical_skus_are_ambiguous_and_fail_closed() -> None:
    html = _page().replace(META, META + META)
    with pytest.raises(MetsEvidenceError, match="SKU"):
        parse_mets_lot(html, URL)


def test_unscoped_head_sku_still_requires_visible_identifier() -> None:
    html = (
        _page(visible_identity=False)
        .replace(META, "", 1)
        .replace("<html><body>", f"<html><head>{META}</head><body>", 1)
    )
    with pytest.raises(MetsEvidenceError, match="identifier"):
        parse_mets_lot(html, URL)


def test_no_sku_and_no_visible_identifier_fail_closed() -> None:
    html = _page(visible_identity=False).replace(META, "", 1)
    with pytest.raises(MetsEvidenceError, match="identifier"):
        parse_mets_lot(html, URL)


def _scoped_view(
    *,
    include_sku: bool,
    cadastres: tuple[str, ...],
    extra_lot_container: bool = False,
) -> str:
    """One view: a lot-container and its sibling official cadastral info blocks."""
    panel = (
        '<div class="lot-container"><div class="general-block">'
        '<div class="lot-generalinfoblock whiteblock"><div class="header">'
        + (META if include_sku else "")
        + '</div></div></div>'
        + '<h2 class="lot-title">Квартира в Ярославле</h2>'
        + '<div class="lot-property-summary">Недвижимое имущество: '
        + 'жилое помещение, общая площадь 52 квадратных метра.</div>'
        + '<div class="lot-cost-item price"><div class="value">6 220 123 ₽</div>'
        + '<div class="title">Начальная цена</div></div>'
        + '<div class="lot-cost-item status"><div class="lot-status-name">'
        + 'Торги в стадии приема заявок</div></div>'
        + '</div>'
    )
    if extra_lot_container:
        panel += '<div class="lot-container"><h2>Другая карточка</h2></div>'

    info = "".join(
        '<div class="lot-info-block info-type_1"><div class="lot-info-item">'
        '<div class="value"><div class="kad_num">'
        f'<span class="kn_span">{cad}</span>'
        '</div></div></div></div>'
        for cad in cadastres
    )
    return '<div class="generalview-container">' + panel + info + '</div>'


def _multiview_page(
    primary_cadastres: tuple[str, ...],
    *,
    extra_primary_lot: bool = False,
    primary_noindex: bool = False,
) -> str:
    primary_view = _scoped_view(
        include_sku=True,
        cadastres=primary_cadastres,
        extra_lot_container=extra_primary_lot,
    )
    if primary_noindex:
        primary_view = '<noindex>' + primary_view + '</noindex>'
    recommendations = "".join(
        '<noindex>' + _scoped_view(
            include_sku=False,
            cadastres=(f"77:01:0000001:{100 + index}",),
        ) + '</noindex>'
        for index in range(14)
    )
    return '<html><body>' + primary_view + recommendations + '</body></html>'


def test_main_view_sibling_cadastre_is_verified_not_recommendations() -> None:
    """Simulate the November 12 provider layout with 15 separate views."""
    from bankrotai.connectors.registry.etp_incremental import _property_ready

    html = _multiview_page(("76:23:0000001:123",))
    soup = BeautifulSoup(html, "html.parser")
    assert len(soup.select(".generalview-container")) == 15
    assert len(soup.select(".lot-container")) == 15
    assert len(soup.select(".kad_num .kn_span")) == 15
    lot = parse_mets_lot(html, URL)

    assert lot.external_id == "244025-5"
    assert lot.cadastral_number == "76:23:0000001:123"
    assert lot.raw_data["cadastral_numbers"] == ["76:23:0000001:123"]
    assert lot.start_price == 6_220_123
    assert lot.auction_status == "active"
    assert _property_ready(lot) is True


def test_rec_only_cadastres_are_never_borrowed_by_primary_view() -> None:
    html = _multiview_page(())
    lot = parse_mets_lot(html, URL)
    assert lot.cadastral_number is None
    assert lot.raw_data["cadastral_numbers"] == []


def test_ambiguous_primary_view_cannot_supply_sibling_cadastre() -> None:
    html = _multiview_page(
        ("76:23:0000001:123",),
        extra_primary_lot=True,
    )
    lot = parse_mets_lot(html, URL)
    assert lot.cadastral_number is None


def test_noindex_primary_view_cannot_supply_sibling_cadastre() -> None:
    html = _multiview_page(
        ("76:23:0000001:123",),
        primary_noindex=True,
    )
    lot = parse_mets_lot(html, URL)
    assert lot.cadastral_number is None


def test_main_view_multiple_cadastres_preserved_as_multi_object() -> None:
    html = _multiview_page((
        "76:23:0000001:123",
        "76:23:0000001:124",
        "76:23:0000001:123",
    ))
    lot = parse_mets_lot(html, URL)
    assert lot.cadastral_number == "76:23:0000001:123"
    assert lot.raw_data["cadastral_numbers"] == [
        "76:23:0000001:123", "76:23:0000001:124",
    ]
    assert lot.raw_data["cadastral_multi_object"] is True


def test_unscoped_page_cannot_borrow_unrelated_generalview_cadastre() -> None:
    html = (
        '<html><body>'
        '<div>Идентификационный номер: 244025-МЭТС-5</div>'
        '<h2>Квартира в Ярославле</h2>'
        '<div>6 220 123 ₽ Начальная цена</div>'
        '<div>Торги в стадии приема заявок</div>'
        + _scoped_view(include_sku=False, cadastres=("77:01:0000001:888",))
        + '</body></html>'
    )
    lot = parse_mets_lot(html, URL)
    assert lot.cadastral_number is None


@pytest.mark.parametrize(
    ("title", "expected_category"),
    [
        ("Земельный участок в Тверской обл., 600 кв.м.", "land"),
        (
            "Коттедж (гостиница) 637,3 кв.м на участках 5085 кв.м.",
            "house",
        ),
        (
            "Гараж 36 кв.м. и земельный участок 36 кв.м. в ХМАО-Югра",
            "land",
        ),
    ],
)
def test_verified_mets_property_title_beats_transport_disclosure(
    title: str, expected_category: str,
) -> None:
    """Unrelated access/transport wording in details must not turn land into car."""
    from bankrotai.connectors.registry.etp_incremental import _property_ready

    html = (
        '<html><body><div class="lot-container">'
        + META
        + f'<h2 class="lot-title">{title}</h2>'
        + '<span itemprop="description">'
        + 'Доступ автотранспорта осуществляется через автомобильную дорогу. '
        + 'Кадастровый номер: 76:23:0000001:123.'
        + '</span>'
        + '<div class="lot-cost-item price"><div class="value">6 220 123 ₽</div>'
        + '<div class="title">Начальная цена</div></div>'
        + '<div class="lot-cost-item status"><div class="lot-status-name">'
        + 'Торги в стадии приема заявок</div></div>'
        + '</div></body></html>'
    )
    lot = parse_mets_lot(html, URL)
    assert lot.cadastral_number == "76:23:0000001:123"
    assert lot.category == expected_category
    assert _property_ready(lot) is True


@pytest.mark.parametrize(
    ("title", "description", "with_cadastre"),
    [
        (
            "Автомобиль легковой с дополнительным оборудованием",
            "Детали транспортного средства.",
            True,
        ),
        (
            "Имущество, лот 5",
            "Автомобиль, рядом земельный участок.",
            True,
        ),
        (
            "Земельный участок в Тверской обл.",
            "Автомобильная дорога, доступ автотранспорта.",
            False,
        ),
    ],
)
def test_mets_category_override_requires_verified_property_title_and_cadastre(
    title: str, description: str, with_cadastre: bool,
) -> None:
    """Vehicle/unclear titles and missing cadastres cannot enter property inventory."""
    from bankrotai.connectors.registry.etp_incremental import _property_ready
    extra = " Кадастровый номер: 76:23:0000001:123." if with_cadastre else ""
    html = (
        '<html><body><div class="lot-container">'
        + META
        + f'<h2 class="lot-title">{title}</h2>'
        + '<span itemprop="description">'
        + description + extra
        + '</span>'
        + '<div class="lot-cost-item price"><div class="value">6 220 123 ₽</div>'
        + '<div class="title">Начальная цена</div></div>'
        + '<div class="lot-cost-item status"><div class="lot-status-name">'
        + 'Объявленные торги</div></div>'
        + '</div></body></html>'
    )
    lot = parse_mets_lot(html, URL)
    assert _property_ready(lot) is False
    if with_cadastre:
        assert lot.category == "car"
    else:
        assert lot.cadastral_number is None


def _procedure_page(external_id: str, form: str, items: tuple[tuple[str, str], ...]) -> str:
    primary = BeautifulSoup(_page(), "html.parser").select_one(".lot-container")
    trade, lot_number = external_id.split("-")
    primary.select_one('[itemprop="sku"][content]')["content"] = f"{trade}-МЭТС-{lot_number}"
    timeline = (
        '<noindex><div class="lot-info-block info-type_3">'
        '<div class="lot-info-item"><div class="title">'
        'Форма проведения торгов и подачи предложений</div><div class="value">'
        + form + '</div></div>'
    )
    for label, value in items:
        timeline += (
            '<div class="lot-info-item"><div class="title">'
            + label + '</div><div class="value">' + value + '</div></div>'
        )
    timeline += '</div></noindex>'
    return '<div class="competitions-block">' + str(primary) + timeline + '</div>'


def test_open_auction_uses_price_proposal_start_not_results_time() -> None:
    page = _procedure_page(
        "248260-1",
        "Открытый аукцион с открытой формой представления предложений о цене",
        (
            ("Начало предоставления заявок на участие", "25.11.2026 10:00"),
            ("Окончание предоставления заявок на участие", "29.12.2026 16:00"),
            ("Начало подачи предложений о цене имущества", "15.01.2027 10:00"),
            ("Дата и время подведения результатов торгов", "15.01.2027 11:00"),
        ),
    )
    lot = parse_mets_lot(page, "https://m-ets.ru/248260-1")
    assert lot.application_start_at.isoformat() == "2026-11-25T10:00:00"
    assert lot.application_deadline.isoformat() == "2026-12-29T16:00:00"
    assert lot.auction_at.isoformat() == "2027-01-15T10:00:00"


def test_open_auction_parses_explicit_primary_procedure_sentence() -> None:
    page = _procedure_page(
        "243646-1",
        "Открытый аукцион с открытой формой представления предложений о цене",
        (
            ("Начало предоставления заявок на участие", "03.11.2026 00:00"),
            ("Окончание предоставления заявок на участие", "09.12.2026 23:59"),
            (
                "Порядок, место, срок и время представления заявок на участие в торгах и предложений о цене",
                "Торги будут проводиться 14.12.2026г. в 12 ч.00мин. по московскому времени.",
            ),
            ("Дата и время подведения результатов торгов", "14.12.2026 15:00"),
        ),
    )
    lot = parse_mets_lot(page, "https://m-ets.ru/243646-1")
    assert lot.auction_at.isoformat() == "2026-12-14T12:00:00"


def test_public_offer_price_period_is_not_promoted_to_auction_date() -> None:
    page = _procedure_page(
        "239994-13",
        "Открытые торги посредством публичного предложения",
        (
            ("Начало предоставления заявок на участие", "19.10.2026 00:00"),
            ("Окончание предоставления заявок на участие", "08.12.2026 00:00"),
            ("Начало подачи предложений о цене имущества", "09.12.2026 00:00"),
            (
                "Порядок, место, срок и время представления заявок на участие в торгах и предложений о цене",
                "Торги будут проводиться 14.12.2026г. в 12 ч.00мин.",
            ),
        ),
    )
    lot = parse_mets_lot(page, "https://m-ets.ru/239994-13")
    assert lot.application_start_at.isoformat() == "2026-10-19T00:00:00"
    assert lot.application_deadline.isoformat() == "2026-12-08T00:00:00"
    assert lot.auction_at is None


def test_conflicting_primary_auction_start_labels_remain_unresolved() -> None:
    page = _procedure_page(
        "248260-1",
        "Открытый аукцион с открытой формой представления предложений о цене",
        (
            ("Дата и время проведения торгов", "15.01.2027 10:00"),
            ("Начало подачи предложений о цене имущества", "15.01.2027 11:00"),
        ),
    )
    lot = parse_mets_lot(page, "https://m-ets.ru/248260-1")
    assert lot.auction_at is None


def test_open_auction_parses_primary_torgi_sostoyatsya_clock() -> None:
    # The public land-property card 247761-МЭТС-1 also states the bidding start
    # in its exact procedure text as "Торги состоятся 29.12.2026 в 07:00".
    # Omit the duplicated structured start label here to exercise that fallback.
    page = _procedure_page(
        "247761-1",
        "Открытый аукцион с открытой формой представления предложений о цене",
        (
            ("Начало предоставления заявок на участие", "23.11.2026 00:00"),
            ("Окончание предоставления заявок на участие", "28.12.2026 00:00"),
            (
                "Порядок, место, срок и время представления заявок на участие в торгах и предложений о цене",
                'Торги состоятся 29.12.2026 в 07:00 (МСК) на ЭТП ООО "МЭТС".',
            ),
            ("Дата и время подведения результатов торгов", "29.12.2026 11:00"),
        ),
    )
    lot = parse_mets_lot(page, "https://m-ets.ru/247761-1")
    assert lot.auction_at.isoformat() == "2026-12-29T07:00:00"


def test_date_refresh_reads_explicit_summary_labels_even_with_mixed_css_and_precise_clocks():
    import asyncio
    from types import SimpleNamespace
    from bankrotai.connectors.registry.mets_public import MetsConnector
    from bankrotai.services.map_auction_dates import fetch_dates

    primary = BeautifulSoup(_page(), "html.parser").select_one(".lot-container")
    for item in BeautifulSoup("""
      <div class="lot-cost-item"><div class="title">Начало приёма заявок:</div>
      <div class="value">10.11.2026 9:01:07</div></div>
      <div class="lot-cost-item"><div class="title">Дата и время проведения торгов:</div>
      <div class="value">21.11.2026 г. в 9:03:12</div></div>
    """, "html.parser").select(".lot-cost-item"):
        primary.append(item)
    requests = []

    def fake_get(url, *, prefer_procedure_dates):
        requests.append((url, prefer_procedure_dates))
        return str(primary)

    connector = MetsConnector()
    connector.pilot._get = fake_get
    detail = asyncio.run(fetch_dates(connector, SimpleNamespace(
        source_system="m-ets.ru", external_id="244025-5",
        lot_url=URL, source_url=URL, raw_data={},
    )))
    assert requests == [(URL, True)]
    assert detail.application_start_at.isoformat() == "2026-11-10T09:01:07"
    assert detail.application_deadline.isoformat() == "2026-11-20T11:00:00"
    assert detail.auction_at.isoformat() == "2026-11-21T09:03:12"


def test_duplicate_explicit_procedure_start_is_not_last_entry_wins():
    page = _procedure_page("244025-5", "Открытый аукцион", (
        ("Начало предоставления заявок на участие", "01.11.2026 10:00"),
        ("Начало предоставления заявок на участие", "02.11.2026 10:00"),
    ))
    detail = parse_mets_lot(page, URL)
    assert detail.application_start_at is None
