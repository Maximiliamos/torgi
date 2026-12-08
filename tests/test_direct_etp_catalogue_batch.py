"""Shared offline contract tests for all 20 ETP catalogue profiles.

No live HTTP: source access is checked together by scripts/probe_direct_etps.py.
"""
from __future__ import annotations

from urllib.parse import urlsplit

import pytest

from bankrotai.connectors.registry import direct_etp_catalogue as catalogue_module
from bankrotai.connectors.registry.direct_etp_catalogue import (
    EtpCatalogError, PROFILE_BY_ID, PROFILES, batch_probe,
    parse_catalogue, safe_url,
)



@pytest.fixture(autouse=True)
def allow_synthetic_source_access(monkeypatch):
    monkeypatch.setattr(catalogue_module, "source_access_block_reason", lambda _source: None)

PER_LOT = """
<table><tr><th>№</th><th>Торги</th><th>№ лота</th>
<th>Лот</th><th>Начальная цена</th><th>Организатор</th>
<th>Окончание</th><th>Дата торгов</th><th>Статус</th>
</tr><tr>
<td><a href="/public/auctions/view/222/">0000456</a></td>
<td>Продажа недвижимости</td><td>1</td>
<td><a href="/public/auctions/lots/view/224/">Земельный участок
кадастровый номер 50:05:0010203:1234</a></td>
<td>2 500 000,25</td><td>Организатор</td>
<td>23.12.2026 10:00</td><td>24.12.2026 10:00</td>
<td>Прием заявок</td></tr></table>
"""
MULTI = """
<table>
<tr><td><a href="/bankrot/trade_view.php?trade_nid=1234">71874-ОАОФ</a></td>
<td>Управляющий</td>
<td>Должник Лот № 1 : Земельный участок кадастровый номер 76:12:0000123:456</td>
<td>2 500 000.25</td><td>12.11.2026</td><td>17.12.2026</td><td>Торги объявлены</td></tr>
<tr><td><a href="/bankrot/trade_view.php?trade_nid=1234">71874-ОАОФ</a></td>
<td>Управляющий</td>
<td>Должник Лот № 2 : Автомобиль BMW</td>
<td>450 000.00</td><td>12.11.2026</td><td>17.12.2026</td><td>Торги объявлены</td></tr>
<tr><td><a href="/bankrot/trade_view.php?trade_nid=1234">71874-ОАОФ</a></td>
<td>Управляющий</td>
<td>Должник Лот № 3 : Квартира, кадастровый номер 77:01:0001010:1234</td>
<td>3 274 000.00</td><td>12.11.2026</td><td>17.12.2026</td><td>Торги объявлены</td></tr>
</table>
"""


def test_all_twenty_distinct_first_party_etps_have_canonical_url_and_plan():
    assert len(PROFILES) == 22
    assert len(PROFILE_BY_ID) == 22
    for profile in PROFILES:
        assert urlsplit(profile.catalogue_url).scheme == "https"
        assert urlsplit(profile.catalogue_url).hostname
        assert profile.strategy in {"existing", "table_lots", "trade_rows", "nistp_lot_rows", "links", "research", "alfalot_lots", "verdict_lots", "cdtrf_cards", "rts_grid_cards"}
        assert safe_url(profile, profile.catalogue_url) == profile.catalogue_url


@pytest.mark.parametrize("source", [
    "etpu.ru", "centerr.ru", "utpl.ru", "zakazrf.ru",
])
def test_repeated_public_table_pattern_keeps_trade_lot_and_numeric_price(source):
    rows = parse_catalogue(PROFILE_BY_ID[source], PER_LOT)
    assert len(rows) == 1
    row = rows[0]
    assert row["external_id"] == "0000456:1"
    assert row["listing_price_rub"] == 2500000.25
    assert row["cadastral_number"] == "50:05:0010203:1234"
    assert row["verified_detail"] is False
    assert row["ready_for_ingestion"] is False


def test_alfalot_lot_card_link_is_first_party_and_identity_is_trade_plus_lot():
    html = """
    <table><tr><td>0026026018DS.lot2</td>
    <td><a href="/app/LotCard/page?LotCard.lotEntity=LT%3Ademo123">
    Земельный участок 54:20:030601:2341 – 800 кв.м.</a></td>
    <td>290 000.00 руб. начальная цена</td></tr></table>
    """
    rows = parse_catalogue(PROFILE_BY_ID["alfalot.ru"], html)
    assert len(rows) == 1
    assert rows[0]["external_id"] == "0026026018DS:2"
    assert rows[0]["cadastral_number"] == "54:20:030601:2341"
    assert rows[0]["catalogue_detail_link"].startswith(
        "https://etp.alfalot.ru/app/LotCard/page?"
    )
    assert rows[0]["listing_price_rub"] is None
    assert rows[0]["verified_detail"] is False


