"""Offline provider compliance tests: private SQLite ledger, fake Redis and browser."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from bankrotai.db import AppSetting, Base
from bankrotai.services import electro_torgi_durable_quota as quota
from bankrotai.services.electro_torgi_provider_policy import (
    RobotsPolicy, ROBOTS_URL, identified_user_agent,
)
from bankrotai.services.source_access_guard import SourceAccessBlocked
from bankrotai.connectors.etp_sources.electro_torgi import LISTING_URL, probe_public_catalogue
from electro_torgi_fakes import offline_redis
from test_electro_torgi_browser import configure_browser_test, mock_browser


def install_sqlite_ledger(monkeypatch, offline_redis, *, seed=True):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    if seed:
        with factory.begin() as s:
            s.add(AppSetting(key=quota.STATE_KEY, value=quota.INITIAL_STATE))

    @contextmanager
    def scope():
        with factory.begin() as s:
            yield s

    monkeypatch.setattr(quota, "session_scope", scope)
    monkeypatch.setattr(quota, "_epoch_now", lambda: 1_800_000_000 + offline_redis.now)
    monkeypatch.setattr(quota, "time", SimpleNamespace(
        monotonic=lambda: offline_redis.now, sleep=offline_redis.advance
    ))
    return factory


def get_slot(token, *, approval=1_700_000_000):
    quota.reserve_request(token, approval, deadline=quota.time.monotonic() + 30, access_check=lambda: None)


def test_durable_spacing_includes_request_completion(monkeypatch, offline_redis):
    install_sqlite_ledger(monkeypatch, offline_redis)
    get_slot("first")
    offline_redis.advance(6)
    quota.finish_request("first")
    get_slot("second")
    assert offline_redis.waits == [6, 10.0]


def test_rolling_hour_and_day_windows_are_persistent(monkeypatch, offline_redis):
    install_sqlite_ledger(monkeypatch, offline_redis)
    for i in range(200):
        if i and i % 30 == 0:
            with pytest.raises(SourceAccessBlocked, match="page quota"):
                get_slot("overflow")
            offline_redis.values.clear()  # Redis restart cannot reset SQL quota.
            offline_redis.advance(3601)
        get_slot(str(i))
        quota.finish_request(str(i))
    with pytest.raises(SourceAccessBlocked, match="page quota"):
        get_slot("day-overflow")
    offline_redis.advance(86401)
    get_slot("next-day")


def test_unknown_request_stays_owned_and_refusal_respects_retry_after(monkeypatch, offline_redis):
    install_sqlite_ledger(monkeypatch, offline_redis)
    get_slot("first")
    offline_redis.values.clear()
    offline_redis.advance(300)
    with pytest.raises(SourceAccessBlocked, match="ownership"):
        get_slot("other")
    with pytest.raises(SourceAccessBlocked, match="ownership changed"):
        quota.finish_request("other")
    quota.finish_request("first", refused=True, retry_after=7200)
    offline_redis.values.clear()
    offline_redis.advance(7199)
    with pytest.raises(SourceAccessBlocked, match="provider timeout"):
        get_slot("early")
    offline_redis.advance(2)
    get_slot("old-approval")


def test_missing_or_corrupt_quota_never_reinitialized(monkeypatch, offline_redis):
    factory = install_sqlite_ledger(monkeypatch, offline_redis, seed=False)
    with pytest.raises(SourceAccessBlocked, match="missing"):
        get_slot("missing")
    with factory.begin() as s:
        s.add(AppSetting(key=quota.STATE_KEY, value="{}"))
    with pytest.raises(SourceAccessBlocked, match="invalid"):
        get_slot("corrupt")
    with factory() as s:
        assert s.scalar(select(AppSetting.value).where(AppSetting.key == quota.STATE_KEY)) == "{}"


def test_identification_rejects_missing_invalid_and_header_injection(monkeypatch):
    for value in ("", "user", "a@example.test\r\nX-Fake: injected"):
        monkeypatch.setenv("ELECTRO_TORGI_PROJECT_CONTACT", value)
        with pytest.raises(SourceAccessBlocked):
            identified_user_agent()
    monkeypatch.setenv("ELECTRO_TORGI_PROJECT_CONTACT", "collector@example.test")
    assert identified_user_agent() == "BankrotAI/1.0 (+mailto:collector@example.test)"


@pytest.mark.parametrize("body", [
    b"<html>not robots</html>", b"User-agent: *\nCrawl-delay: 50",
    b"User-agent: *\nRequest-rate: 1/100", b"User-agent: *\nDisallow: /%6Cots",
    b"",
])
def test_ambiguous_policy_fail_closed(body):
    with pytest.raises(SourceAccessBlocked):
        RobotsPolicy(body)


def test_robots_disallows_wildcard_and_specific_product_without_allow_override():
    for body in (
        b"User-agent: *\nDisallow: /lots",
        b"User-agent: bankrotai\nDisallow: /l*ts\nAllow: /lots",
    ):
        with pytest.raises(SourceAccessBlocked, match="denied"):
            RobotsPolicy(body).require(LISTING_URL)
    RobotsPolicy(b"User-agent: *\nDisallow: /private\nAllow: /lots").require(LISTING_URL)


def test_real_ledger_probe_counts_robots_and_listing_then_durable_refusal(monkeypatch, offline_redis):
    real_reserve, real_finish = quota.reserve_request, quota.finish_request
    configure_browser_test(monkeypatch, offline_redis)
    monkeypatch.setattr(quota, "reserve_request", real_reserve)
    monkeypatch.setattr(quota, "finish_request", real_finish)
    factory = install_sqlite_ledger(monkeypatch, offline_redis)
    monkeypatch.setattr("bankrotai.services.electro_torgi_access.require_probe_access", lambda: None)
    with mock_browser({LISTING_URL: (429, "Too Many Requests", {"retry-after": "7200"})}) as (page, _, _, _):
        result = probe_public_catalogue()
    assert not result["success"]
    assert page.robots_calls == [ROBOTS_URL] and page.calls == [LISTING_URL]
    import json
    with factory() as s:
        row = s.scalar(select(AppSetting.value).where(AppSetting.key == quota.STATE_KEY))
        data = json.loads(row)
        assert len(data["attempts"]) == 2 and data["active"] is None
        assert data["refused_at"] is not None
    offline_redis.values.clear()
    offline_redis.advance(7199)
    with mock_browser({}) as (blocked, _, _, _), patch("requests.get") as direct:
        result = probe_public_catalogue()
    assert not result["success"] and "provider timeout" in result["error"]
    assert not blocked.robots_calls and not blocked.calls
    direct.assert_not_called()
    offline_redis.advance(2)
    from test_electro_torgi_catalogue import listing
    with mock_browser({LISTING_URL: (200, listing())}) as (resumed, _, _, _):
        assert probe_public_catalogue()["success"]
    assert resumed.calls == [LISTING_URL]


def test_robots_blocks_catalogue_without_any_catalogue_request(monkeypatch, offline_redis):
    configure_browser_test(monkeypatch, offline_redis)
    monkeypatch.setattr("bankrotai.services.electro_torgi_access.require_probe_access", lambda: None)
    with mock_browser({ROBOTS_URL: (200, "User-agent: *\nDisallow: /lots", {"content-type": "text/plain"})}) as (page, _, _, _):
        result = probe_public_catalogue()
    assert not result["success"] and "denied" in result["error"]
    assert page.robots_calls == [ROBOTS_URL] and not page.calls


def test_indivisible_page_never_claims_partial_success(monkeypatch, offline_redis):
    from dataclasses import replace
    import asyncio
    from bankrotai.connectors.etp_sources.electro_torgi_adapter import ElectroTorgiConnector
    from bankrotai.connectors.etp_sources.common import SourceAccessError
    from test_electro_torgi_catalogue import listing, card
    configure_browser_test(monkeypatch, offline_redis)
    class Candidate(ElectroTorgiConnector):
        profile = replace(ElectroTorgiConnector.profile, status="candidate", blocked_reason=None)
    catalogue = listing(total_pages=1, cards="".join(card(i) for i in range(1, 16)))
    with mock_browser({LISTING_URL: (200, catalogue)}) as (page, _, _, _):
        with pytest.raises(SourceAccessError, match="resumable proof"):
            asyncio.run(Candidate().search({}))
    assert page.robots_calls == [ROBOTS_URL] and page.calls == [LISTING_URL]


def test_real_chromium_blocks_redirect_and_subresource_without_extra_request(monkeypatch, offline_redis):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from playwright.sync_api import sync_playwright
    from bankrotai.connectors.etp_sources import electro_torgi_browser as module
    from bankrotai.connectors.etp_sources.common import SourceAccessError
    seen = []

    with sync_playwright() as playwright:
        from pathlib import Path
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("local Chromium not installed")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_GET(self):
            seen.append(self.path)
            if self.path == "/robots.txt":
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                payload = b"User-agent: *\nDisallow:"
            elif self.path == "/first":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                payload = b"<html><body>ok<img src='/extra'></body></html>"
            elif self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/extra")
                payload = b""
            else:
                self.send_response(200)
                payload = b"must not fetch"
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        configure_browser_test(monkeypatch, offline_redis)
        monkeypatch.setattr(module, "ROBOTS_URL", base + "/robots.txt")
        monkeypatch.setattr(module, "_trusted_url", lambda url: url in {base + "/first", base + "/redirect"})
        monkeypatch.setattr(RobotsPolicy, "require", lambda self, url: None)
        with module.ElectroBrowserTransport() as browser:
            assert b"ok" in browser.read(base + "/first").content
            with pytest.raises(SourceAccessError):
                browser.read(base + "/redirect")
        assert seen == ["/robots.txt", "/first", "/redirect"]
    finally:
        server.shutdown()
        server.server_close()

def test_nonbrowser_catalogue_preview_is_blocked_before_http():
    import requests
    from bankrotai.connectors.registry.direct_etp_catalogue import PROFILE_BY_ID, EtpCatalogError, fetch_catalogue
    session = requests.Session()
    with patch.object(session, "get") as get:
        with pytest.raises(EtpCatalogError, match="quota-controlled browser"):
            fetch_catalogue(PROFILE_BY_ID["electro-torgi.ru"], session=session)
        get.assert_not_called()


def test_browser_missing_contact_refuses_before_chromium(monkeypatch, offline_redis):
    from bankrotai.connectors.etp_sources import electro_torgi_browser as module
    configure_browser_test(monkeypatch, offline_redis)
    monkeypatch.delenv("ELECTRO_TORGI_PROJECT_CONTACT")
    with mock_browser({}) as (page, _, _, playwright):
        with pytest.raises(SourceAccessBlocked, match="contact required"):
            with module.ElectroBrowserTransport():
                pass
        playwright.chromium.launch.assert_not_called()
        assert not page.calls and not page.robots_calls
