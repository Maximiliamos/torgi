"""Redacted structural fixtures derived from the Electro public catalogue capture."""
import asyncio
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
from electro_torgi_fakes import offline_redis

from bankrotai.connectors.etp_sources import PROFILES
from bankrotai.connectors.etp_sources.electro_torgi import (
    BASE, LISTING_URL, ElectroCatalogueError, ProcedureObservation, parse_catalogue_page,
    parse_individual_lot, parse_procedure, parse_single_auction_procedure, probe_public_catalogue,
)


@pytest.fixture(autouse=True)
def mock_db_guards(monkeypatch):
    monkeypatch.setattr("bankrotai.services.electro_torgi_access.require_probe_access", lambda: None)
    monkeypatch.setattr("bankrotai.services.source_access_guard.require_source_access", lambda source: None)


def card(identity: int = 123, count: int = 1, description: str = "Земельный участок") -> str:
    return f"""
    <li class="collection-item">
      <a class="block-lot" href="/oaof/{identity}"></a><div class="row">
      <a class="block-lot" href="/oaof/{identity}"></a>
      <a class="blue-text bold" href="/oaof/{identity}">Торги по реализации имущества</a>
      <p class="light">
        <nobr><i class="mdi ti ti-applications-start" title="Начало приема заявок"></i> 24.12.2026 10:00:00</nobr>
        <nobr><i class="mdi ti ti-applications-end" title="Окончание приема заявок"></i> 08.02.2027 10:00:00</nobr>
      </p>
      <p class="light">Номер торгов: <span class="bold"><a href="/oaof/{identity}">{identity}–ОАОФ</a></span>
        <nobr><span class="competition-status-round competition-status-4"></span>
          <b><span class="competition-status-text-4">Идет прием заявок</span></b></nobr>
      </p>
      <p class="light">Лот 1: <span class="normal">{description}</span></p>
      <div class="col s12 m5 l4 right-align"><div>{count} лот на сумму</div>
      <div class="fs36 light">100 000.00 <span class="kopeyki">₽</span></div></div></div>
    </li>
    """


def listing(page: int = 1, total_pages: int = 12, cards: str | None = None) -> str:
    links = "".join(
        f'<li class="active blue"><a>{n}</a></li>' if n == page
        else f'<li><a href="{LISTING_URL}&page={n}">{n}</a></li>'
        for n in range(1, total_pages + 1)
    )
    next_control = (
        '<li class="disabled"><a>»</a></li>' if page == total_pages else
        f'<li><a href="{LISTING_URL}&page={page + 1}" rel="next">»</a></li>'
    )
    return f"""<form id="search_form" method="GET" action="{BASE}">
    <input type="hidden" name="search" value="true">
    <select name="status_id"><option value="3">Объявлен</option>
    <option selected="selected" value="4">Идет прием заявок</option></select></form>
    <ul class="collection">{cards if cards is not None else card()}</ul>
    <ul class="pagination">{links}{next_control}</ul>"""


def test_active_snapshot_shape_is_procedure_not_individual_lot() -> None:
    html = listing(cards="".join(card(i) for i in range(1, 16)))
    parsed = parse_catalogue_page(html, url=LISTING_URL, page=1)
    assert len(parsed.procedures) == 15
    assert parsed.next_page == 2 and not parsed.terminal_proven
    row = parsed.procedures[0]
    assert row.identity == "/oaof/1"
    assert row.lot_count == 1
    assert row.application_start and row.application_start.day == 24
    assert row.application_end and row.application_end.month == 2
    assert row.candidate_categories == ("land",)
    assert not hasattr(row, "auction_at")
    assert not hasattr(row, "price")


def test_multi_lot_aggregate_and_truncated_preview_not_lot_proof() -> None:
    parsed = parse_catalogue_page(listing(cards=card(count=2, description="Автомобиль")), url=LISTING_URL, page=1)
    assert parsed.procedures[0].lot_count == 2
    assert parsed.procedures[0].candidate_categories == ("vehicle",)


