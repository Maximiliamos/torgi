import asyncio
from types import SimpleNamespace

import pytest

from bankrotai.connectors.etp_sources.common import SourceSchemaError
from bankrotai.connectors.registry import connector_registry


def fixture(kind="oaof"):
    url = f"https://etp-profit.ru/{kind}/24154/lots/42387"
    fields = {
        "Наименование лота": "Земельный участок 26:02:130409:269",
        "Тип имущества": "Земельные участки",
        "Начальная цена продажи имущества": "222 750.00 руб.",
        "Начало приема заявок": "14.12.2026 14:00:00",
        "Окончание приема заявок": "27.01.2027 14:00:00",
        "Статус торгов по лоту": "объявлен",
        "Прием ценовых предложений": "28.01.2027 14:00:00",
        "Подведение итогов": "28.01.2027 15:00:00",
    }
    html = f'<link rel="canonical" href="{url}">(МСК) Соседний лот 11:11:123456:11'
    for key, value in fields.items():
        html += f'<div class="table_row"><div>{key}</div><div>{value}</div></div>'
    if kind == "otpp":
        html += """<table><tr><th>№</th><th>Начало периода</th><th>Окончание периода</th>
        <th>Цена на периоде, руб.</th><th>Размер задатка, руб.</th></tr>
        <tr><td>1</td><td>14.12.2026 14:00:00</td><td>27.01.2027 14:00:00</td>
        <td>222 750.00</td><td>10 000.00</td></tr></table>"""
    return html


def fetch(monkeypatch, html, kind="oaof"):
    c = connector_registry.create("etp-profit.ru")
    monkeypatch.setattr(c, "_read_request", lambda *a, **k: SimpleNamespace(content=html.encode()))
    return asyncio.run(c.fetch_lot(f"etp-profit.ru:{kind}-24154-42387"))


def test_profit_exact_lot_and_bidding_not_results(monkeypatch):
    item = fetch(monkeypatch, fixture())
    assert item.category == "land"
    assert item.cadastral_number == "26:02:130409:269"
    assert item.start_price == 222750
    assert item.application_start_at.isoformat() == "2026-12-14T14:00:00"
    assert item.application_deadline.isoformat() == "2027-01-27T14:00:00"
    assert item.auction_at.isoformat() == "2027-01-28T14:00:00"


def test_offer_has_moscow_period_and_no_guessed_clock(monkeypatch):
    item = fetch(monkeypatch, fixture("otpp"), "otpp")
    assert item.auction_at is None
    assert item.public_offer_schedule[0]["ends_at"] == "2027-01-27T14:00:00+03:00"
    assert item.public_offer_schedule[0]["price"] == 222750


@pytest.mark.parametrize("old,new", [
    ("42387", "42388"), ("(МСК)", ""), ("14.12.2026", "14.12.2027"),
    ("Прием ценовых предложений", "Итоги"), ("объявлен", "неизвестно"),
])
def test_profit_rejects_unproven_facts(monkeypatch, old, new):
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, fixture().replace(old, new))


def test_profit_never_expires_on_incomplete_schedule(monkeypatch):
    item = fetch(monkeypatch, fixture("otpp").replace("<td>27.01.2027", "<td>26.01.2027"), "otpp")
    assert item.raw_data["schedule_issue"] == "Missing or incomplete Profit schedule"
    assert item.public_offer_schedule is None and item.current_price is None
    assert item.application_deadline.isoformat() == "2027-01-27T14:00:00"


def test_invalid_period_does_not_destroy_exact_offer_dates_or_authorize_price(monkeypatch):
    item = fetch(monkeypatch, fixture("otpp").replace("<td>27.01.2027", "<td>28.01.2027"), "otpp")
    assert item.raw_data["schedule_issue"] == "Invalid Profit period boundaries"
    assert item.public_offer_schedule is item.next_interval_price is item.current_price is None
    assert item.application_deadline.isoformat() == "2027-01-27T14:00:00"


