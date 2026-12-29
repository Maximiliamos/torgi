"""Run one targeted Windows Chrome scan. The default verifies without writing."""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path

from bankrotai.connectors.etp_sources.chrome_collect import collect_sber
from bankrotai.connectors.etp_sources.chrome_electro import collect_electro
from bankrotai.services.electro_torgi_provider_policy import identified_user_agent

WORKER = ["docker", "exec", "-i", "bankrotai-home-ingestion-worker", "python"]
SBER = "sberbank-ast.ru"
ELECTRO = "electro-torgi.ru"


def payload(folder: Path, source: str, apply: bool) -> dict:
    if source == SBER:
        keys = json.loads((folder / "keys.json").read_text(encoding="utf-8"))["keys"]
        catalog = {p.stem.split("-")[1]: json.loads(p.read_text(encoding="utf-8"))
                   for p in folder.glob("catalog-*.json")}
        cards = {SBER + ":" + p.stem: json.loads(p.read_text(encoding="utf-8"))
                 for p in folder.glob("[0-9]*-*.json")}
        data = {"keys": keys, "catalog": catalog, "cards": cards}
        pages = len(catalog)
        partial = set(keys) != set(cards)
    elif source == ELECTRO:
        data = {p.stem: p.read_text(encoding="utf-8") for p in folder.glob("*.html")
                if not p.name.startswith("list-")}
        pages = len(list(folder.glob("list-*.html")))
        partial = True  # Never infer source-wide completeness from staged procedures.
    else:
        raise ValueError("Unexpected source")
    return {"source": source, "data": data, "apply": apply, "pages": pages, "partial": partial}


def collect(folder: Path, source: str) -> None:
    from playwright.sync_api import sync_playwright

    check = """import sys,json
from bankrotai.tasks import _source_is_paused, SessionLocal
from bankrotai.db import SourceLot
s=sys.argv[1]
if _source_is_paused(s):
    raise RuntimeError("Source paused")
with SessionLocal() as db:
    print(json.dumps([key for key, in db.query(SourceLot.external_id).filter_by(
        source_system=s,is_active=True,is_archived=False).order_by(SourceLot.external_id)]))
"""
    keys = json.loads(subprocess.check_output([*WORKER, "-c", check, source]))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=False)
        try:
            if source == SBER:
                collect_sber(browser.new_context(accept_downloads=False, service_workers="block"), folder, keys)
            elif source == ELECTRO:
                # Keep Chrome's native version/platform and append the crawler's public identity.
                page = browser.new_page()
                agent = page.evaluate("navigator.userAgent") + " " + identified_user_agent()
                page.close()
                context = browser.new_context(accept_downloads=False, service_workers="block", user_agent=agent)
                collect_electro(context, folder)
            else:
                raise ValueError("Unexpected source")
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=(SBER, ELECTRO))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--import-only", action="store_true")
    args = parser.parse_args()
    folder = args.directory / args.source
    if folder.exists() and any(
        time.time() - p.stat().st_mtime > 86400 for p in folder.iterdir()
    ):
        raise ValueError("Use a new capture directory after 24 hours")
    if not args.import_only:
        try:
            collect(folder, args.source)
        except subprocess.CalledProcessError:
            if args.source != ELECTRO or not list(folder.glob("*-*-*.html")):
                raise
            print("Collection stopped. Only verified individual documents will be processed.", flush=True)
    message = payload(folder, args.source, args.apply)
    subprocess.run([*WORKER, "-m", "bankrotai.connectors.etp_sources.chrome_import"],
                   input=json.dumps(message).encode(), check=True)


if __name__ == "__main__":
    main()