def test_native_terminal_page_requires_disabled_next() -> None:
    html = listing(page=12)
    parsed = parse_catalogue_page(html, url=LISTING_URL + "&page=12", page=12)
    assert parsed.next_page is None and parsed.terminal_proven
    with pytest.raises(ElectroCatalogueError):
        parse_catalogue_page(html.replace('class="disabled"', ''), url=LISTING_URL + "&page=12", page=12)


@pytest.mark.parametrize("html,url", [
    ("<html>Проверка браузера…</html>", LISTING_URL),
    (listing().replace('selected="selected" value="4"', 'value="4"'), LISTING_URL),
    (listing().replace("competition-status-text-4", "competition-status-text-3"), LISTING_URL),
    (listing().replace("status_id=4", "status_id=3"), LISTING_URL),
    (listing(), BASE),
    (listing(cards=card() + card()), LISTING_URL),
    (listing(cards=card() + '<li class="collection-item">malformed</li>'), LISTING_URL),
    (listing().replace(f'href="{LISTING_URL}&page=3"', f'href="{LISTING_URL}&page=4"'), LISTING_URL),
    (listing(cards=""), LISTING_URL),
    (listing().replace("Начало приема заявок", "Дата проведения"), LISTING_URL),
])
def test_fail_closed_on_unverified_active_catalogue(html: str, url: str) -> None:
    with pytest.raises(ElectroCatalogueError):
        parse_catalogue_page(html, url=url, page=1)


@pytest.mark.parametrize("status", [403, 429, 503])
def test_live_probe_rejects_non_200_even_with_plausible_html(status: int, monkeypatch, offline_redis) -> None:
    from test_electro_torgi_browser import configure_browser_test, mock_browser
    configure_browser_test(monkeypatch, offline_redis)
    with mock_browser({LISTING_URL: (status, listing())}) as (page, _, _, _):
        result = probe_public_catalogue()
    assert result["success"] is False
    assert f"HTTP {status}" in str(result["error"])
    assert page.calls == [LISTING_URL]
    assert len(page.robots_calls) == 1


def test_recovery_probe_proves_reachability_not_ingestion_or_source_end(monkeypatch, offline_redis) -> None:
    from test_electro_torgi_browser import configure_browser_test, mock_browser
    configure_browser_test(monkeypatch, offline_redis)
    with mock_browser({LISTING_URL: (200, listing())}):
        result = probe_public_catalogue()
    assert result["success"] is True
    assert result["verified_details"] == 0
    assert result["ingestion_enabled"] is False
    assert result["complete_source_inventory"] is False
    assert result["safe_for_archival"] is False
    profile = next(p for p in PROFILES if p.source_id == "electro-torgi.ru")
    assert profile.listing_url == LISTING_URL
    assert profile.status == "blocked" and profile.blocked_reason


# Structure from the operator-provided raw /oaof/43115 (24 Dec 2026).
# Personal/organizational data, address, unrelated document and payment fields
# omitted; cadastral number replaced. Native labels, dates, links and amount retained.
_PROCEDURE_HTML = '<link rel="canonical" href="https://bankrotstvo.electro-torgi.ru/oaof/43115">' + "<ul class=\"tabs\">\n                    <li class=\"tab\"><a class=\"active\" href=\"#main-info\">Общее</a></li>\n                    <li class=\"tab\"><a href=\"#lots\">Лоты (1)</a></li>\n                    <li class=\"tab\"><a href=\"#documents\">Документы (2)</a></li>\n                                                                                </ul><div id=\"main-info\"><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Номер торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            43115–ОАОФ (Открытый аукцион с открытой формой представления предложений о цене)\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Статус торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            <span class=\"competition-status-round competition-status-4\">&nbsp;</span><span class=\"competition-status-text-4\">идет прием заявок</span>\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Начало приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            16.11.2026 10:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Окончание приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            25.12.2026 10:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Дата проведения торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            28.12.2026 10:00:00\n                    </div>\n    </div></div><div id=\"lots\" class=\"col s12 white tab-cnt\">\n                    <a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/oaof/43115/lots/38942\"\n                   class=\"blue-text\">Нежилое помещение площадью 42,8 м2, кадастровый номер 00:00:000000:1</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">1</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    3 150 000.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a></div>"

