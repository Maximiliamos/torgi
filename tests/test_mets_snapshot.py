"""Offline-only checks for exact operator-provided M-ETS HTML."""
from __future__ import annotations

from functools import partial
from pathlib import Path
import runpy

import pytest

from bankrotai.connectors.registry.mets_public import _read_bounded_detail_html


MODULE = Path(__file__).resolve().parents[1] / "scripts" / "verify_mets_snapshot.py"
EXPECTED = "215028-134"


def card(*, start="01.11.2026 00:00", deadline="20.11.2026 11:00",
         auction="21.11.2026 12:00", sale_form="Открытый аукцион"):
    # Synthetic timing: the actual missing Home lot has not supplied HTML.
    summary = (
        '<div class="generalview-container"><div class="lot-container">'
        '<meta itemprop="sku" content="215028-МЭТС-134">'
        '<h2 class="lot-title">Земельный участок, Ярославская область</h2>'
        '<div class="lot-cost-item"><div class="title">Текущая цена</div><div class="value">112 000 ₽</div></div>'
        '<div class="lot-cost-item status"><div class="lot-status-name">'
        'Торги в стадии приема заявок</div></div></div></div>'
    )
    timeline = "".join(
        f'<div class="lot-info-item"><div class="title">{label}</div><div class="value">{value}</div></div>'
        for label, value in (
            ("Форма проведения торгов и подачи предложений", sale_form),
            ("Начало предоставления заявок на участие", start),
            ("Окончание предоставления заявок на участие", deadline),
            ("Дата и время проведения торгов", auction),
        ) if value
    )
    return f'<div class="competitions-block">{summary}<div class="lot-info-block info-type_3">{timeline}</div></div>'


@pytest.fixture
def inspect():
    return runpy.run_path(str(MODULE))["inspect_snapshot"]


def test_saved_card_has_only_exact_clocks_and_cannot_certify_freshness(inspect):
    result = inspect(card().encode(), f"m-ets.ru:{EXPECTED}")
    assert result["external_id"] == EXPECTED
    assert result["clocks_as_saved"] == {
        "application_start_at": "2026-11-01T00:00:00+03:00",
        "application_deadline": "2026-11-20T11:00:00+03:00",
        "auction_at": "2026-11-21T12:00:00+03:00",
    }
    assert result["timing_observation"] == "clock_observed"
    assert result["source_requests"] == result["database_writes"] == 0
    assert result["freshness_verified"] is False
    assert len(result["sha256"]) == 64


@pytest.mark.parametrize("html", [
    card().replace("215028-МЭТС-134", "215028-МЭТС-135"),
    "<noindex>" + card() + "</noindex>",
    card() + card(),
    'Отказ в доступе <meta itemprop="sku" content="215028-МЭТС-134">',
])
def test_wrong_duplicate_recommended_and_unscoped_cards_are_rejected(inspect, html):
    with pytest.raises(ValueError, match="unique exact"):
        inspect(html.encode(), EXPECTED)


def test_date_only_does_not_invent_clock_or_claim_publisher_absence(inspect):
    result = inspect(card(start="01.11.2026", deadline="", auction="").encode(), EXPECTED)
    assert result["clocks_as_saved"] == {}
    assert result["timing_observation"] == "no_clock_extracted"
    assert result["auction_at_not_applicable"] is False


def test_public_offer_not_applicable_and_bounded_stream_retains_explicit_dates(inspect, monkeypatch):
    monkeypatch.setitem(inspect.__globals__, "_read_bounded_detail_html",
                        partial(_read_bounded_detail_html, limit=2200))
    captured = ("x" * 3000 + card(auction="", sale_form="Публичное предложение") + "x" * 3000).encode()
    result = inspect(captured, EXPECTED)
    assert result["auction_at_not_applicable"] is True
    assert set(result["clocks_as_saved"]) == {"application_start_at", "application_deadline"}


def test_cli_reads_only_the_requested_saved_file(tmp_path):
    import json
    import os
    import subprocess
    import sys

    file = tmp_path / "saved-card.htm"
    contents = card().encode()
    file.write_bytes(contents)
    env = {**os.environ, "PYTHONPATH": str(MODULE.parents[1] / "src"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run(
        [sys.executable, str(MODULE), str(file), "--expected-id", EXPECTED],
        env=env, text=True, capture_output=True, check=True,
    )
    receipt = json.loads(result.stdout)
    assert receipt["external_id"] == EXPECTED and receipt["source_requests"] == 0
    assert receipt["database_writes"] == 0 and file.read_bytes() == contents


def test_mets_own_price_popup_is_only_application_start():
    from bankrotai.connectors.registry.mets_public import parse_mets_lot

    html = card(start=None, auction=None, sale_form="Аукцион на повышение «Своя цена»")
    popup = """<script>async function timeBid(){
      await aAlert("<div class='title'>Начало приема заявок:</div>" +
      "<div class='value'>10.11.2026 14:00</div>");
    }</script>"""
    lot = parse_mets_lot(html + popup, "https://m-ets.ru/215028-134")
    assert lot.application_start_at.isoformat() == "2026-11-10T14:00:00"
    assert lot.auction_at is None
    assert parse_mets_lot(html + popup * 2, "https://m-ets.ru/215028-134").application_start_at is None


def test_mets_price_table_is_not_a_bidding_clock():
    from bankrotai.connectors.registry.mets_public import parse_mets_lot

    html = card(start=None, auction=None, deadline=None, sale_form="Аукцион «Своя цена»")
    table = """<div class="lot-info-item price-table-item">
        <div class="title">График снижения цены</div><table><tr class="price__tables">
        <td>1</td><td><span class="longdate">01.11.2026 10:00</span></td>
        <td><span class="longdate">05.11.2026 10:00</span></td><td>100 000</td>
        </tr></table></div>"""
    lot = parse_mets_lot(html.replace("</div>", table + "</div>", 1), "https://m-ets.ru/215028-134")
    assert lot.raw_data["price_periods"][0]["end"] == "2026-11-05T10:00:00"
    assert lot.auction_at is lot.application_deadline is lot.application_start_at is None
    marker = '<div class="lot-cost-item status">'
    summary = ('<div class="lot-cost-item date"><div class="title">Окончание приема заявок на периоде:</div>'
               '<div class="value">05.11.2026 10:00</div></div>')
    popup = """<script>function timeBid(){
      alert("<div class='title'>Начало приема заявок:</div>" +
      "<div class='value'>01.11.2026 10:00</div>");
    }</script>"""
    page = html.replace("</div>", table + "</div>", 1).replace(marker, summary + marker) + popup
    lot = parse_mets_lot(page, "https://m-ets.ru/215028-134")
    assert lot.application_start_at.isoformat() == "2026-11-01T10:00:00"
    assert lot.application_deadline is lot.auction_at is None
    mismatch = page.replace(popup, popup.replace("01.11.", "02.11."))
    assert parse_mets_lot(mismatch, "https://m-ets.ru/215028-134").application_start_at is None
