"""Chromium fixture runner; production remains deliberately disabled.

Uses the browser's own UI requests, not APIRequestContext or direct API GETs.
Only loopback synthetic fixtures are accepted until a native approved UI/resource
manifest and the durable browser quota are independently reviewed.
"""
from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass
from urllib.parse import urlsplit

from bankrotai.services.electro_torgi_verification import is_verification_document


class BrowserGuardError(RuntimeError):
    pass


@dataclass(frozen=True)
class FixtureManifest:
    document: str
    resources: tuple[str, ...]

    def __post_init__(self) -> None:
        p = urlsplit(self.document)
        if p.scheme != "http" or p.hostname != "127.0.0.1" or not p.port or p.username or p.password:
            raise BrowserGuardError("Production browser transport disabled: only loopback fixture allowed")
        if p.path == "/robots.txt" or p.path.startswith("/backend/") or p.fragment:
            raise BrowserGuardError("Expected a UI navigation, not direct API")
        if len(self.resources) > 30 or len(set(self.resources)) != len(self.resources):
            raise BrowserGuardError("Invalid fixture resource budget")
        for value in self.resources:
            q = urlsplit(value)
            if (q.scheme, q.netloc) != (p.scheme, p.netloc) or q.fragment or value == self.document:
                raise BrowserGuardError("Unexpected resource origin or URL")


async def capture_fixture(manifest: FixtureManifest, *, timeout_seconds: float = 15, channel: str | None = None) -> dict:
    """Run a real browser fixture with per-hop CDP blocking and serial requests.

    This is an explicitly synthetic browser test, not provider permission, not
    a source connector, and not an injectable production transport.
    """
    from playwright.async_api import async_playwright

    if not 0 < timeout_seconds <= 25:
        raise BrowserGuardError("Invalid browser timeout")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, channel=channel)
        try:
            context = await browser.new_context(service_workers="block", accept_downloads=False,
                                                user_agent="BankrotAI-fixture/1.0")
            page = await context.new_page()
            cdp = await context.new_cdp_session(page)
            main = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
            allowed = {manifest.document, *manifest.resources}
            seen = set()
            pending: set[asyncio.Task] = set()
            active = asyncio.Lock()
            response_ids: set[str] = set()
            failures = []
            captured = []
            stopped = False

            async def block(request_id):
                await cdp.send("Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"})

            async def route(event):
                nonlocal stopped
                rid = event["requestId"]
                request = event["request"]
                target = request["url"]
                if "responseStatusCode" in event or "responseErrorReason" in event:
                    try:
                        if rid not in response_ids:
                            stopped = True
                            failures.append("Unexpected response")
                            await block(rid)
                            return
                        status = event.get("responseStatusCode")
                        if status != 200:
                            stopped = True
                            failures.append(f"HTTP {status or 'network error'}; stopped")
                            await block(rid)
                            return
                        resource_type = event.get("resourceType")
                        if resource_type in {"Document", "XHR", "Fetch"}:
                            payload = await cdp.send("Fetch.getResponseBody", {"requestId": rid})
                            body = (base64.b64decode(payload["body"]) if payload.get("base64Encoded")
                                    else payload["body"].encode())
                            if len(body) > 1_000_000:
                                stopped = True
                                failures.append("Response budget exceeded")
                                await block(rid)
                                return
                            if resource_type == "Document" and is_verification_document(body):
                                stopped = True
                                failures.append("Verification document; stopped")
                                await block(rid)
                                return
                            if resource_type != "Document":
                                captured.append({"url": target, "status": status, "method": "GET",
                                                 "resource_type": resource_type, "json": json.loads(body)})
                        await cdp.send("Fetch.continueResponse", {"requestId": rid})
                    finally:
                        if rid in response_ids:
                            response_ids.remove(rid)
                            active.release()
                    return
                # Validate every actual network hop before I/O, including redirects.
                if (stopped or target not in allowed or target in seen or request["method"] != "GET"
                        or event.get("frameId") != main or "redirectedRequestId" in event
                        or any(k.casefold() == "authorization" for k in request.get("headers", {}))
                        or (event.get("resourceType") == "Document") != (target == manifest.document)):
                    stopped = True
                    failures.append("Unmanifested, redirected or unsafe browser request; stopped")
                    await block(rid)
                    return
                await active.acquire()
                if stopped or target in seen:
                    active.release()
                    await block(rid)
                    return
                seen.add(target)
                response_ids.add(rid)
                try:
                    await cdp.send("Fetch.continueRequest", {"requestId": rid})
                except Exception:
                    response_ids.remove(rid)
                    active.release()
                    raise

            def on_route(event):
                task = asyncio.create_task(route(event))
                pending.add(task)

                def done(completed):
                    nonlocal stopped
                    pending.discard(completed)
                    if not completed.cancelled() and completed.exception() is not None:
                        stopped = True
                        failures.append("CDP browser request failed")

                task.add_done_callback(done)

            cdp.on("Fetch.requestPaused", on_route)
            await cdp.send("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": stage}
                                                          for stage in ("Request", "Response")]})
            try:
                await page.goto(manifest.document, wait_until="networkidle", timeout=int(timeout_seconds * 1000))
                if pending:
                    await asyncio.wait_for(asyncio.gather(*tuple(pending)), timeout=timeout_seconds)
                if failures or stopped or page.url != manifest.document or seen != allowed:
                    raise BrowserGuardError(failures[0] if failures else "Fixture manifest not exhausted")
                html = await page.content()
                if is_verification_document(html):
                    raise BrowserGuardError("Rendered verification document; stopped")
                return {"url": manifest.document, "status": 200, "html": html, "responses": captured,
                        "fixture_only": True}
            except Exception as exc:
                raise BrowserGuardError(failures[0] if failures else "Browser fixture did not prove public rendering") from exc
            finally:
                for task in tuple(pending):
                    task.cancel()
                await asyncio.gather(*tuple(pending), return_exceptions=True)
                await context.close()
        finally:
            await browser.close()