def _observed() -> ProcedureObservation:
    return ProcedureObservation(
        "/oaof/43115", 1, datetime(2026, 11, 16, 10), datetime(2026, 12, 25, 10),
        ("real_estate",),
    )


def test_native_selected_page_2_and_12_shapes() -> None:
    # Native route prefixes newly observed in the operator's selected page 2.
    routes = ["oaof"] * 9 + ["otpp"] * 3 + ["oacf", "ztpp", "ocof"]
    rows = "".join(card(i, count=6 if kind == "ztpp" else 1).replace("/oaof/", f"/{kind}/")
                   for i, kind in enumerate(routes, 1))
    # Real native pager drops empty filter keys, preserving search and status.
    short = BASE + "?search=true&status_id=4"
    page2 = parse_catalogue_page(listing(page=2, cards=rows).replace(LISTING_URL, short),
                                 url=short + "&page=2", page=2)
    assert len(page2.procedures) == 15
    assert sum(row.lot_count for row in page2.procedures) == 20
    assert page2.next_page == 3 and not page2.terminal_proven
    rows = "".join(card(i, count={1: 3, 2: 2, 3: 2}.get(i, 1)) for i in range(1, 14))
    last = parse_catalogue_page(listing(page=12, cards=rows).replace(LISTING_URL, short),
                                url=short + "&page=12", page=12)
    assert len(last.procedures) == 13
    assert sum(row.lot_count for row in last.procedures) == 17
    assert last.next_page is None and last.terminal_proven


def test_single_auction_exact_native_lot_and_dates() -> None:
    lot = parse_single_auction_procedure(
        _PROCEDURE_HTML, url="https://bankrotstvo.electro-torgi.ru/oaof/43115", expected=_observed(),
    )
    assert lot.external_id == "electro-torgi.ru:oaof-43115-38942"
    assert lot.lot_url == "https://bankrotstvo.electro-torgi.ru/oaof/43115/lots/38942"
    assert lot.category == "real_estate"
    assert lot.current_price == 3_150_000
    assert lot.start_price is None  # displayed amount is not labelled initial price
    assert lot.application_start_at == datetime(2026, 11, 16, 10)
    assert lot.application_deadline == datetime(2026, 12, 25, 10)
    assert lot.auction_at == datetime(2026, 12, 28, 10)
    assert lot.auction_timezone == "Europe/Moscow"
    assert lot.raw_data["individual_lot_page_verified"] is False
    assert lot.raw_data["complete_source_inventory"] is False


@pytest.mark.parametrize("old,new", [
    ("Лоты (1)", "Лоты (2)"),
    ("/oaof/43115/lots/38942", "/oaof/43116/lots/38942"),
    ("28.12.2026 10:00:00", "24.12.2026 10:00:00"),
    ("25.12.2026 10:00:00", "26.12.2026 10:00:00"),
    ("Дата проведения торгов", "Дата подведения итогов"),
    ("lot-status-3", "lot-status-9"),
    ("mdi-currency-rub", "mdi-currency-eur"),
])
def test_single_auction_fails_closed_for_other_lot_or_unproven_dates(old: str, new: str) -> None:
    with pytest.raises(ElectroCatalogueError):
        parse_single_auction_procedure(
            _PROCEDURE_HTML.replace(old, new),
            url="https://bankrotstvo.electro-torgi.ru/oaof/43115", expected=_observed(),
        )


