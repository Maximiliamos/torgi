"""Opt-in Chromium rendering for an already authorized public Electro source.

The observed catalogue and details are server-rendered HTML. JavaScript is
intentionally disabled: this collector cannot solve browser verification and
does not support JS-only pages. One exact top-level GET per navigation. No
cookies/credentials, user-agent overrides, stealth, proxy or challenge solving.
"""
from __future__ import annotations

import os
import re
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from types import TracebackType
from typing import Any

from bs4 import BeautifulSoup

from bankrotai.connectors.etp_sources.common import SourceAccessError
from bankrotai.connectors.etp_sources.electro_torgi import HOST, LISTING_URL, SOURCE
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.source_access_guard import require_source_access

MODE_ENV = "ELECTRO_TORGI_TRANSPORT"
BROWSER_APPROVAL_ENV = "ELECTRO_TORGI_BROWSER_ACCESS_APPROVED_AT"
MIN_NAVIGATION_GAP_SECONDS = 2.0
MAX_NAVIGATIONS = 128
MAX_CONTEXT_SECONDS = 300.0
# A normal ingestion source lease still governs tasks across workers. Within
# each process, prevent parallel Electro browser contexts and preserve spacing
# between page/detail requests, even when separate connector objects are used.
_SOURCE_BROWSER_LOCK = threading.Lock()
_LAST_NAVIGATION = float("-inf")
_DETAIL_URL = re.compile(rf"https://{re.escape(HOST)}/(?:oaof|otpp|ztpp|oacf|ocof)/[0-9]+(?:/lots/[0-9]+)?")


@dataclass(frozen=True)
class BrowserDocument:
    url: str
    content: bytes
    status_code: int = 200


def browser_mode() -> bool:
    selected = os.environ.get(MODE_ENV, "http").strip().casefold()
    if selected not in {"http", "browser"}:
        raise SourceAccessError(f"{SOURCE}: unknown configured transport")
    return selected == "browser"


def _require_browser_approval() -> None:
    if not browser_mode():
        raise SourceAccessError(f"{SOURCE}: browser transport not enabled")
    approved = parse_timestamp(os.environ.get(BROWSER_APPROVAL_ENV))
    if approved is None or approved > datetime.now(timezone.utc):
        raise SourceAccessError(
            f"{SOURCE}: automatic bulk access not approved for browser transport; "
            "provider authorization and operator timestamp required"
        )
    require_source_access(SOURCE)


def _trusted_url(url: str) -> bool:
    return (
        url == LISTING_URL
        or re.fullmatch(re.escape(LISTING_URL) + r"&page=[1-9][0-9]*", url) is not None
        or _DETAIL_URL.fullmatch(url) is not None
    )


def _verification_document(content: str) -> bool:
    # Inspect visible text but do not evaluate scripts or interact with forms.
    soup = BeautifulSoup(content, "html.parser")
    words = soup.get_text(" ", strip=True)
    return bool(re.search(
        r"проверка\s+браузера|checking\s+(?:your\s+)?browser|verify\s+(?:that\s+)?you\s+are\s+human"
        r"|подтвердите\s*,?\s*что\s+вы\s+человек",
        words, re.I,
    ) or soup.select_one("input[name=captcha], iframe[title*=CAPTCHA]"))