def main() -> int:
    """Explicit fixture/capture-only CLI. Never opens an external source."""
    import argparse
    from pathlib import Path

    from bankrotai.connectors.registry.fedresurs_browser_capture import parse_browser_capture
    from bankrotai.connectors.registry.fedresurs_browser_demo import parse_demo_card, parse_demo_listing

    from bankrotai.connectors.registry.fedresurs_browser_production import parse_production_card, parse_production_listing

    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--fixture-manifest", type=Path)
    group.add_argument("--capture", type=Path)
    group.add_argument("--demo-listing", type=Path)
    group.add_argument("--demo-card", type=Path)
    group.add_argument("--production-listing", type=Path)
    group.add_argument("--production-card", type=Path)
    parser.add_argument("--listing-file", type=Path)
    parser.add_argument("--listing-url")
    parser.add_argument("--card-url")
    parser.add_argument("--demo-url")
    parser.add_argument("--channel", choices=("chrome", "msedge"))
    args = parser.parse_args()
    path = args.fixture_manifest or args.capture or args.demo_listing or args.demo_card or args.production_listing or args.production_card
    if path.stat().st_size > 10_000_000:
        parser.error("Offline artifact exceeds size limit")
    content = path.read_text(encoding="utf-8-sig")
    if args.fixture_manifest:
        spec = json.loads(content)
        result = asyncio.run(capture_fixture(FixtureManifest(spec["document"], tuple(spec["resources"])),
                                             channel=args.channel))
        # Never log rendered HTML or arbitrary response payloads.
        summary = {"fixture_only": True, "captured_responses": len(result["responses"])}
    elif args.capture:
        summary = parse_browser_capture(json.loads(content)).metadata
    elif args.production_listing:
        if not args.listing_url:
            parser.error("--listing-url required for saved production listing")
        result = parse_production_listing(args.listing_url, content)
        summary = {**result, "observed_procedures": len(result["procedures"])}
        summary.pop("procedures")
    elif args.production_card:
        if not args.listing_file or not args.listing_url or not args.card_url:
            parser.error("--listing-file, --listing-url and --card-url required for saved card")
        if args.listing_file.stat().st_size > 10_000_000:
            parser.error("Offline artifact exceeds size limit")
        summary = parse_production_card(listing_url=args.listing_url,
            listing_html=args.listing_file.read_text(encoding="utf-8-sig"),
            card_url=args.card_url, card_html=content).metadata
    else:
        if not args.demo_url:
            parser.error("--demo-url required for saved demo HTML")
        if args.demo_listing:
            result = parse_demo_listing(args.demo_url, content)
            summary = {**result, "observed_procedures": len(result["procedure_guids"])}
            summary.pop("procedure_guids")
        else:
            summary = parse_demo_card(args.demo_url, content).metadata
    print(json.dumps({**summary, "writes": False, "production_enabled": False}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