# Native relevant DOM fragments, with all unrelated fields and personal data omitted.
_INDIVIDUAL_HTML = '<link rel="canonical" href="https://bankrotstvo.electro-torgi.ru/oaof/43115/lots/38942">' + "<span class=\"black-text\">\n             <a href=\"https://bankrotstvo.electro-torgi.ru/oaof/43115\" class=\"backlink mdi mdi-arrow-left\"></a>\n            Лот № 1(торги № 43115–ОАОФ)\n        </span><div class=\"tab-cnt white p20\"><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Статус торгов по лоту\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            <span class=\"competition-status-round lot-status-3\">&nbsp;</span><span class=\"bold lot-status-text-3\">идет прием заявок</span>\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Начало приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            <i class=\"mdi ti ti-applications-start\"></i> 16.11.2026 10:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Окончание приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            <i class=\"mdi ti ti-applications-end\"></i> 25.12.2026 10:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Дата проведения торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            <i class=\"mdi ti ti-calendar\"></i> 28.12.2026 10:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Начальная цена продажи имущества\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            3 150 000.00 руб.\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Наименование лота\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            Нежилое помещение площадью 42,8 м2, кадастровый номер 00:00:000000:1\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Тип имущества\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            Здания (кроме жилых) и сооружения, не включенные в другие группировки\n                    </div>\n    </div><div class=\"col s12 m5 l4 right-align\">\n                <small class=\"grey-text\">\n                    Начальная цена продажи\n                </small>\n                <div class=\"fs36 light\">\n                    3 150 000.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </div>\n                <p>\n                                    </p>\n            </div></div>"
_PUBLIC_HTML = '<link rel="canonical" href="https://bankrotstvo.electro-torgi.ru/otpp/43300">' + "<ul class=\"tabs\">\n                    <li class=\"tab\"><a class=\"active\" href=\"#main-info\">Общее</a></li>\n                    <li class=\"tab\"><a href=\"#lots\">Лоты (1)</a></li>\n                    <li class=\"tab\"><a href=\"#documents\">Документы (2)</a></li>\n                                                                                </ul><div id=\"main-info\"><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Номер торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            43300–ОТПП (Открытые торги посредством публичного предложения)\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Статус торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            <span class=\"competition-status-round competition-status-4\">&nbsp;</span><span class=\"competition-status-text-4\">идет прием заявок</span>\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Начало приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            18.12.2026 00:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Окончание приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            28.02.2027 00:00:00\n                    </div>\n    </div></div><div id=\"lots\"><a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/otpp/43300/lots/39208\"\n                   class=\"blue-text\">Жилое помещение (квартира), кадастровый номер 00:00:000000:1, общей площадью 60,6 кв. м.</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">1</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    1 620 000.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a></div>"
_MULTI_HTML = '<link rel="canonical" href="https://bankrotstvo.electro-torgi.ru/ztpp/43317">' + "<ul class=\"tabs\">\n                    <li class=\"tab\"><a class=\"active\" href=\"#main-info\">Общее</a></li>\n                    <li class=\"tab\"><a href=\"#lots\">Лоты (6)</a></li>\n                    <li class=\"tab\"><a href=\"#documents\">Документы (2)</a></li>\n                                                                                </ul><div id=\"main-info\"><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Номер торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            43317–ЗТПП (Закрытые торги посредством публичного предложения)\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Статус торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            <span class=\"competition-status-round competition-status-4\">&nbsp;</span><span class=\"competition-status-text-4\">идет прием заявок</span>\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Начало приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            21.12.2026 09:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Окончание приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            11.03.2027 18:00:00\n                    </div>\n    </div></div><div id=\"lots\"><a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/ztpp/43317/lots/39238\"\n                   class=\"blue-text\">Непрофильное движимое имущество</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">1</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    13 500.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a><a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/ztpp/43317/lots/39242\"\n                   class=\"blue-text\">Непрофильное движимое имущество</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">2</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    13 500.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a><a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/ztpp/43317/lots/39243\"\n                   class=\"blue-text\">Непрофильное движимое имущество</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">3</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    9 000.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a><a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/ztpp/43317/lots/39244\"\n                   class=\"blue-text\">Непрофильное движимое имущество</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">4</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    22 500.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a><a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/ztpp/43317/lots/39245\"\n                   class=\"blue-text\">Непрофильное движимое имущество</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">5</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    31 500.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a><a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/ztpp/43317/lots/39246\"\n                   class=\"blue-text\">Непрофильное движимое имущество</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">7</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    81 000.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a></div>"

def _public_expected() -> ProcedureObservation:
    return ProcedureObservation("/otpp/43300", 1, datetime(2026, 12, 18), datetime(2027, 2, 28), ("real_estate",))


def _multi_expected() -> ProcedureObservation:
    return ProcedureObservation("/ztpp/43317", 6, datetime(2026, 12, 21, 9), datetime(2027, 3, 11, 18), ())