def test_contradictory_auction_time_only_omitted_for_verified_closed_card(monkeypatch):
    html = fixture().replace("28.01.2027", "12.12.2026")
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, html)
    item = fetch(monkeypatch, html.replace("объявлен", "торги завершены"))
    assert item.auction_status == "closed" and item.auction_at is None
    assert item.raw_data["auction_time_conflict"] and item.application_deadline


def test_overlap_preserves_explicit_application_window_without_price_projection(monkeypatch):
    html = fixture("otpp").replace("<td>27.01.2027 14:00:00</td>",
        "<td>19.01.2027 09:02:30</td><td>222 750.00</td><td>10 000.00</td></tr>"
        "<tr><td>2</td><td>19.01.2027 09:00:00</td><td>27.01.2027 14:00:00</td>")
    item = fetch(monkeypatch, html, "otpp")
    assert item.raw_data["schedule_overlap"]
    assert not item.public_offer_schedule and item.current_price is None
    assert item.application_deadline.isoformat() == "2027-01-27T14:00:00"


@pytest.mark.parametrize("internal_gap", [False, True])
def test_gap_preserves_verified_window_without_showing_unproven_schedule(monkeypatch, internal_gap):
    html = fixture("otpp")
    if internal_gap:
        html = html.replace(
            "<td>27.01.2027 14:00:00</td>",
            "<td>19.01.2027 09:00:00</td><td>222 750.00</td><td>10 000.00</td></tr>"
            "<tr><td>2</td><td>20.01.2027 09:00:00</td><td>27.01.2027 14:00:00</td>",
        )
    else:
        html = html.replace("<td>14.12.2026 14:00:00</td>", "<td>22.12.2026 14:00:00</td>")
    item = fetch(monkeypatch, html, "otpp")
    assert item.raw_data["schedule_gap"]
    assert not item.raw_data["schedule_overlap"]
    assert item.application_start_at.isoformat() == "2026-12-14T14:00:00"
    assert item.application_deadline.isoformat() == "2027-01-27T14:00:00"
    assert item.public_offer_schedule is None
    assert item.current_price is None
    assert item.next_interval_price is None


def test_multi_asset_card_does_not_nominate_first_cadastre(monkeypatch):
    html = fixture().replace("26:02:130409:269", "26:02:130409:269; 26:02:130409:270")
    item = fetch(monkeypatch, html)
    assert item.cadastral_number is None
    assert item.raw_data["cadastral_numbers"] == ["26:02:130409:269", "26:02:130409:270"]


@pytest.mark.parametrize("kind,label,status", [
    ("oaof", "торги по лоту отменены", "closed"),
    ("oaof", "прием заявок окончен", "scheduled"),
    ("otpp", "ожидание начала следующего шага", "scheduled"),
])
def test_profit_explicit_stage_keeps_exact_status(monkeypatch, kind, label, status):
    html = fixture(kind).replace("объявлен", label).replace("2027", "2099")
    item = fetch(monkeypatch, html, kind)
    assert item.auction_status == status and item.raw_data["source_status"] == label
    if status == "scheduled":
        with pytest.raises(SourceSchemaError):
            fetch(monkeypatch, html.replace("2099", "2017").replace("2026", "2016"), kind)


@pytest.mark.parametrize("page", [1, 2, 50])
def test_profit_requests_only_application_acceptance(monkeypatch, page):
    c = connector_registry.create("etp-profit.ru")

    def read(method, url, **kwargs):
        assert method == "get"
        suffix = "" if page == 1 else f"&page={page}"
        assert url == "https://etp-profit.ru/lots?status_id=3" + suffix
        html = '<select name="status_id"><option selected value="3">Идёт приём заявок</option></select>'
        return SimpleNamespace(content=html.encode())

    monkeypatch.setattr(c, "_read_request", read)
    c._request(page)


