"""Revalidate a two-source Chrome capture in the home worker before a scoped write."""
from __future__ import annotations

import asyncio
import json
import sys
from collections import Counter

from bankrotai.connectors.etp_sources import electro_torgi as et
from bankrotai.connectors.etp_sources import sberbank_ast_contract as sber
from bankrotai.connectors.etp_sources import sberbank_ast_detail as detail
from bankrotai.connectors.etp_sources.integration import _merge_detail


def verified_sber(data, issues):
    listings = {}
    number: int | None = 1
    while number:
        batch = sber.parse_catalogue_page(data["catalog"][str(number)], page=number)
        for lot in batch.lots:
            if lot.external_id in listings:
                raise ValueError("Duplicated catalogue identity")
            listings[lot.external_id] = lot
        number = batch.next_page
    for key in dict.fromkeys([*listings, *data["keys"]]):
        try:
            lot = detail.parse_goods_card(data["cards"][key], external_id=key)
            if key in listings:
                listing = listings[key]
                if (listing.auction_status == "closed" and lot.auction_status in ("scheduled", "active")):
                    raise ValueError("Contradictory status")
                # A period ending is not itself proof that the auction closed.
                # Preserve the independently verified catalogue stage in that case.
                if lot.category == "other" and listing.raw_data.get("property_branch_group") == sber.REAL_ESTATE_BRANCH:
                    lot.category = listing.category
                lot = _merge_detail(listing, lot, version=2)
            if lot.auction_status == "unknown":
                raise ValueError("Unverified status")
            if lot.current_price is None or lot.current_price <= 0:
                raise ValueError("Unverified current price")
            lot.raw_data["chrome_verified"] = True
            yield lot
        except (KeyError, ValueError) as exc:
            issues[key] = str(exc)[:180]


def verified_electro(data, issues):
    for name, html in data.items():
        parts = name.split("-")
        if len(parts) != 3:
            continue
        parent = f"https://{et.HOST}/{parts[0]}/{parts[1]}"
        url = f"{parent}/lots/{parts[2]}"
        try:
            procedure = et.parse_procedure(data["-".join(parts[:2])], url=parent, active_only=True)
            lot = et.parse_individual_lot(html, url=url, procedure=procedure)
            if lot.category in {"vehicle", "equipment", "debt", "claim", "receivables"}:
                continue
            if lot.current_price is None:
                raise ValueError("No current period confirmed")
            lot.raw_data["chrome_verified"] = True
            yield lot
        except (KeyError, ValueError) as exc:
            issues[name] = str(exc)[:180]


async def write(source, lots, pages, issues, partial):
    from bankrotai import tasks
    from bankrotai.db import utc_now
    from bankrotai.services.ingestion import NationwideIngestionService
    from bankrotai.services.ingestion_models import SourceSyncResult
    from redis import Redis

    if tasks._source_is_paused(source) or not lots or any(l.source_system != source for l in lots):
        raise ValueError("Empty, paused or mixed source")
    service = NationwideIngestionService(tasks.SessionLocal)
    run = service.create_run(triggered_by="chrome_operator", trigger_type="manual_chrome", total_sources=1)
    result = SourceSyncResult(source_system=source, pages_scanned=pages)
    result.items_failed = len(issues)
    started = utc_now()
    claimed = False
    try:
        service._mark_run_running(run)
        claimed = True
        service._upsert_source_run(run, result, started_at=started)
        await service._persist_page(run, result, lots)
        result.status = "partial" if partial or issues or result.quarantined_records else "success"
    except Exception as exc:
        result.status = "failed"
        result.error = str(exc)[:400]
        raise
    finally:
        if claimed:
            service._finalize_run(run, {"status": result.status, "sources": [service._result_payload(result)]})
            service._upsert_source_run(run, result, started_at=started, finished_at=utc_now())
    if result.status == "success":
        service._record_source_resilience_outcome(result)
    print(run, result.status, "seen", result.items_seen, "inserted", result.items_inserted,
          "updated", result.items_updated, "unchanged", result.items_unchanged,
          "rejected", result.items_rejected, "quarantine", result.quarantine_reasons)
    if result.items_inserted or result.items_updated:
        with Redis.from_url(tasks.settings.redis_url) as cache:
            tasks._mark_map_dirty(cache)


def main(payload):
    issues: dict[str, str] = {}
    source = payload["source"]
    parse = {sber.SOURCE_ID: verified_sber, et.SOURCE: verified_electro}[source]
    lots = list(parse(payload["data"], issues))
    print(source, len(lots), Counter(lot.auction_status for lot in lots), "issues", issues, flush=True)
    if payload["apply"]:
        asyncio.run(write(source, lots, payload["pages"], issues, payload["partial"]))


if __name__ == "__main__":
    main(json.load(sys.stdin))