def test_public_offer_explicit_window_no_auction() -> None:
    result = parse_procedure(_PUBLIC_HTML, url="https://bankrotstvo.electro-torgi.ru/otpp/43300", expected=_public_expected())
    assert result.form == "public_offer" and result.auction is None
    assert result.application_start == datetime(2026, 12, 18)
    assert result.application_end == datetime(2027, 2, 28)
    assert [(lot.number, lot.native_id) for lot in result.lots] == [("1", "39208")]
    assert result.lots[0].displayed_price == 1_620_000


def test_native_multi_lot_numbers_need_not_be_consecutive() -> None:
    result = parse_procedure(_MULTI_HTML, url="https://bankrotstvo.electro-torgi.ru/ztpp/43317", expected=_multi_expected())
    assert result.form == "public_offer" and result.auction is None
    assert [lot.number for lot in result.lots] == ["1", "2", "3", "4", "5", "7"]
    assert [lot.native_id for lot in result.lots] == ["39238", "39242", "39243", "39244", "39245", "39246"]
    # Unknown descriptions stay visible and are not silently filtered as proof.
    assert len(result.lots) == 6
    with pytest.raises(ElectroCatalogueError):
        parse_procedure(_MULTI_HTML.replace("/lots/39242", "/lots/39238"),
                        url=result.url, expected=_multi_expected())


def test_individual_exact_initial_price_type_area_and_id() -> None:
    procedure = parse_procedure(_PROCEDURE_HTML, url="https://bankrotstvo.electro-torgi.ru/oaof/43115", expected=_observed())
    lot = parse_individual_lot(_INDIVIDUAL_HTML, url=procedure.lots[0].url, procedure=procedure)
    assert lot.external_id == "electro-torgi.ru:oaof-43115-38942"
    assert lot.start_price == lot.current_price == 3_150_000
    assert lot.category == "real_estate" and lot.area == 42.8
    assert lot.auction_at == datetime(2026, 12, 28, 10)
    assert lot.detail_level == "detail" and lot.raw_data["individual_lot_page_verified"] is True


@pytest.mark.parametrize("old,new", [
    ('rel="canonical"', 'rel="alternate"'),
    ("Лот № 1", "Лот № 2"), ("lot-status-text-3", "lot-status-text-4"),
    ("28.12.2026 10:00:00", "29.12.2026 10:00:00"),
    ("3 150 000.00 руб.", "3 250 000.00 руб."),
    ("Начальная цена продажи имущества", "Цена"),
])
def test_individual_rejects_mismatched_facts(old: str, new: str) -> None:
    procedure = parse_procedure(_PROCEDURE_HTML, url="https://bankrotstvo.electro-torgi.ru/oaof/43115", expected=_observed())
    with pytest.raises(ElectroCatalogueError):
        parse_individual_lot(_INDIVIDUAL_HTML.replace(old, new), url=procedure.lots[0].url, procedure=procedure)


def test_registered_adapter_preserves_access_gate_and_exact_entry_point() -> None:
    from bankrotai.connectors.etp_sources import SOURCE_CONNECTOR_TYPES, SourceAccessError
    from bankrotai.connectors.etp_sources.electro_torgi_adapter import ElectroTorgiConnector

    connector = SOURCE_CONNECTOR_TYPES["electro-torgi.ru"]()
    assert isinstance(connector, ElectroTorgiConnector)
    with patch.object(connector.session, "get") as get:
        with pytest.raises(SourceAccessError):
            asyncio.run(connector.search({}))
        with pytest.raises(SourceAccessError):
            asyncio.run(connector.fetch_lot("electro-torgi.ru:oaof-43115-38942"))
        get.assert_not_called()
    assert asyncio.run(connector.healthcheck()).status == "blocked"


def test_http_adapter_stops_without_an_approved_browser(monkeypatch) -> None:
    from bankrotai.connectors.etp_sources.electro_torgi_adapter import ElectroTorgiConnector
    from bankrotai.connectors.etp_sources.common import SourceAccessError

    class TestConnector(ElectroTorgiConnector):
        profile = replace(ElectroTorgiConnector.profile, status="candidate", blocked_reason=None)
    monkeypatch.setenv("ELECTRO_TORGI_TRANSPORT", "http")
    connector = TestConnector()
    with patch.object(connector.session, "get") as get:
        with pytest.raises(SourceAccessError, match="not approved for HTTP"):
            asyncio.run(connector.search({}))
        get.assert_not_called()


