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
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, fixture("otpp").replace("<td>27.01.2027", "<td>26.01.2027"), "otpp")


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