@pytest.mark.parametrize("option", [
    "",
    '<option selected value="">Статус торгов</option>',
    '<option selected value="3">Торги завершены</option>',
])
def test_profit_fails_closed_on_filter_reset(monkeypatch, option):
    c = connector_registry.create("etp-profit.ru")
    html = f'<select name="status_id">{option}</select>'
    monkeypatch.setattr(c, "_read_request", lambda *a, **k: SimpleNamespace(content=html.encode()))
    with pytest.raises(SourceSchemaError, match="acceptance filter"):
        asyncio.run(c.search({}, "2"))


def test_profit_terminal_requires_disabled_next():
    from bankrotai.connectors.etp_sources.pagination import page_evidence

    nav = ('<ul class="pagination"><li class="page-item active blue"><a>4</a></li>'
           '<li class="page-item disabled"><a>»</a></li></ul>')
    assert page_evidence("etp-profit.ru", nav, 4, None, None, 15) == "terminal"
    assert page_evidence("etp-profit.ru", nav.replace("disabled", ""), 4, None, None, 15) == "unknown"
    previous = '<li class="page-item"><a href="?page=3">3</a></li>'
    with_previous = nav.replace('<li class="page-item active', previous + '<li class="page-item active')
    assert page_evidence("etp-profit.ru", with_previous, 4, None, None, 15) == "terminal"
    truncated = with_previous.replace('<li class="page-item disabled"><a>»</a></li>', '')
    assert page_evidence("etp-profit.ru", truncated, 4, None, None, 15) == "unknown"


def test_profit_registered_connector_keeps_truncated_pager_unproven(monkeypatch):
    c = connector_registry.create("etp-profit.ru")
    html = ('<select name="status_id"><option selected value="3">Идёт приём заявок</option></select>'
            '<a href="/oaof/24154/lots/42387">Нежилое помещение</a>'
            '<ul class="pagination"><li class="page-item"><a href="?page=3">3</a></li>'
            '<li class="page-item active"><a>4</a></li></ul>')
    monkeypatch.setattr(c, "_read_request", lambda *a, **k: SimpleNamespace(
        content=html.encode(), url="https://etp-profit.ru/lots?status_id=3&page=4"))
    page = asyncio.run(c.search({}, "4"))
    assert len(page.items) == 1 and page.next_cursor is None
    assert page.metadata["catalogue_pagination"] == "unknown"


def test_profit_no_links_is_not_a_terminal_page_even_with_selected_filter(monkeypatch):
    c = connector_registry.create("etp-profit.ru")
    html = ('<select name="status_id"><option selected value="3">Идёт приём заявок</option></select>'
            '<ul class="pagination"><li class="page-item active"><a>1134</a></li>'
            '<li class="page-item disabled"><a>»</a></li></ul>')
    monkeypatch.setattr(c, "_read_request", lambda *a, **k: SimpleNamespace(
        content=html.encode(), url="https://etp-profit.ru/lots?status_id=3&page=1134"))
    with pytest.raises(SourceSchemaError, match="no lot links matched the verified listing schema"):
        asyncio.run(c.search({}, "1134"))


@pytest.mark.parametrize("value", ["BID_SUBMISSION", "any"])
def test_profit_legacy_trade_filter(value):
    from bankrotai.connectors.registry.direct_etp_catalogue import PROFILE_BY_ID, EtpCatalogError, fetch_catalogue

    def get(url, **kwargs):
        assert url.startswith("https://old.etp-profit.ru/etp/trade/list.html?")
        assert "processStatus=BID_SUBMISSION" in url
        text = f'<select name="processStatus"><option selected value="{value}">Status</option></select>'
        return SimpleNamespace(status_code=200, headers={"Content-Type": "text/html"},
                               raise_for_status=lambda: None, text=text, content=text.encode())

    profile = PROFILE_BY_ID["etp-profit.ru"]
    session = SimpleNamespace(get=get)
    if value == "any":
        with pytest.raises(EtpCatalogError, match="acceptance filter"):
            fetch_catalogue(profile, session=session)
    else:
        assert "BID_SUBMISSION" in fetch_catalogue(profile, session=session)
