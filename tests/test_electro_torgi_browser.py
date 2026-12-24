"""Offline tests for the ordinary SSR browser transport; no provider requests."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from bankrotai.connectors.etp_sources.common import SourceAccessError
from bankrotai.connectors.etp_sources.electro_torgi import LISTING_URL
from bankrotai.connectors.etp_sources import electro_torgi_browser as module
from electro_torgi_fakes import offline_redis


class FakePage:
    def __init__(self, documents):
        self.documents = documents
        self.main_frame = object()
        self.main_frame_id = 'main-frame'
        self.cdp_routes = {}
        self.route_handler = None
        self.response_handler = None
        self.url = ""
        self.calls = []
        self.robots_calls = []
        self.routes = []
        self.content_calls = 0
        self.close = Mock()

    def route(self, pattern, handler):
        assert pattern == "**/*"
        self.route_handler = handler

    def on(self, name, handler):
        assert name == "response"
        self.response_handler = handler

    def attempt(self, url, *, method="GET", navigation=True, frame=None, redirected_from=None):
        request = SimpleNamespace(
            url=url, method=method, is_navigation_request=lambda: navigation,
            frame=self.main_frame if frame is None else frame, redirected_from=redirected_from,
        )
        route = SimpleNamespace(request=request, continue_=Mock(), abort=Mock())
        request_id = str(len(self.routes))
        self.cdp_routes[request_id] = route
        event = {"request": {"url": url, "method": method}, "requestId": request_id,
                 "resourceType": "Document" if navigation else "Image",
                 "frameId": self.main_frame_id if request.frame is self.main_frame else "other-frame"}
        if redirected_from is not None:
            event["redirectedRequestId"] = "previous"
        self.route_handler(event)
        self.routes.append(route)
        return route

    def goto(self, url, **kwargs):
        assert kwargs["wait_until"] == "domcontentloaded"
        assert 0 < kwargs["timeout"] <= 25_000
        if url == module.ROBOTS_URL:
            self.robots_calls.append(url)
            status, body, *extra = self.documents.get(url, (200, 'User-agent: *\nDisallow:', {'content-type': 'text/plain'}))
        else:
            self.calls.append(url)
            status, body, *extra = self.documents[url]
        initial = self.attempt(url)
        initial.continue_.assert_called_once()
        response = SimpleNamespace(status=status, url=url, request=initial.request,
                                   headers=extra[0] if extra else {}, body=lambda: body.encode())
        self.response_handler(response)
        # Try non-document resources, another top-level request and redirect.
        # All would be refused even if a hostile page tried to navigate.
        self.attempt(url + "/image", navigation=False).abort.assert_called_once()
        self.attempt(url).abort.assert_called_once()
        self.attempt("https://elsewhere.test/", redirected_from=initial.request).abort.assert_called_once()
        self.url = url
        return response

    def content(self):
        self.content_calls += 1
        return self.documents[self.url][1]


@contextmanager
def mock_browser(documents):
    page = FakePage(documents)
    context = Mock()
    context.new_page.return_value = page
    cdp = Mock()
    def cdp_send(method, params=None):
        if method == "Page.getFrameTree":
            return {"frameTree":{"frame":{"id": page.main_frame_id}}}
        if method == "Fetch.enable":
            assert params == {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]}
        elif method == "Fetch.continueRequest":
            page.cdp_routes[params["requestId"]].continue_()
        elif method == "Fetch.failRequest":
            page.cdp_routes[params["requestId"]].abort()
        else:
            raise AssertionError(method)
    cdp.send.side_effect = cdp_send
    def cdp_on(name, handler):
        assert name == "Fetch.requestPaused"
        page.route_handler = handler
    cdp.on.side_effect = cdp_on
    context.new_cdp_session.return_value = cdp
    browser = Mock()
    browser.new_context.return_value = context
    playwright = Mock()
    playwright.chromium.launch.return_value = browser

    @contextmanager
    def manager():
        yield playwright

    with patch("playwright.sync_api.sync_playwright", side_effect=manager):
        yield page, context, browser, playwright


def configure_browser_test(monkeypatch, offline_redis):
    monkeypatch.setenv(module.MODE_ENV, "browser")
    monkeypatch.setenv(module.BROWSER_APPROVAL_ENV, "2026-01-01T00:00:00Z")
    monkeypatch.setattr(module, "require_source_access", Mock())
    monkeypatch.setattr("bankrotai.services.electro_torgi_request_budget.shared_gap_seconds", lambda: 0.0)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: offline_redis.now))
    monkeypatch.setenv("ELECTRO_TORGI_PROJECT_CONTACT", "collector@example.test")
    monkeypatch.setattr("bankrotai.services.electro_torgi_durable_quota.reserve_request", Mock())
    monkeypatch.setattr("bankrotai.services.electro_torgi_durable_quota.finish_request", Mock())


@pytest.fixture(autouse=True)
def browser_env(monkeypatch, offline_redis):
    configure_browser_test(monkeypatch, offline_redis)


def test_one_exact_navigation_no_scripts_and_resource_cleanup():
    with mock_browser({LISTING_URL: (200, "<html><body>Активный каталог</body></html>")}) as (page, context, browser, playwright):
        with module.ElectroBrowserTransport() as reader:
            value = reader.read(LISTING_URL)
        assert value.url == LISTING_URL and value.status_code == 200
        assert value.content.decode() == "<html><body>Активный каталог</body></html>"
        assert page.calls == [LISTING_URL]
        assert page.robots_calls == [module.ROBOTS_URL]
        assert page.content_calls == 1
        playwright.chromium.launch.assert_called_once_with(headless=True, timeout=25_000)
        browser.new_context.assert_called_once_with(
            java_script_enabled=False, service_workers="block", accept_downloads=False,
            user_agent="BankrotAI/1.0 (+mailto:collector@example.test)",
        )
        page.close.assert_called_once()
        context.close.assert_called_once()
        browser.close.assert_called_once()


@pytest.mark.parametrize("status", [403, 429])
def test_initial_refusal_never_reads_dom_and_never_retries(status):
    with mock_browser({LISTING_URL: (status, "<html>Проверка браузера…</html>")}) as (page, context, browser, _):
        with module.ElectroBrowserTransport() as reader:
            with pytest.raises(SourceAccessError, match=f"HTTP {status}"):
                reader.read(LISTING_URL)
            with pytest.raises(SourceAccessError, match="already stopped"):
                reader.read(LISTING_URL)
        assert page.calls == [LISTING_URL]
        assert page.content_calls == 0
        browser.close.assert_called_once()
        context.close.assert_called_once()


def test_explicit_200_challenge_document_stops_reader():
    with mock_browser({LISTING_URL: (200, "<html><body>Проверка браузера…</body></html>")}) as (page, _, _, _):
        with module.ElectroBrowserTransport() as reader:
            with pytest.raises(SourceAccessError, match="verification document"):
                reader.read(LISTING_URL)
            with pytest.raises(SourceAccessError):
                reader.read(LISTING_URL)
        assert page.calls == [LISTING_URL]


def test_wrong_origin_rejected_without_navigation():
    with mock_browser({}) as (page, _, _, _):
        with module.ElectroBrowserTransport() as reader:
            with pytest.raises(SourceAccessError, match="outside exact"):
                reader.read("https://elsewhere.test/")
        assert page.calls == []


def test_browser_opt_in_requires_approved_timestamp_and_source_guard(monkeypatch):
    with mock_browser({}) as (page, _, _, playwright):
        monkeypatch.delenv(module.BROWSER_APPROVAL_ENV)
        with pytest.raises(SourceAccessError, match="not approved"):
            with module.ElectroBrowserTransport():
                pass
        playwright.chromium.launch.assert_not_called()
        monkeypatch.setenv(module.BROWSER_APPROVAL_ENV, "2026-01-01T00:00:00Z")
        monkeypatch.setattr(module, "require_source_access", Mock(side_effect=SourceAccessError("paused")))
        with pytest.raises(SourceAccessError, match="paused"):
            with module.ElectroBrowserTransport():
                pass
        playwright.chromium.launch.assert_not_called()
        assert page.calls == []


def test_browser_budget_and_process_exclusion(monkeypatch):
    monkeypatch.setattr(module, "MAX_NAVIGATIONS", 2)
    with mock_browser({LISTING_URL: (200, "<html>ok</html>")}) as (page, _, _, _):
        with module.ElectroBrowserTransport() as reader:
            with pytest.raises(SourceAccessError, match="already in use"):
                with module.ElectroBrowserTransport():
                    pass
            reader.read(LISTING_URL)
            with pytest.raises(SourceAccessError, match="budget"):
                reader.read(LISTING_URL)
        assert page.calls == [LISTING_URL]


def test_source_spacing_remains_between_contexts(monkeypatch, offline_redis):
    monkeypatch.setattr("bankrotai.services.electro_torgi_request_budget.shared_gap_seconds", lambda: 10.0)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: offline_redis.now))
    for _ in range(2):
        with mock_browser({LISTING_URL: (200, "<html>ok</html>")}):
            with module.ElectroBrowserTransport() as reader:
                reader.read(LISTING_URL)
    assert offline_redis.waits == [10.0, 10.0, 10.0]


def test_browser_launch_failure_does_not_fall_back():
    with mock_browser({}) as (page, _, _, playwright):
        playwright.chromium.launch.side_effect = RuntimeError("executable missing")
        with pytest.raises(SourceAccessError, match="browser capability unavailable"):
            with module.ElectroBrowserTransport():
                pass
        assert page.calls == []
    # Failed launch released the process-local source lock.
    with mock_browser({LISTING_URL: (200, "<html>ok</html>")}):
        with module.ElectroBrowserTransport() as reader:
            reader.read(LISTING_URL)


def test_registered_profile_cannot_use_browser_to_bypass_static_block():
    from bankrotai.connectors.etp_sources import SOURCE_CONNECTOR_TYPES
    connector = SOURCE_CONNECTOR_TYPES["electro-torgi.ru"]()
    with mock_browser({}) as (page, _, _, playwright):
        with pytest.raises(SourceAccessError):
            asyncio.run(connector.search({}))
        with pytest.raises(SourceAccessError):
            asyncio.run(connector.fetch_lot("electro-torgi.ru:oaof-43115-38942"))
        playwright.chromium.launch.assert_not_called()
        assert page.calls == []


def test_browser_adapter_full_exact_chain_and_native_pager_no_http_fallback():
    from bankrotai.connectors.etp_sources.electro_torgi_adapter import ElectroTorgiConnector
    from test_electro_torgi_catalogue import _INDIVIDUAL_HTML, _PROCEDURE_HTML, card, listing

    class TestConnector(ElectroTorgiConnector):
        profile = replace(ElectroTorgiConnector.profile, status="candidate", blocked_reason=None)

    connector = TestConnector()
    procedure_url = "https://bankrotstvo.electro-torgi.ru/oaof/43115"
    lot_url = procedure_url + "/lots/38942"
    page1 = listing(total_pages=2, cards=card(43115)).replace(
        "24.12.2026 10:00:00", "16.11.2026 10:00:00",
    ).replace("08.02.2027 10:00:00", "25.12.2026 10:00:00")
    page2 = listing(page=2, total_pages=2, cards=card(43116)).replace(
        "24.12.2026 10:00:00", "16.11.2026 10:00:00",
    ).replace("08.02.2027 10:00:00", "25.12.2026 10:00:00")
    second_procedure = procedure_url.replace("43115", "43116")
    second_lot = second_procedure + "/lots/38943"
    def other_identity(html):
        return html.replace("43115", "43116").replace("38942", "38943")
    docs = {
        LISTING_URL: (200, page1), LISTING_URL + "&page=2": (200, page2),
        procedure_url: (200, _PROCEDURE_HTML), lot_url: (200, _INDIVIDUAL_HTML),
        second_procedure: (200, other_identity(_PROCEDURE_HTML)),
        second_lot: (200, other_identity(_INDIVIDUAL_HTML)),
    }
    with mock_browser(docs) as (page, _, _, _):
        with patch.object(connector.session, "get") as plain:
            first = asyncio.run(connector.search({}))
            second = asyncio.run(connector.search({}, cursor=first.next_cursor))
            detail = asyncio.run(connector.fetch_lot(first.items[0].external_id))
            plain.assert_not_called()
        assert first.next_cursor == "2" and not first.metadata["terminal_page_proven"]
        assert second.next_cursor is None and second.metadata["terminal_page_proven"]
        assert first.items[0].external_id == "electro-torgi.ru:oaof-43115-38942"
        assert second.items[0].external_id == "electro-torgi.ru:oaof-43116-38943"
        assert detail.lot_url == lot_url
        assert detail.start_price == detail.current_price == 3_150_000
        assert detail.auction_at == first.items[0].auction_at
        assert first.metadata["transport"] == second.metadata["transport"] == "browser"
        assert not second.metadata["complete_source_inventory"] and not second.metadata["safe_for_archival"]
        assert page.calls == [
            LISTING_URL, procedure_url, lot_url,
            LISTING_URL + "&page=2", second_procedure, second_lot,
            procedure_url, lot_url,
        ]


def test_selected_browser_error_never_switches_to_plain_http():
    from bankrotai.connectors.etp_sources.electro_torgi_adapter import ElectroTorgiConnector

    class TestConnector(ElectroTorgiConnector):
        profile = replace(ElectroTorgiConnector.profile, status="candidate", blocked_reason=None)

    connector = TestConnector()
    with mock_browser({LISTING_URL: (429, "<html>Проверка браузера…</html>")}) as (page, _, _, _):
        with patch.object(connector.session, "get") as plain:
            with pytest.raises(SourceAccessError, match="HTTP 429"):
                asyncio.run(connector.search({}))
            plain.assert_not_called()
        assert page.calls == [LISTING_URL]

def test_browser_429_shared_cooldown_and_sanitized_durable_observation(monkeypatch, offline_redis):
    from bankrotai.services import electro_torgi_request_budget as budget
    from bankrotai.services.source_resilience import classify_source_error
    from bankrotai.connectors.etp_sources.electro_torgi import probe_public_catalogue
    monkeypatch.setattr("bankrotai.services.electro_torgi_access.require_probe_access", lambda: None)
    with mock_browser({LISTING_URL: (429, "<h1>Checking your browser</h1>", {"retry-after":"7200"})}) as (page, _, _, _):
        with module.ElectroBrowserTransport() as reader:
            with pytest.raises(SourceAccessError, match="HTTP 429") as error:
                reader.read(LISTING_URL)
        assert page.calls == [LISTING_URL] and page.content_calls == 0
    value = classify_source_error(error.value)
    assert value.category == "access_limited" and value.retry_after_seconds == 7200
    assert offline_redis.pttl(budget.COOLDOWN_KEY) == 7_200_000
    with mock_browser({}) as (blocked_page, _, _, _), patch("requests.get") as get:
        result = probe_public_catalogue()
    assert blocked_page.robots_calls == []
    get.assert_not_called()
    assert result["classification"]["category"] == "retry_cooldown"


def test_browser_plain_429_is_retryable_and_respects_header(offline_redis):
    from bankrotai.services import electro_torgi_request_budget as budget
    from bankrotai.services.source_resilience import classify_source_error
    with mock_browser({LISTING_URL: (429, "Too Many Requests", {"retry-after":"1800"})}):
        with module.ElectroBrowserTransport() as reader:
            with pytest.raises(SourceAccessError, match="HTTP 429") as error:
                reader.read(LISTING_URL)
    value = classify_source_error(error.value)
    assert value.category == "http_429" and value.retryable and value.retry_after_seconds == 1800
    assert offline_redis.pttl(budget.COOLDOWN_KEY) == 1_800_000
