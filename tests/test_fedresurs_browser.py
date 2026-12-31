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
