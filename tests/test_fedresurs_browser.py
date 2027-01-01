from __future__ import annotations

import asyncio
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bankrotai.connectors.registry.fedresurs_browser import BrowserGuardError, FixtureManifest, capture_fixture
from bankrotai.connectors.registry.fedresurs_browser_capture import parse_browser_capture
from bankrotai.connectors.registry.fedresurs_browser_demo import parse_demo_card, parse_demo_listing
from bankrotai.connectors.registry.fedresurs_public import FedresursPublicError

GUID = "806e5ce4-1538-4738-a84f-55166a4297ba"
DEMO = "https://fedresurs-demo.interfax.ru/biddings"
SITE = "https://fedresurs.ru/biddings"
API = "https://fedresurs.ru/backend/biddings"


def test_demo_native_selectors_and_identity():
    html = f'''<label>Только торги, в которых можно принять участие</label>
    <div class="u-card-result__wrapper"><div class="number-wrapper"><div class="number">
    <a class="underlined" href="/biddings/{GUID}">ДемоТорги-1</a></div></div></div>
    <button>Загрузить еще</button>'''
    r = parse_demo_listing(DEMO, html)
    assert r["procedure_guids"] == [GUID] and r["load_more_observed"]
    assert not r["filter_selected_proven"] and not r["catalogue_end_reached"]
    with pytest.raises(FedresursPublicError):
        parse_demo_listing(DEMO, html + html)


def field(name, value):
    return f'<div class="info-item"><span class="info-item-name">{name}</span><span class="info-item-value">{value}</span></div>'


def demo_lot(number):
    return f'''<bidding-lot-card><div class="lot-item-header-name">Лот №{number}</div>
      <div class="lot-item-status-name">Объявлены торги</div>
      <div class="lot-item-classifiers-element">Недвижимость</div>
      <div class="lot-item-tradeobject"><text-expand-block>Нежилое помещение</text-expand-block></div>
      {field("Начальная цена", "125 000,00 ₽")}</bidding-lot-card>'''


def test_demo_card_two_distinct_assets_no_result_date_substitution():
    html = (f'<a href="/biddings/{GUID}/lots">Лоты</a>' + field("Вид торгов", "Публичное предложение")
            + field("Прием заявок", "01.01.2027 09:00 – 10.01.2027 18:00")
            + field("Дата объявления результатов", "12.01.2027 10:00") + demo_lot(1) + demo_lot(2))
    page = parse_demo_card(DEMO + "/" + GUID, html)
    assert [lot.external_id for lot in page.items] == [f"{GUID}:1", f"{GUID}:2"]
    assert all(lot.start_price == 125000 and lot.auction_at is None and lot.current_price is None for lot in page.items)
    assert page.items[0].application_deadline.isoformat() == "2027-01-10T18:00:00"
    assert not page.metadata["catalogue_walk_complete"]
    assert all(lot.source_system == "fedresurs-demo.interfax.ru" for lot in page.items)
    for wrong in (html.replace(f"/biddings/{GUID}/lots", "/biddings/wrong/lots"), html + demo_lot(1)):
        with pytest.raises(FedresursPublicError):
            parse_demo_card(DEMO + "/" + GUID, wrong)
    with pytest.raises(FedresursPublicError):
        parse_demo_card(SITE + "/" + GUID, html)


def response(url, payload):
    return {"url": url, "method": "GET", "resource_type": "XHR", "status": 200, "json": payload}


def documents():
    return [{"url": SITE + "?onlyAvailableToParticipate=true", "status": 200, "html": "<h1>Торги</h1>",
             "responses": [response(API + "?limit=15&offset=0&onlyAvailableToParticipate=true",
                                    {"pageData": [{"guid": GUID}], "found": 1})]},
            {"url": SITE + "/" + GUID, "status": 200, "html": "<h1>Лоты</h1>",
             "responses": [response(API + "/" + GUID, {"type": {"code": "PublicOffer"}, "debtor": {"name": "excluded"}}),
                           response(API + "/" + GUID + "/lots?limit=15&offset=0", {"found": 2,
                               "pageData": [{"number": n, "tradeObject": "Нежилое помещение", "startPrice": 27,
                                             "status": {"code": "ApplicationSessionStarted"}, "private": "excluded"} for n in (1, 2)]})]}]


