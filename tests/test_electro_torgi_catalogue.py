"""Redacted structural fixtures derived from the Electro public catalogue capture."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bankrotai.connectors.etp_sources import PROFILES
from bankrotai.connectors.etp_sources.electro_torgi import (
    BASE, LISTING_URL, ElectroCatalogueError, parse_catalogue_page, probe_public_catalogue,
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
