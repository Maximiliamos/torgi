"""Redacted structural fixtures derived from the Electro public catalogue capture."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bankrotai.connectors.etp_sources import PROFILES
from bankrotai.connectors.etp_sources.electro_torgi import (
    BASE, LISTING_URL, ElectroCatalogueError, ProcedureObservation, parse_catalogue_page,
    parse_single_auction_procedure, probe_public_catalogue,
)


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
def test_live_probe_rejects_non_200_even_with_plausible_html(status: int) -> None:
    response = SimpleNamespace(status_code=status, content=listing().encode(), url=LISTING_URL)
    with patch("requests.get", return_value=response) as get:
        result = probe_public_catalogue()
    assert result["success"] is False
    assert f"HTTP {status}" in str(result["error"])
    get.assert_called_once()
    assert get.call_args.kwargs["allow_redirects"] is False


def test_recovery_probe_proves_reachability_not_ingestion_or_source_end() -> None:
    response = SimpleNamespace(status_code=200, content=listing().encode(), url=LISTING_URL)
    with patch("requests.get", return_value=response):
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
_PROCEDURE_HTML = "<ul class=\"tabs\">\n                    <li class=\"tab\"><a class=\"active\" href=\"#main-info\">Общее</a></li>\n                    <li class=\"tab\"><a href=\"#lots\">Лоты (1)</a></li>\n                    <li class=\"tab\"><a href=\"#documents\">Документы (2)</a></li>\n                                                                                </ul><div id=\"main-info\"><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Номер торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            43115–ОАОФ (Открытый аукцион с открытой формой представления предложений о цене)\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Статус торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            <span class=\"competition-status-round competition-status-4\">&nbsp;</span><span class=\"competition-status-text-4\">идет прием заявок</span>\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Начало приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            16.11.2026 10:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Окончание приема заявок\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            25.12.2026 10:00:00\n                    </div>\n    </div><div class=\"row table_row\">\n        <div class=\"col s12 m6 l3 grey-text light\">\n            Дата проведения торгов\n        </div>\n        <div class=\"col s12 m6 l9\">\n                            28.12.2026 10:00:00\n                    </div>\n    </div></div><div id=\"lots\" class=\"col s12 white tab-cnt\">\n                    <a class=\"block-lot\">\n    <div class=\"row\">\n        <div class=\"col s12\">\n            <p>\n                \n                <a target=\"_blank\"\n                   href=\"https://bankrotstvo.electro-torgi.ru/oaof/43115/lots/38942\"\n                   class=\"blue-text\">Нежилое помещение площадью 42,8 м2, кадастровый номер 00:00:000000:1</a>\n\n\n            </p>\n            <p>\n                                            </p>\n        </div>\n        <div class=\"col s12 m6\">\n            <div class=\"light grey-text p5\">\n                Номер лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr><span class=\"normal black-text\">1</span>\n                </nobr>\n            </div>\n            <div class=\"light grey-text p5\">\n                Статус лота:\n                &nbsp;&nbsp;&nbsp;\n                <nobr>\n                    <span class=\"normal active\"><span\n                                class=\"competition-status-round lot-status-3\">&nbsp;</span>Идет прием заявок</span>\n                </nobr>\n            </div>\n\n                        <div class=\"light grey-text p5\">\n\n                \n            </div>\n        </div>\n\n        <div class=\"col s12 m6 right-align\">\n\n                <span class=\"fs36 light inline-block valign-middle\">\n                    3 150 000.<span class=\"kopeyki\">00\n                        <i class=\"mdi mdi-currency-rub\"></i>  </span>\n                </span>\n            &nbsp;&nbsp;&nbsp;\n            <span class=\"inline-block valign-middle\">\n\n                    \n\n                </span>\n\n        </div>\n\n\n    </div>\n    <hr class=\"grey lighten-4\">\n\n</a></div>"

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
