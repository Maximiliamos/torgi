"""Resume a limited Electro catalogue scan in a single Chrome context."""
from __future__ import annotations

import os
import subprocess
import uuid
from datetime import datetime
from pathlib import Path

from bankrotai.connectors.etp_sources import electro_torgi as et
from bankrotai.connectors.etp_sources.chrome_live import navigate
from bankrotai.services.electro_torgi_provider_policy import ROBOTS_URL, RobotsPolicy

_QUOTA = """
import sys,time
from bankrotai.services.electro_torgi_durable_quota import reserve_request,finish_request
from bankrotai.tasks import _source_is_paused
token,op,value=sys.argv[1:]
def check():
    if _source_is_paused("electro-torgi.ru"):
        raise RuntimeError("Source paused")
if op=="reserve":
    reserve_request(token,float(value),deadline=time.monotonic()+35,access_check=check)
else:
    finish_request(token,refused=op=="refused",retry_after=int(value))
"""


def quota(token, op, value):
    subprocess.run(["docker", "exec", "bankrotai-home-ingestion-worker", "python",
                    "-c", _QUOTA, token, op, str(value)], check=True)


def vehicle_only(obs) -> bool:
    return len(obs.candidate_categories) == obs.lot_count and all(
        category == "vehicle" for category in obs.candidate_categories
    )


def collect_electro(context, folder: Path) -> None:
    approval = datetime.fromisoformat(os.environ["ELECTRO_TORGI_BROWSER_ACCESS_APPROVED_AT"])
    if not approval.tzinfo:
        raise ValueError("Missing approval timezone")
    folder.mkdir(parents=True, exist_ok=True)

    def download(url, name):
        path = folder / name
        if url != ROBOTS_URL:
            policy.require(url)
            if path.exists():
                return path.read_text(encoding="utf-8")
        page = context.new_page()
        token = uuid.uuid4().hex
        refused = True
        delays: list[int] = []
        def observe(response):
            if response.status == 429:
                from bankrotai.services.electro_torgi_access import retry_after_seconds
                delays.append(retry_after_seconds(response.header_value("retry-after")) or 0)
        page.on("response", observe)
        quota(token, "reserve", approval.timestamp())
        try:
            navigate(page, url)
            text = page.locator("body").inner_text(timeout=8000)
            if any(label in text.lower() for label in ("проверка браузера", "доступ ограничен", "captcha")):
                raise RuntimeError("Provider verification required")
            html = text if url == ROBOTS_URL else page.content()
            if page.url != url:
                raise RuntimeError("Unexpected navigation")
            refused = False
            tmp = path.with_suffix(".tmp")
            tmp.write_text(html, encoding="utf-8")
            tmp.replace(path)
            print("received", name, flush=True)
            return html
        finally:
            quota(token, "refused" if refused else "done", max(delays, default=0))
            page.close()

    policy = RobotsPolicy(download(ROBOTS_URL, "robots.txt").encode())
    number = 1
    while number <= 1000:
        url = et.LISTING_URL + (f"&page={number}" if number > 1 else "")
        data = download(url, f"list-{number}.html")
        batch = et.parse_catalogue_page(data, url=url, page=number)
        print("catalog", number, len(batch.procedures), flush=True)
        for obs in sorted(batch.procedures, key=lambda x: not any(
                category in {"land", "real_estate", "apartment", "house"} for category in x.candidate_categories)):
            if vehicle_only(obs):
                print("vehicle", obs.identity, flush=True)
                continue
            if not obs.identity.startswith(("/oaof/", "/otpp/", "/oacf/", "/ocof/")):
                print("unsupported", obs.identity, flush=True)
                continue
            parent = "https://" + et.HOST + obs.identity
            name = obs.identity.strip("/").replace("/", "-")
            try:
                procedure = et.parse_procedure(download(parent, name+".html"), url=parent, expected=obs, active_only=True)
                for lot in procedure.lots:
                    if et.classify_etp_category(lot.title) == "vehicle":
                        continue
                    source = download(lot.url, name+"-"+lot.native_id+".html")
                    try:
                        parsed = et.parse_individual_lot(source, url=lot.url, procedure=procedure)
                    except et.ElectroCatalogueError as exc:
                        print("invalid", name, lot.native_id, str(exc), flush=True)
                        continue
                    print(parsed.external_id, parsed.category, parsed.current_price, flush=True)
            except et.ElectroCatalogueError as exc:
                print("invalid", name, str(exc), flush=True)
        if not batch.next_page:
            break
        number = batch.next_page
