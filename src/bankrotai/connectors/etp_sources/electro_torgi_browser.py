"""Opt-in Chromium rendering for an already authorized public Electro source.

The observed catalogue and details are server-rendered HTML. JavaScript is
intentionally disabled: this collector cannot solve browser verification and
does not support JS-only pages. One exact top-level GET per navigation. No
cookies/credentials, stealth, proxy or challenge solving. Explicit crawler
identification and the provider's durable request limits are mandatory.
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

from bankrotai.connectors.etp_sources.common import SourceAccessError
from bankrotai.connectors.etp_sources.electro_torgi import HOST, LISTING_URL, SOURCE
from bankrotai.services.electro_torgi_access import provider_response_failure, retry_after_seconds
from bankrotai.services.electro_torgi_request_budget import RequestSlot, electro_request_slot, shared_gap_seconds
from bankrotai.services.electro_torgi_provider_policy import RobotsPolicy, ROBOTS_URL, identified_user_agent
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.source_access_guard import require_source_access

MODE_ENV = "ELECTRO_TORGI_TRANSPORT"
BROWSER_APPROVAL_ENV = "ELECTRO_TORGI_BROWSER_ACCESS_APPROVED_AT"
MAX_NAVIGATIONS = 128
MAX_CONTEXT_SECONDS = 300.0
# Bound Chromium processes locally. Cross-worker request spacing and cooldown
# are shared with HTTP via the Redis-backed per-request token.
_SOURCE_BROWSER_LOCK = threading.Lock()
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
        raise SourceAccessError(f"{SOURCE}: automatic bulk access not approved: browser transport not enabled")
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


class ElectroBrowserTransport:
    """Context-managed, process-exclusive SSR Chromium document reader."""

    def __init__(self, *, timeout: float = 25.0):
        self._timeout_ms = max(1000, min(25_000, int(timeout * 1000)))
        self._stack = ExitStack()
        self._page: Any = None
        self._cdp: Any = None
        self._main_frame_id: str | None = None
        self._allowed_url: str | None = None
        self._requested = False
        self._first_status: int | None = None
        self._first_retry_after: str | None = None
        self._failed = False
        self._started = 0.0
        self._navigations = 0
        self._locked = False
        self._robots: RobotsPolicy | None = None
        self._approval_epoch: float | None = None

    def __enter__(self) -> ElectroBrowserTransport:
        _require_browser_approval()
        user_agent = identified_user_agent()
        approved = parse_timestamp(os.environ.get(BROWSER_APPROVAL_ENV))
        if approved is None:
            raise SourceAccessError(f"{SOURCE}: provider approval unavailable")
        self._approval_epoch = approved.timestamp()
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
            context = browser.new_context(java_script_enabled=False, service_workers="block", accept_downloads=False, user_agent=user_agent)
            self._stack.callback(context.close)
            self._page = context.new_page()
            self._stack.callback(self._page.close)
            # page.route only receives the first request in a redirect chain.
            # Chromium Fetch pauses each actual request before I/O, including
            # redirects. Install once before any navigation; keep it active
            # until page/context closure (never detach early).
            self._cdp = context.new_cdp_session(self._page)
            self._main_frame_id = self._cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
            self._cdp.on("Fetch.requestPaused", self._route)
            self._cdp.send("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]})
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
            self._cdp = None
            self._main_frame_id = None
            self._release()

    def _route(self, event: dict) -> None:
        request = event["request"]
        request_id = event["requestId"]
        if (
            self._allowed_url is not None and not self._requested
            and request["url"] == self._allowed_url and request["method"] == "GET"
            and event.get("resourceType") == "Document"
            and event.get("frameId") == self._main_frame_id
            and self._main_frame_id is not None and "redirectedRequestId" not in event
        ):
            self._requested = True
            self._cdp.send("Fetch.continueRequest", {"requestId": request_id})
        else:
            self._cdp.send("Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"})

    def _response(self, response: Any) -> None:
        request = response.request
        if (
            self._first_status is None and self._allowed_url is not None
            and request.url == self._allowed_url and request.is_navigation_request()
            and request.frame == self._page.main_frame and request.redirected_from is None
        ):
            self._first_status = int(response.status)
            self._first_retry_after = getattr(response, "headers", {}).get("retry-after")

    def _raise_provider_failure(self, slot: RequestSlot, status: int, content: bytes | str) -> None:
        failure = provider_response_failure(status, content, self._first_retry_after)
        if failure is not None:
            slot.note_refusal(retry_after_seconds(self._first_retry_after))
            raise SourceAccessError(failure)

    def read(self, url: str) -> BrowserDocument:
        if self._page is None or self._failed:
            raise SourceAccessError(f"{SOURCE}: browser collection is not available or already stopped")
        if not _trusted_url(url):
            self._failed = True
            raise SourceAccessError(f"{SOURCE}: browser URL outside exact public source contract")
        try:
            if self._robots is None:
                robots = self._read_document(ROBOTS_URL, robots=True)
                self._robots = RobotsPolicy(robots.content, gap_seconds=shared_gap_seconds())
            self._robots.require(url)
            return self._read_document(url)
        except Exception:
            self._failed = True
            raise

    def _read_document(self, url: str, *, robots: bool = False) -> BrowserDocument:
        if self._approval_epoch is None:
            raise SourceAccessError(f"{SOURCE}: provider approval unavailable")
        try:
            deadline = self._started + MAX_CONTEXT_SECONDS
            if self._navigations >= MAX_NAVIGATIONS or time.monotonic() >= deadline - 1:
                raise SourceAccessError(f"{SOURCE}: browser navigation budget reached")
            with electro_request_slot(
                _require_browser_approval, deadline=deadline - 1, approval_epoch=self._approval_epoch,
            ) as slot:
                remaining = deadline - time.monotonic()
                if remaining < 1:
                    raise SourceAccessError(f"{SOURCE}: browser time budget reached")
                self._allowed_url = url
                self._requested = False
                self._first_status = None
                self._first_retry_after = None
                self._navigations += 1
                try:
                    response = self._page.goto(
                        url, wait_until="domcontentloaded",
                        timeout=min(self._timeout_ms, int(remaining * 1000)),
                    )
                except Exception:
                    # Preserve a known initial refusal even if navigation
                    # stalled. No reading/solving a document after failed goto.
                    refusal_status = self._first_status
                    if refusal_status is not None and refusal_status in {401, 403, 429, 451}:
                        self._raise_provider_failure(slot, refusal_status, b"")
                    raise SourceAccessError(f"{SOURCE}: browser navigation failed or timed out; no retry") from None
                finally:
                    self._allowed_url = None
                refusal_status = self._first_status
                if refusal_status is not None and refusal_status in {401, 403, 429, 451}:
                    body = b""
                    # A completed 429 may include a provider interstitial.
                    # Inspect only the initial response's raw body; never
                    # execute or interact with the verification page.
                    if (self._first_status == 429 and response is not None
                            and response.status == 429 and response.url == url):
                        try:
                            body = response.body()
                        except Exception:
                            pass
                    self._raise_provider_failure(slot, refusal_status, body)
                if self._first_status is not None and self._first_status != 200:
                    raise SourceAccessError(f"{SOURCE}: HTTP {self._first_status} from public GET; no retry")
                if (
                    not self._requested or self._first_status != 200 or response is None
                    or response.status != 200 or response.url != url or self._page.url != url
                ):
                    raise SourceAccessError(f"{SOURCE}: browser did not prove one exact initial HTTP 200 document")
                if time.monotonic() > deadline:
                    raise SourceAccessError(f"{SOURCE}: browser time budget reached")
                if robots:
                    content = response.body()
                    self._raise_provider_failure(slot, 200, content)
                    if not str(response.headers.get("content-type", "")).casefold().startswith("text/plain"):
                        raise SourceAccessError(f"{SOURCE}: unexpected robots document type")
                    return BrowserDocument(url, content)
                html = self._page.content()
                self._raise_provider_failure(slot, 200, html)
                return BrowserDocument(url, html.encode("utf-8"))
        except Exception:
            self._failed = True
            raise
