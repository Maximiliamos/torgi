"""Offline tests for the ordinary SSR browser transport; no provider requests."""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from bankrotai.connectors.etp_sources.common import SourceAccessError
from bankrotai.connectors.etp_sources.electro_torgi import LISTING_URL
from bankrotai.connectors.etp_sources import electro_torgi_browser as module


class FakePage:
    def __init__(self, documents):
        self.documents = documents
        self.main_frame = object()
        self.route_handler = None
        self.response_handler = None
        self.url = ""
        self.calls = []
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
        self.route_handler(route)
        self.routes.append(route)
        return route

    def goto(self, url, **kwargs):
        assert kwargs["wait_until"] == "domcontentloaded"
        assert 0 < kwargs["timeout"] <= 25_000
        self.calls.append(url)
        status, _body = self.documents[url]
        initial = self.attempt(url)
        initial.continue_.assert_called_once()
        response = SimpleNamespace(status=status, url=url, request=initial.request)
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
    browser = Mock()
    browser.new_context.return_value = context
    playwright = Mock()
    playwright.chromium.launch.return_value = browser

    @contextmanager
    def manager():
        yield playwright

    with patch("playwright.sync_api.sync_playwright", side_effect=manager):
        yield page, context, browser, playwright


@pytest.fixture(autouse=True)
def browser_env(monkeypatch):
    monkeypatch.setenv(module.MODE_ENV, "browser")
    monkeypatch.setenv(module.BROWSER_APPROVAL_ENV, "2026-01-01T00:00:00Z")
    monkeypatch.setattr(module, "require_source_access", Mock())
    monkeypatch.setattr(module, "MIN_NAVIGATION_GAP_SECONDS", 0.0)


def test_one_exact_navigation_no_scripts_and_resource_cleanup():
    with mock_browser({LISTING_URL: (200, "<html><body>Активный каталог</body></html>")}) as (page, context, browser, playwright):
        with module.ElectroBrowserTransport() as reader:
            value = reader.read(LISTING_URL)
        assert value.url == LISTING_URL and value.status_code == 200
        assert value.content.decode() == "<html><body>Активный каталог</body></html>"
        assert page.calls == [LISTING_URL]
        assert page.content_calls == 1
        playwright.chromium.launch.assert_called_once_with(headless=True, timeout=25_000)
        browser.new_context.assert_called_once_with(
            java_script_enabled=False, service_workers="block", accept_downloads=False,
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
    monkeypatch.setattr(module, "MAX_NAVIGATIONS", 1)
    with mock_browser({LISTING_URL: (200, "<html>ok</html>")}) as (page, _, _, _):
        with module.ElectroBrowserTransport() as reader:
            with pytest.raises(SourceAccessError, match="already in use"):
                with module.ElectroBrowserTransport():
                    pass
            reader.read(LISTING_URL)
            with pytest.raises(SourceAccessError, match="budget"):
                reader.read(LISTING_URL)
        assert page.calls == [LISTING_URL]


def test_source_spacing_remains_between_contexts(monkeypatch):
    # Simulate clock progression and record waiting; never use real requests.
    tick = [100.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        tick[0] += seconds

    monkeypatch.setattr(module, "MIN_NAVIGATION_GAP_SECONDS", 2.0)
    monkeypatch.setattr(module, "_LAST_NAVIGATION", float("-inf"))
    monkeypatch.setattr(module.time, "monotonic", lambda: tick[0])
    monkeypatch.setattr(module.time, "sleep", sleep)
    for _ in range(2):
        with mock_browser({LISTING_URL: (200, "<html>ok</html>")}):
            with module.ElectroBrowserTransport() as reader:
                reader.read(LISTING_URL)
    assert waits == [2.0]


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