def test_verdict_arrest_listing_keeps_separate_lot_identity_and_status_text():
    html = """
    <table><tr><td><a href="/bidding/140008">140008</a></td>
    <td>2</td><td>Должник</td>
    <td><a href="/showTrades?id=140008">Нежилое здание 76:23:0001203:42</a></td>
    <td>4 500 000,00</td><td>Организатор</td>
    <td>01.11.2026</td><td>15.11.2026</td><td>16.11.2026</td>
    <td>Подача заявок</td></tr></table>
    """
    rows = parse_catalogue(PROFILE_BY_ID["vertrades.ru"], html)
    assert len(rows) == 1
    assert rows[0]["external_id"] == "140008:2"
    assert rows[0]["cadastral_number"] == "76:23:0001203:42"
    assert rows[0]["listing_price_rub"] == 4500000.0
    assert rows[0]["source_status_text"] == "Подача заявок"
    assert not rows[0]["ready_for_ingestion"]


def test_cdtrf_catalogue_trade_id_is_not_mistaken_for_verified_lot_id():
    html = """
    <div class="catalog-card">
       <div class="catalog-card__code">Код торгов: 390364</div>
       <a class="catalog-card__name" href="https://torgi.cdtrf.ru/trades/390364">
          Нежилое помещение (гараж)</a>
       <div class="catalog-card__price-val">675 000 ₽</div>
    </div>
    """
    data = parse_catalogue(PROFILE_BY_ID["cdtrf.ru"], html)
    assert data == [{
        "source": "cdtrf.ru", "trade": "390364", "lot": None,
        "external_id": None, "title": "Нежилое помещение (гараж)",
        "catalogue_detail_link": "https://torgi.cdtrf.ru/trades/390364",
        "listing_price_rub": "675000.00",
        "source_status_text": "", "evidence": "cdtrf_catalogue_trade_not_lot",
        "verified_detail": False, "ready_for_ingestion": False,
    }]


def test_trade_table_is_split_by_lot_and_not_registered_as_auction_asset():
    p = PROFILE_BY_ID["nistp.ru"]
    rows = parse_catalogue(p, MULTI)
    assert [x["external_id"] for x in rows] == [
        "71874-ОАОФ:1", "71874-ОАОФ:3",
    ]
    assert [x["listing_price_rub"] for x in rows] == [2500000.25, 3274000.0]
    assert all(x["source_status_text"] == "Торги объявлены" for x in rows)
    assert all(x["ready_for_ingestion"] is False for x in rows)
    assert all(x["catalogue_detail_link"].startswith("https://nistp.ru/") for x in rows)


@pytest.mark.parametrize("bad", [
    "https://example.com/public/auctions/view/222/",
    "http://bankrupt.utpl.ru/public/auctions/view/222/",
    "//evil.example/path",
    "https://user:secret@bankrupt.utpl.ru/public/lots",
    "https://bankrupt.utpl.ru.evil.example/lots",
    "https://bankrupt.utpl.ru:8443/public/lots",
])
def test_cross_host_or_downgraded_links_are_rejected(bad):
    with pytest.raises(EtpCatalogError):
        safe_url(PROFILE_BY_ID["utpl.ru"], bad)


class StubResponse:
    status_code = 200
    headers = {"Content-Type": "text/html; charset=utf-8"}

    def __init__(self, text):
        self.text = text
        self.content = text.encode("utf-8")

    def raise_for_status(self):
        pass


class StubSession:
    def __init__(self):
        self.urls = []

    def get(self, url, *, timeout, headers, allow_redirects):
        assert allow_redirects is False
        self.urls.append(url)
        if url == PROFILE_BY_ID["etpu.ru"].catalogue_url:
            return StubResponse(PER_LOT)
        if url == PROFILE_BY_ID["nistp.ru"].catalogue_url:
            return StubResponse(MULTI)
        raise AssertionError(f"unexpected host {url}")