def test_capture_contract_individual_identity_privacy_and_missing_dates():
    page = parse_browser_capture(documents())
    assert len(page.items) == 2 and page.metadata["capture_terminal_proof"]
    assert all(x.source_system == "fedresurs-browser-candidate" for x in page.items)
    assert page.metadata["unresolved_lots"] == 2 and not page.metadata["catalogue_walk_complete"]
    assert all(x.current_price is None and x.auction_at is None and "excluded" not in str(x.raw_data) for x in page.items)


@pytest.mark.parametrize("failure", ["duplicate", "cap", "missing_lot", "verification", "wrong_route", "offset", "redirect"])
def test_capture_refuses_ambiguous_or_incomplete_evidence(failure):
    docs = documents()
    if failure == "duplicate":
        docs[1]["responses"][1]["json"]["pageData"][1]["number"] = 1
    elif failure == "cap":
        docs[0]["responses"][0]["json"]["found"] = 10_000
    elif failure == "missing_lot":
        docs[1]["responses"][1]["json"]["found"] = 3
    elif failure == "verification":
        docs[0]["html"] = "<h1>Проверка браузера</h1>"
    elif failure == "wrong_route":
        docs[1]["responses"][0]["url"] = API
    elif failure == "offset":
        docs[1]["responses"][1]["url"] = API + "/" + GUID + "/lots?limit=15&offset=1"
    else:
        docs[0]["responses"][0]["status"] = 302
    with pytest.raises(FedresursPublicError):
        parse_browser_capture(docs)


def test_production_and_direct_api_are_rejected_before_browser():
    with pytest.raises(BrowserGuardError):
        FixtureManifest(SITE, ())
    with pytest.raises(BrowserGuardError):
        FixtureManifest("http://127.0.0.1:1234/backend/biddings", ())
    with pytest.raises(BrowserGuardError):
        FixtureManifest("http://127.0.0.1:1234/biddings", ("https://fedresurs.ru/",))