@pytest.mark.parametrize("route,abbreviation,form_name,kind", [
    ("oacf", "ОАЗФ", "Открытый аукцион с закрытой формой представления предложений о цене", "sealed_bids"),
    ("ocof", "ОКОФ", "Открытый конкурс с открытой формой представления предложений о цене", "competition"),
])
def test_alternative_observed_route_requires_explicit_detail_form_and_clock(
    route: str, abbreviation: str, form_name: str, kind: str,
) -> None:
    # Only route/abbreviation and form options are observed for these two
    # shapes. This fixture proves the conditional contract, not live detail.
    expected = replace(_observed(), identity=f"/{route}/43115")
    url = f"https://bankrotstvo.electro-torgi.ru{expected.identity}"
    raw = _PROCEDURE_HTML.replace("/oaof/", f"/{route}/").replace("ОАОФ", abbreviation)
    raw = raw.replace("Открытый аукцион с открытой формой представления предложений о цене", form_name)
    procedure = parse_procedure(raw, url=url, expected=expected)
    assert procedure.form == kind and procedure.auction == datetime(2026, 12, 28, 10)
    with pytest.raises(ElectroCatalogueError):
        parse_procedure(raw.replace(form_name, "Неподтвержденная форма"), url=url, expected=expected)
    with pytest.raises(ElectroCatalogueError):
        parse_procedure(raw.replace("Дата проведения торгов", "Дата подведения итогов"), url=url, expected=expected)

def test_browser_replay_without_network():
    from bankrotai.connectors.etp_sources.electro_replay import replay

    def entry(url, text, status=200):
        return {"request": {"method": "GET", "url": url},
                "response": {"status": status, "content": {"text": text}}}

    html = listing(cards=card(43115).replace("24.12.2026", "16.11.2026").replace("08.02.2027", "25.12.2026"))
    detail = "https://bankrotstvo.electro-torgi.ru/oaof/43115"
    entries = [entry(LISTING_URL + "&page=1", html), entry(detail, _PROCEDURE_HTML)]
    har = {"log": {"entries": entries}}
    pending = replay(har)
    assert not pending["verified_lots"] and not pending["complete_capture"]
    entries.append(entry(pending["missing_documents"][0], _INDIVIDUAL_HTML))
    result = replay(har)
    assert result["verified_lots"]["electro-torgi.ru:oaof-43115-38942"]["price"] == 3150000
    assert not result["safe_for_archival"] and not result["complete_capture"]
    entries.append(entry(LISTING_URL, "", 429))
    with pytest.raises(ValueError, match="429"):
        replay(har)


def test_chrome_repairs_nested_anchors():
    url = "https://bankrotstvo.electro-torgi.ru/oaof/43115"
    html = _PROCEDURE_HTML.replace('href="#lots"', f'href="{url}#lots"')
    html = html.replace('<a class="block-lot">', '<a class="block-lot"></a>')
    assert parse_procedure(html, url=url) == parse_procedure(_PROCEDURE_HTML, url=url)


def test_electro_price_uses_current_moscow_period_and_not_deposit():
    from bs4 import BeautifulSoup
    from bankrotai.connectors.etp_sources.electro_torgi import _period_prices

    soup = BeautifulSoup("""
    <div id="steps"><table><tr><th>№</th><th>Начало периода</th>
    <th>Окончание периода</th><th>Цена на периоде, руб.</th><th>Задаток</th></tr>
    <tr><td>1</td><td>01.12.2026 10:00:00</td><td>02.12.2026 10:00:00</td>
    <td>100 000.00</td><td>10000</td></tr>
    <tr><td>2</td><td>02.12.2026 10:00:00</td><td>03.12.2026 10:00:00</td>
    <td>90 000.00</td><td>9000</td></tr></table></div>""", "html.parser")
    lot = SimpleNamespace(start_price=100000, raw_data={})
    _period_prices(soup, lot, datetime(2026, 12, 1, 12))
    assert lot.current_price == 100000 and lot.next_interval_price == 90000
    _period_prices(soup, lot, datetime(2026, 12, 2, 10))
    assert lot.current_price == 90000 and lot.next_interval_price is None
    _period_prices(soup, lot, datetime(2026, 12, 3, 10))
    assert lot.current_price is None