def test_joint_probe_never_changes_database_or_proves_full_inventory(monkeypatch):
    import bankrotai.connectors.registry.direct_etp_catalogue as etps

    monkeypatch.setattr(etps.time, "sleep", lambda _: None)
    session = StubSession()
    report = batch_probe(
        session=session, ids=("m-ets.ru", "etpu.ru", "nistp.ru", "ausib.ru"),
        delay_seconds=0.5,
    )
    assert report["expected_source_count"] == 22
    assert report["queried_source_count"] == 4
    assert report["source_completeness_proven"] is False
    assert report["can_reconcile_missing_or_archive"] is False
    assert report["can_publish_to_map"] is False
    assert report["database_mutations"] == 0
    assert [x["status"] for x in report["sources"]] == [
        "existing_connector",
        "candidates_unverified",
        "candidates_unverified",
        "needs_public_catalogue_contract",
    ]
    assert session.urls == [
        PROFILE_BY_ID["etpu.ru"].catalogue_url,
        PROFILE_BY_ID["nistp.ru"].catalogue_url,
    ]


@pytest.mark.parametrize("source", ["roseltorg.ru"])
def test_property_sale_sections_require_verified_public_listing_contract(source):
    profile = PROFILE_BY_ID[source]
    assert profile.strategy == "research"
    assert "https://" in profile.catalogue_url
    with pytest.raises(EtpCatalogError):
        parse_catalogue(profile, PER_LOT)


def test_research_profile_does_not_fabricate_available_lots():
    profile = PROFILE_BY_ID["ausib.ru"]
    with pytest.raises(EtpCatalogError):
        parse_catalogue(profile, PER_LOT)


def test_duplicate_or_invalid_source_rejected_before_network():
    session = StubSession()
    with pytest.raises(ValueError):
        batch_probe(session=session, ids=("etpu.ru", "etpu.ru"))
    with pytest.raises(ValueError):
        batch_probe(session=session, ids=("unlisted-etp.ru",))
    assert session.urls == []


def test_nistp_conflicting_duplicate_property_lot_rejected():
    duplicate = """
    <table><tr><td><a href="/bankrot/trade_view.php?trade_nid=502957">72113-ОАОФ</a></td>
    <td>Организатор</td><td>Должник Лот № 4 : Машино-место 77:01:0004002:6614</td>
    <td>3 274 000.00</td><td>11.11.2026</td><td>16.12.2026</td><td>Торги объявлены</td></tr>
    <tr><td><a href="/bankrot/trade_view.php?trade_nid=502957">72113-ОАОФ</a></td>
    <td>Организатор</td><td>Должник Лот № 4 : Машино-место 77:01:0004002:6633</td>
    <td>3 535 000.00</td><td>11.11.2026</td><td>16.12.2026</td><td>Торги объявлены</td></tr>
    </table>
    """
    with pytest.raises(EtpCatalogError, match="conflicting catalogue rows"):
        parse_catalogue(PROFILE_BY_ID["nistp.ru"], duplicate)


def test_nistp_non_property_rows_remain_structural_observations_only():
    from bankrotai.connectors.registry.direct_etp_catalogue import (
        parse_nistp_lot_observations,
    )

    html = """
    <table><tr><td><a href="/bankrot/trade_view.php?trade_nid=498758">71271-ОАОФ</a></td>
    <td>Организатор</td><td>Должник Лот № 4: Автомобиль CHEVROLET NIVA VIN X9L21230090278558</td>
    <td>246 600.00</td><td>19.10.2026</td><td>24.11.2026</td><td>Прием заявок</td></tr></table>
    """
    profile = PROFILE_BY_ID["nistp.ru"]
    assert parse_catalogue(profile, html) == []
    rows = parse_nistp_lot_observations(profile, html)
    assert rows[0]["provider_external_id"] == "nistp.ru:498758:4"
    assert rows[0]["listing_price_rub"] == 246600.0
    assert rows[0]["is_property"] is False


def test_batch_probe_skips_dynamic_access_gate_without_http_request():
    from unittest.mock import Mock

    session = Mock()
    report = batch_probe(
        session=session, ids=("etpu.ru",), limit=5, delay_seconds=1.0,
        access_guard=lambda _source: "circuit_open",
    )
    row = report["sources"][0]
    assert row["status"] == "blocked_access_gate"
    assert row["block_reason"] == "circuit_open"
    assert row["candidates"] == []
    session.get.assert_not_called()