@contextmanager
def local_fixture(mode):
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_GET(self):
            seen.append(self.path)
            if self.path == "/biddings":
                if mode == "verification":
                    body = b"<h1>Checking your browser</h1>"
                else:
                    body = b'''<link rel="icon" href="data:,"><h1>Fixture</h1><script>
                    fetch('/data').then(x=>x.json()).then(x=>document.body.append(x.message));</script>'''
                status = 200
            elif self.path == "/data":
                if mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "/forbidden")
                    self.end_headers()
                    return
                status = int(mode) if mode in {"429", "403"} else 200
                body = json.dumps({"message": "Fixture received"}).encode()
            else:
                status, body = 200, b"forbidden"
            self.send_response(status)
            self.send_header("Content-Type", "text/html" if self.path == "/biddings" else "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _chromium_channel():
    from pathlib import Path
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        if Path(playwright.chromium.executable_path).exists():
            return None
    if Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe").exists():
        return "chrome"
    pytest.skip("Local Chromium not installed")


@pytest.mark.parametrize("mode", ["ok", "redirect", "429", "403", "verification"])
def test_real_loopback_chromium(mode):
    channel = _chromium_channel()
    with local_fixture(mode) as (origin, seen):
        manifest = FixtureManifest(origin + "/biddings", (origin + "/data",))
        if mode == "ok":
            result = asyncio.run(capture_fixture(manifest, channel=channel))
            assert result["fixture_only"] and "Fixture received" in result["html"]
            assert result["responses"][0]["json"] == {"message": "Fixture received"}
        else:
            with pytest.raises(BrowserGuardError):
                asyncio.run(capture_fixture(manifest, channel=channel))
        assert "/forbidden" not in seen
        if mode == "verification":
            assert seen == ["/biddings"]




def test_cli_capture_reports_candidate_counts_without_sensitive_fields(tmp_path, monkeypatch, capsys):
    from bankrotai.connectors.registry.fedresurs_browser import main
    path = tmp_path / "capture.json"
    path.write_text(json.dumps(documents(), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["fedresurs_browser", "--capture", str(path)])
    assert main() == 0
    output = capsys.readouterr().out
    summary = json.loads(output)
    assert summary["observed_lots"] == 2 and summary["candidate_only"]
    assert not summary["writes"] and not summary["production_enabled"]
    assert "excluded" not in output and GUID not in output


PROD_GUID = "e53ccbfb-3f62-427a-b496-6698d1940a00"
PROD_NUMBER = "5614366-1"


def production_listing():
    # Minimized synthetic reconstruction of the coordinator-observed selectors
    # and exact public procedure identity. Not a full source-page capture.
    return f'''<title>Торги – Федресурс</title><label>Только торги, в которых можно принять участие</label>
    <div class="u-card-result__wrapper"><div class="number-wrapper"><div class="number">
    <a class="underlined" href="/biddings/{PROD_GUID}">{PROD_NUMBER}</a></div></div></div>
    <button>Загрузить еще</button>'''


def production_card():
    # Exact observed price/date/type shape; no real asset description or PII.
    return (f'<title>{PROD_NUMBER} – Федресурс</title>' + field("Вид торгов", "Публичное предложение")
            + field("Прием заявок", "11.01.2027 11:00 — 08.02.2027 11:00")
            + field("Период торгов", "11.01.2027 11:00 — 08.02.2027 11:00")
            + field("Форма подачи заявок о цене", "Открытая")
            + demo_lot(1).replace("125 000,00 ₽", "254160.00 ₽"))


def test_native_production_public_offer_identity_and_exact_fields_no_terminal_claim():
    from bankrotai.connectors.registry.fedresurs_browser_production import parse_production_card, parse_production_listing
    listing = parse_production_listing(SITE, production_listing())
    assert listing["procedures"] == {PROD_GUID: PROD_NUMBER}
    assert listing["load_more_observed"] and not listing["filter_selected_proven"]
    page = parse_production_card(listing_url=SITE, listing_html=production_listing(),
                                 card_url=SITE + "/" + PROD_GUID, card_html=production_card())
    lot = page.items[0]
    assert lot.external_id == PROD_GUID + ":1" and lot.procedure_number == PROD_NUMBER
    assert lot.source_system == "fedresurs-browser-candidate" and lot.lot_url == SITE + "/" + PROD_GUID
    assert lot.application_start_at.isoformat() == "2027-01-11T11:00:00"
    assert lot.application_deadline.isoformat() == "2027-02-08T11:00:00"
    assert lot.start_price == 254160 and lot.current_price is None and lot.auction_at is None
    assert lot.auction_status == "scheduled" and lot.auction_type == "PublicOffer"
    assert lot.raw_data["browser_field_provenance"]["trade_period"]["endDate"] == "2027-02-08T11:00:00"
    assert page.metadata["procedure_identity_corroborated"]
    assert not page.metadata["native_lot_total_proven"] and not page.metadata["catalogue_walk_complete"]
    assert not page.metadata["filter_selected_proven"] and not page.metadata["complete_source_inventory"]


@pytest.mark.parametrize("failure", ["closed_filter", "wrong_guid", "wrong_number", "conflict_date", "conflict_price", "wrong_lots_link"])
def test_native_production_candidate_refuses_closed_scope_identity_and_conflicting_fields(failure):
    from bankrotai.connectors.registry.fedresurs_browser_production import parse_production_card
    listing_url, card_url, html = SITE, SITE + "/" + PROD_GUID, production_card()
    if failure == "closed_filter":
        listing_url += "?onlyAvailableToParticipate=false"
    elif failure == "wrong_guid":
        card_url = SITE + "/" + GUID
    elif failure == "wrong_number":
        html = html.replace(PROD_NUMBER, "123-1")
    elif failure == "conflict_date":
        html += field("Прием заявок", "01.01.2027 09:00 — 10.01.2027 18:00")
    elif failure == "conflict_price":
        html = html.replace("</bidding-lot-card>", field("Начальная цена", "999 ₽") + "</bidding-lot-card>")
    else:
        html += f'<a href="/biddings/{GUID}/lots">Лоты</a>'
    with pytest.raises(FedresursPublicError):
        parse_production_card(listing_url=listing_url, listing_html=production_listing(), card_url=card_url, card_html=html)


def test_native_production_cli_verifies_saved_pair_without_network(tmp_path, monkeypatch, capsys):
    from bankrotai.connectors.registry.fedresurs_browser import main
    listing, card = tmp_path / "listing.html", tmp_path / "card.html"
    listing.write_text(production_listing(), encoding="utf-8")
    card.write_text(production_card(), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["browser", "--production-card", str(card), "--listing-file", str(listing),
                                     "--listing-url", SITE, "--card-url", SITE + "/" + PROD_GUID])
    assert main() == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["observed_individual_lots"] == 1 and summary["procedure_identity_corroborated"]
    assert not summary["production_enabled"] and not summary["writes"] and not summary["catalogue_end_reached"]


def test_registry_explicit_browser_candidate_is_no_network_and_no_ingestion(monkeypatch):
    from bankrotai.connectors.registry import connector_registry
    from bankrotai.connectors.registry.fedresurs_browser_adapter import FedresursBrowserCandidateConnector
    from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector, FedresursBiddingsFilters

    def unexpected(*args, **kwargs):
        pytest.fail("Candidate attempted an underlying JSON request or browser launch")

    monkeypatch.setattr(FedresursBiddingsConnector, "_request", unexpected)
    monkeypatch.setattr("playwright.async_api.async_playwright", unexpected)
    monkeypatch.delenv("FEDRESURS_TRANSPORT", raising=False)
    assert isinstance(connector_registry.create("fedresurs.ru"), FedresursBiddingsConnector)
    monkeypatch.setenv("FEDRESURS_TRANSPORT", "browser_candidate")
    connector = connector_registry.create("fedresurs.ru")
    assert isinstance(connector, FedresursBrowserCandidateConnector)
    assert not connector.safe_for_reconciliation
    for cursor in (None, "15:0:-"):
        with pytest.raises(FedresursPublicError, match="production browser not certified"):
            asyncio.run(connector.search(FedresursBiddingsFilters(), cursor))
    with pytest.raises(FedresursPublicError, match="production browser not certified"):
        asyncio.run(connector.fetch_lot(PROD_GUID + ":1"))
    health = asyncio.run(connector.healthcheck())
    assert not health.metadata["production_enabled"] and not health.metadata["network_access"]
    monkeypatch.setenv("FEDRESURS_TRANSPORT", "browser")
    with pytest.raises(FedresursPublicError, match="Unknown Fedresurs transport"):
        connector_registry.create("fedresurs.ru")


def test_browser_candidate_reconciles_observed_cards_but_not_terminal_scope():
    from bankrotai.connectors.registry.fedresurs_browser_adapter import FedresursBrowserCandidateConnector

    connector = FedresursBrowserCandidateConnector()
    url = SITE + "/" + PROD_GUID
    page = connector.inspect_saved_dom(listing_url=SITE, listing_html=production_listing(), cards={url: production_card()})
    assert len(page.items) == 1 and page.items[0].external_id == PROD_GUID + ":1"
    assert page.items[0].source_system == "fedresurs-browser-candidate"
    assert page.metadata["observed_cards_reconciled"]
    for flag in ("production_enabled", "filter_selected_proven", "native_lot_total_proven",
                 "catalogue_end_reached", "catalogue_walk_complete", "complete_source_inventory", "archival_enabled"):
        assert page.metadata[flag] is False
    for cards in ({}, {url: production_card(), SITE + "/" + GUID: production_card()}):
        with pytest.raises(FedresursPublicError, match="procedure-card set"):
            connector.inspect_saved_dom(listing_url=SITE, listing_html=production_listing(), cards=cards)


def test_explicit_browser_candidate_also_stops_direct_legacy_json_call(monkeypatch):
    from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector

    class NeverNetwork:
        def get(self, *args, **kwargs):
            pytest.fail("Direct legacy caller must not perform JSON request in browser candidate mode")

    monkeypatch.setenv("FEDRESURS_TRANSPORT", "browser_candidate")
    connector = FedresursBiddingsConnector(session=NeverNetwork())
    with pytest.raises(FedresursPublicError, match="JSON request stopped"):
        connector._request("biddings")

@pytest.mark.parametrize("number,label,expected", [
    ("960000227737", "Открыт прием заявок", "active"),
    ("ПП-41432", "Объявлены торги", "scheduled"),
])
def test_old_public_offers_keep_conflicting_status_for_review(number, label, expected):
    from bankrotai.connectors.registry.fedresurs_browser_production import parse_production_card
    html = production_card().replace(PROD_NUMBER, number).replace("Объявлены торги", label).replace("2027", "2022")
    page = parse_production_card(listing_url=SITE, listing_html=production_listing().replace(PROD_NUMBER, number),
                                 card_url=SITE + "/" + PROD_GUID, card_html=html)
    lot = page.items[0]
    assert lot.auction_status == "unknown"
    assert lot.raw_data["reported_auction_status"] == expected
    assert lot.auction_at is None and lot.procedure_number == number


def test_known_procedure_checks_identity_and_price():
    from bankrotai.connectors.registry.fedresurs_browser_production import parse_known_card
    url = SITE + "/" + PROD_GUID
    html = production_card().replace(PROD_NUMBER, "ПП-41432").replace("254160.00 ₽", "360 000,00 ₽")
    assert parse_known_card(url, html, PROD_GUID, "ПП-41432").items[0].start_price == 360000
    for guid, number in [(GUID, "ПП-41432"), (PROD_GUID, "960000227737"), (PROD_GUID, "")]:
        with pytest.raises(FedresursPublicError):
            parse_known_card(url, html, guid, number)