def test_only_unambiguous_vehicle_previews_can_be_skipped():
    from bankrotai.connectors.etp_sources.chrome_electro import vehicle_only

    assert vehicle_only(SimpleNamespace(lot_count=2, candidate_categories=("vehicle", "vehicle")))
    assert not vehicle_only(SimpleNamespace(lot_count=2, candidate_categories=("vehicle",)))
    assert not vehicle_only(SimpleNamespace(lot_count=2, candidate_categories=("vehicle", "land")))


def test_mixed_procedure_skips_only_explicitly_closed_lot():
    url = "https://bankrotstvo.electro-torgi.ru/ztpp/43317"
    first = _MULTI_HTML.index("lot-status-3")
    html = _MULTI_HTML[:first] + _MULTI_HTML[first:].replace(
        "lot-status-3", "lot-status-4", 1
    ).replace("Идет прием заявок", "Торги завершены", 1)
    with pytest.raises(ElectroCatalogueError):
        parse_procedure(html, url=url)
    result = parse_procedure(html, url=url, active_only=True)
    assert [lot.number for lot in result.lots] == ["2", "3", "4", "5", "7"]


def test_registry_heading_is_not_evidence_of_fractional_ownership():
    from bankrotai.connectors.etp_sources.electro_torgi import _normalize
    from bankrotai.scrapers import is_sale_real_estate_lot

    proc = parse_procedure(_PROCEDURE_HTML, url="https://bankrotstvo.electro-torgi.ru/oaof/43115")
    title = ("Земельный участок, кадастровый номер: 50:38:0060226:6, "
             "виды разрешенного использования объекта недвижимости: садоводство, "
             "вид права, доля в праве: собственность")
    full = _normalize(proc, proc.lots[0], title, property_type="Земельные участки")
    assert is_sale_real_estate_lot(full)
    assert full.raw_data["source_title"] == title
    share = _normalize(proc, proc.lots[0], title.replace("собственность", "долевая собственность 1/2"))
    assert not is_sale_real_estate_lot(share)


def test_wrong_vehicle_label_requires_independent_property_evidence():
    from bankrotai.connectors.etp_sources.electro_torgi import _property_category

    title = "Гараж, площадь: 12,9 кв. м., кадастровый номер: 50:47:0020402:1723"
    cad = ["50:47:0020402:1723"]
    assert _property_category(title, "vehicle", "real_estate", cad) == "real_estate"
    assert _property_category(title, "vehicle", "real_estate", []) == "vehicle"
    assert _property_category(title + " и автомобиль", "vehicle", "real_estate", cad) == "vehicle"


def test_generic_structure_uses_individual_cadastral_description() -> None:
    old = "Нежилое помещение площадью 42,8 м2, кадастровый номер 00:00:000000:1"
    title = "Лот № 1 «Сооружение»."
    url = "https://bankrotstvo.electro-torgi.ru/oaof/43115"
    procedure = parse_procedure(_PROCEDURE_HTML.replace(old, title), url=url)
    asset = "Сооружение дорожного транспорта протяженностью 150 м, адрес (местоположение): Омская область, г. Омск."
    html = _INDIVIDUAL_HTML.replace(old, title).replace(
        "Здания (кроме жилых) и сооружения, не включенные в другие группировки",
        "Электрооборудование</div></div><div class='row table_row'>"
        "<div>Сведения об имуществе и порядок ознакомления с имуществом</div>"
        f"<div>{asset} Кадастровый номер 55:01:0000001:1",
    )
    lot = parse_individual_lot(html, url=procedure.lots[0].url, procedure=procedure)
    assert lot.category == "real_estate"
    assert lot.cadastral_number == "55:01:0000001:1"
    assert lot.raw_data["source_property_type"] == "Электрооборудование"
