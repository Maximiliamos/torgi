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


def read_page(page, url: str, selector: str) -> str:
    page.route("**/*", lambda route: route.abort() if (
        route.request.is_navigation_request() and route.request.url != url
    ) else route.continue_())
    response = page.goto(url, wait_until="domcontentloaded", timeout=35000)
    if not response or response.status != 200 or page.url != url:
        raise RuntimeError(f"Navigation stopped: HTTP {response.status if response else 'unknown'}")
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
