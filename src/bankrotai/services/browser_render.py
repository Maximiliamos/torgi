"""Render public marketplace templates in an isolated short-lived Chromium context."""
from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from bankrotai.services.browser_reserve import MAX_BYTES, permitted
from bankrotai.services.source_access_guard import require_source_access


def render(source: str, url: str, body: bytes, encoding: str | None) -> bytes | None:
    from playwright.sync_api import sync_playwright

    origin = urlsplit(url).netloc
    deadline = time.monotonic() + 22
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, timeout=8000)
        try:
            context = browser.new_context(service_workers="block", accept_downloads=False,
                                          user_agent="BankrotAI/1.0 (+https://sterdez.online)")
            page = context.new_page()
            page.route_web_socket("**/*", lambda ws: ws.close())
            served = refused = False
            remaining = 8
            last = 0.0

            def intercept(route):
                nonlocal served, refused, remaining, last
                req = route.request
                if refused or time.monotonic() >= deadline or req.method != "GET":
                    return route.abort()
                if not served and req.url == url and req.is_navigation_request():
                    served = True
                    mime = "text/html" + (f"; charset={encoding}" if encoding else "")
                    return route.fulfill(status=200, content_type=mime, body=body, headers={
                        "Content-Security-Policy": "default-src 'none'; script-src 'self' 'unsafe-inline'; "
                                                   "style-src 'unsafe-inline'; form-action 'none'; base-uri 'self'",
                        "Referrer-Policy": "no-referrer",
                    })
                # Only first-party static scripts. No re-request of the original
                # document, external trackers, form posts, XHR, sockets or redirects.
                parts = urlsplit(req.url)
                if (not served or req.resource_type != "script" or remaining <= 0
                        or not permitted(req.url, {origin}) or not re.search(r"\.m?js$", parts.path, re.I)):
                    return route.abort()
                remaining -= 1
                try:
                    time.sleep(max(0, last + 1 - time.monotonic()))
                    require_source_access(source)
                    last = time.monotonic()
                    if last >= deadline:
                        return route.abort()
                    asset = route.fetch(max_redirects=0, timeout=3500, headers={
                        "Cookie": "", "Authorization": "", "Referer": "",
                    })
                    if asset.status in {401, 403, 429, 451}:
                        refused = True
                    if (asset.status != 200 or "javascript" not in asset.headers.get("content-type", "")
                            or len(asset.body()) > MAX_BYTES):
                        return route.abort()
                    return route.fulfill(body=asset.body(), content_type="application/javascript")
                except Exception:
                    refused = True
                    return route.abort()

            context.route("**/*", intercept)
            context.on("page", lambda other: other.close() if other != page else None)
            page.goto(url, wait_until="domcontentloaded", timeout=16000)
            # Wait for delayed content in the placeholder, within the original time budget.
            page.wait_for_timeout(900)
            goods = origin == "utp.sberbank-ast.ru" and "/goodsview/" in url.lower()
            until = min(deadline, time.monotonic() + (14 if goods else 3))
            while not refused and time.monotonic() < until and page.url == url:
                if goods:
                    if page.evaluate("""() => {
                        const root = document.querySelector('.catalog-page__layout');
                        return ['h1.bidName', '.catalog-page__procedure-link', '.bid-card__price']
                            .every(sel => !!root?.querySelector(sel)?.textContent.trim());
                    }"""):
                        break
                    page.wait_for_timeout(250)
                    continue
                if not page.evaluate("""() => [...document.querySelectorAll(
                    '#app,#root,app-root,#__next,[data-loading],#lot-price,#lot-date'
                )].some(el => !el.textContent.trim() || el.matches('[data-loading="true"]'))"""):
                    break
                page.wait_for_timeout(200)
            else:
                if goods:
                    return None
            if not served or refused or page.url != url or time.monotonic() > deadline:
                return None
            return page.content().encode("utf-8")
        finally:
            browser.close()
