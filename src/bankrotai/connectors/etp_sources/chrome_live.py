"""Fetch one public lot in an isolated, visible installation of Google Chrome."""
from __future__ import annotations

import argparse
import json
import subprocess
import re
import time

from bankrotai.connectors.etp_sources import electro_torgi, sberbank_ast_contract
from bankrotai.connectors.etp_sources.chrome_cards import parse_pages


def targets(url: str) -> list[tuple[str, str]]:
    parent, separator, _ = url.partition("/lots/")
    if separator:
        if not re.fullmatch(
            r"https://bankrotstvo\.electro-torgi\.ru/(?:oaof|otpp|oacf|ocof)/[0-9]+/lots/[0-9]+", url
        ):
            raise ValueError("Unsupported Electro lot URL")
        return [(parent, "#main-info"), (url, ".tab-cnt.white.p20 span, .tab-cnt.white.p20 div")]
    sberbank_ast_contract.verify_goodsview_url(url)
    return [(url, ".catalog-page__layout .bid-card__price")]


def browser_notice(response) -> bool:
    """Only a standalone passive browser notice, never a rate-limit delay or user prompt."""
    from bs4 import BeautifulSoup

    if response.header_value("retry-after") is not None:
        return False
    try:
        body = response.body()
    except Exception:
        return False
    if not isinstance(body, bytes) or len(body) > 256_000:
        return False
    soup = BeautifulSoup(body.decode("utf-8", errors="replace"), "html.parser")
    if soup.select_one("form,input,button,iframe,[data-captcha]"):
        return False
    for node in soup.select("script,style,noscript,template,head,title"):
        node.decompose()
    message = " ".join(soup.stripped_strings)
    return bool(re.fullmatch(r"проверка\s+браузера[. …!:]*", message, re.I))


def navigate(page, url: str) -> None:
    # Observe a single transition initiated by the site. Never reload or solve a prompt.
    documents: list = []
    allowed = 1

    def route_request(route):
        req = route.request
        if req.is_navigation_request() and (
            req.url != url or req.method != "GET" or req.frame != page.main_frame
            or len(documents) >= allowed
        ):
            return route.abort()
        return route.fallback()

    def observe(response):
        if response.request.is_navigation_request() and response.frame == page.main_frame:
            documents.append(response)

    page.route("**/*", route_request)
    page.on("response", observe)
    response = page.goto(url, wait_until="domcontentloaded", timeout=35000)
    if (response and response.status in (200, 429) and page.url == url
            and url.startswith("https://bankrotstvo.electro-torgi.ru/") and browser_notice(response)):
        allowed = 2
        deadline = time.monotonic() + 15
        while len(documents) < 2 and time.monotonic() < deadline:
            page.wait_for_timeout(200)
        if len(documents) != 2:
            raise RuntimeError(f"HTTP {response.status}: browser check did not finish at {url}")
        response = documents[-1]
        if response.status == 200 and response.url == url:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
    if response and response.status == 429:
        delay = response.header_value("retry-after")
        hint = f"Retry-After={delay}" if delay else "no Retry-After"
        raise RuntimeError(f"Navigation stopped at {url}: HTTP 429; {hint}")
    if not response or response.status != 200 or page.url != url:
        raise RuntimeError(f"Navigation stopped: HTTP {response.status if response else 'unknown'}")


def read_page(page, url: str, selector: str) -> str:
    navigate(page, url)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if page.url != url:
            raise RuntimeError("Unexpected navigation")
        text = page.locator("body").inner_text(timeout=3000).casefold()
        if any(marker in text for marker in (
            "действия блокированы", "доступ ограничен", "подтвердите, что вы не робот",
            "проверка браузера", "captcha", "access denied",
        )):
            raise RuntimeError("Provider verification or refusal")
        if page.locator(selector).count() and (
            ("₽" in text and page.locator("h1.bidName").count()) if "GoodsView" in url
            else ("руб" in text or "лот" in text)
        ):
            html = page.content()
            if page.url == url:
                return html
        page.wait_for_timeout(400)
    raise RuntimeError("Lot did not render within 25 seconds")


def parse_home(pages: dict[str, str]) -> dict:
    # Feed only this isolated public session to the local ingestion container.
    result = subprocess.run(
        ["docker", "exec", "-i", "bankrotai-home-ingestion-worker", "python", "-m",
         "bankrotai.connectors.etp_sources.chrome_cards", "--stdin"],
        input=json.dumps(pages).encode(), stdout=subprocess.PIPE, timeout=45, check=True,
    )
    return json.loads(result.stdout)["lots"][0]


def fetch(url: str, *, home: bool = False) -> dict:
    from playwright.sync_api import sync_playwright

    plan = targets(url)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=False)
        try:
            context = browser.new_context(accept_downloads=False, service_workers="block")
            pages = {}
            for target, selector in plan:
                page = context.new_page()
                pages[target] = read_page(page, target, selector)
                page.close()
                if target != url:
                    procedure = electro_torgi.parse_procedure(pages[target], url=target)
                    if url not in {lot.url for lot in procedure.lots}:
                        raise ValueError("Lot not in procedure")
            return parse_home(pages) if home else parse_pages(pages)[0]
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--home", action="store_true", help="Parse in the local home ingestion container")
    args = parser.parse_args()
    print(json.dumps({"safe_for_archival": False, "lot": fetch(args.url, home=args.home)},
                     default=str, ensure_ascii=False, indent=2))