class ElectroBrowserTransport:
    """Context-managed, process-exclusive SSR Chromium document reader."""

    def __init__(self, *, timeout: float = 25.0):
        self._timeout_ms = max(1000, min(25_000, int(timeout * 1000)))
        self._stack = ExitStack()
        self._page: Any = None
        self._allowed_url: str | None = None
        self._requested = False
        self._first_status: int | None = None
        self._failed = False
        self._started = 0.0
        self._navigations = 0
        self._locked = False

    def __enter__(self) -> ElectroBrowserTransport:
        _require_browser_approval()
        if not _SOURCE_BROWSER_LOCK.acquire(blocking=False):
            raise SourceAccessError(f"{SOURCE}: browser source already in use; no parallel collection")
        self._locked = True
        self._started = time.monotonic()
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            self._release()
            raise SourceAccessError(f"{SOURCE}: browser capability missing; Playwright required") from exc
        try:
            playwright = self._stack.enter_context(sync_playwright())
            browser = playwright.chromium.launch(headless=True, timeout=self._timeout_ms)
            self._stack.callback(browser.close)
            context = browser.new_context(java_script_enabled=False, service_workers="block", accept_downloads=False)
            self._stack.callback(context.close)
            self._page = context.new_page()
            self._stack.callback(self._page.close)
            # Install once for the lifetime of the page. Outside an explicitly
            # permitted navigation all network requests, including meta refresh,
            # are refused. No redirect, script, subresource or extra document.
            self._page.route("**/*", self._route)
            self._page.on("response", self._response)
            return self
        except Exception as exc:
            try:
                self._stack.close()
            finally:
                self._release()
            raise SourceAccessError(
                f"{SOURCE}: browser capability unavailable; check installed Chromium and Playwright"
            ) from exc

    def _release(self) -> None:
        if self._locked:
            self._locked = False
            _SOURCE_BROWSER_LOCK.release()

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self._allowed_url = None
        try:
            self._stack.close()
        finally:
            self._page = None
            self._release()

    def _route(self, route: Any) -> None:
        request = route.request
        if (
            self._allowed_url is not None and not self._requested
            and request.url == self._allowed_url and request.method == "GET"
            and request.is_navigation_request() and request.frame == self._page.main_frame
            and request.redirected_from is None
        ):
            self._requested = True
            route.continue_()
        else:
            route.abort()

    def _response(self, response: Any) -> None:
        request = response.request
        if (
            self._first_status is None and self._allowed_url is not None
            and request.url == self._allowed_url and request.is_navigation_request()
            and request.frame == self._page.main_frame and request.redirected_from is None
        ):
            self._first_status = int(response.status)

    def read(self, url: str) -> BrowserDocument:
        global _LAST_NAVIGATION
        if self._page is None or self._failed:
            raise SourceAccessError(f"{SOURCE}: browser collection is not available or already stopped")
        if not _trusted_url(url):
            self._failed = True
            raise SourceAccessError(f"{SOURCE}: browser URL outside exact public source contract")
        # Never use browser transport to bypass the existing provider/circuit/
        # pause guard, including a change that occurs during the current page.
        try:
            _require_browser_approval()
            remaining = MAX_CONTEXT_SECONDS - (time.monotonic() - self._started)
            gap = max(0.0, MIN_NAVIGATION_GAP_SECONDS - (time.monotonic() - _LAST_NAVIGATION))
            if self._navigations >= MAX_NAVIGATIONS or remaining <= gap + 1.0:
                raise SourceAccessError(f"{SOURCE}: browser navigation budget reached")
            if gap:
                time.sleep(gap)
            _require_browser_approval()
            remaining = MAX_CONTEXT_SECONDS - (time.monotonic() - self._started)
            if remaining < 1:
                raise SourceAccessError(f"{SOURCE}: browser time budget reached")
            self._allowed_url = url
            self._requested = False
            self._first_status = None
            self._navigations += 1
            _LAST_NAVIGATION = time.monotonic()
            try:
                response = self._page.goto(
                    url, wait_until="domcontentloaded",
                    timeout=min(self._timeout_ms, int(remaining * 1000)),
                )
            except Exception:
                # The initial document response may have arrived even when
                # goto failed, e.g. because a redirect was aborted.
                if self._first_status in {401, 403, 429, 451}:
                    raise SourceAccessError(
                        f"{SOURCE}: access_limited HTTP {self._first_status} browser document refused; no retry"
                    ) from None
                raise SourceAccessError(f"{SOURCE}: browser navigation failed or timed out; no retry") from None
            finally:
                self._allowed_url = None
            if self._first_status in {401, 403, 429, 451}:
                raise SourceAccessError(
                    f"{SOURCE}: access_limited HTTP {self._first_status} browser document refused; no retry"
                )
            if (
                not self._requested or self._first_status != 200 or response is None
                or response.status != 200 or response.url != url or self._page.url != url
            ):
                raise SourceAccessError(f"{SOURCE}: browser did not prove one exact initial HTTP 200 document")
            if time.monotonic() - self._started > MAX_CONTEXT_SECONDS:
                raise SourceAccessError(f"{SOURCE}: browser time budget reached")
            html = self._page.content()
            if _verification_document(html):
                raise SourceAccessError(f"{SOURCE}: access_limited browser verification document; stopped")
            return BrowserDocument(url, html.encode("utf-8"))
        except Exception:
            self._failed = True
            raise
