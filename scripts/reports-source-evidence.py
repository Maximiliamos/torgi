"""Collect bounded exact-report evidence; read the source gate, never write the DB."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, fields, MISSING
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import time
import os

from bankrotai.domain import NormalizedLot
from bankrotai.logic import classify_category
from bankrotai.services.reported_lot_repair import DEFAULT_REPORT_FIELDS
from bankrotai.services.source_access_guard import SourceAccessBlocked, require_source_access
from bankrotai.services.stale_status_review import status_observation


def baseline(report):
    values = {field.name: report.get(field.name) for field in fields(NormalizedLot)
              if field.default is MISSING and field.default_factory is MISSING}
    values.update(category=classify_category(report["title"], report["description"] or ""),
                  region_slug=report.get("region_code"), detail_level="search", raw_data={})
    for key in ("start_price", "current_price"):
        values[key] = float(values[key]) if values[key] is not None else None
    return NormalizedLot(**values)


async def fetch(report):
    source, eid = report["source_system"], report["external_id"]
    if source == "tbankrot.ru":
        from bankrotai.connectors.registry.tbankrot import TBankrotConnector
        lot = baseline(report)
        # Force a real exact-ID detail read even when the persisted fields look complete.
        lot.application_deadline = lot.auction_at = None
        connector = TBankrotConnector()
        lot = await connector.enrich_lot(lot)
        if not lot.raw_data.get("detail_identity_verified"):
            raise ValueError("TBankrot exact panel identity was not verified")
        lot.raw_data["repair_observed_fields"] = [
            "title", "description", "category", "address", "cadastral_number", "auction_status",
            *[name for name, marker in (("start_price", "detail_start_price_verified"),
                                       ("current_price", "detail_current_price_verified")) if lot.raw_data.get(marker)],
            *(["current_price"] if lot.raw_data.get("detail_current_price_rejected_as_auction_step") is not None else []),
            *[name for name in ("application_deadline", "auction_at") if getattr(lot, name) is not None],
        ]
        return lot
    if source == "torgi.gov.ru":
        from bankrotai.connectors.registry.torgi_gov import TorgiGovConnector
        return await TorgiGovConnector().fetch_lot(eid)
    if source == "bidexpert.ru":
        from bankrotai.connectors.registry.bidexpert import BidExpertConnector
        return await BidExpertConnector().fetch_lot(eid)
    if source == "m-ets.ru":
        from bankrotai.connectors.registry.mets_public import MetsConnector
        lot = await MetsConnector().fetch_lot(eid.removeprefix("m-ets.ru:"))
        if eid != "m-ets.ru:" + lot.external_id:
            raise ValueError("Legacy M-ETS identity mapping differs")
        lot.raw_data["verified_native_external_id"] = lot.external_id
        lot.external_id = eid
        return lot
    if source == "torgi-russia.ru":
        from bankrotai.connectors.registry.torgi_russia import TorgiRussiaConnector
        from bankrotai.torgi_russia import TorgiRussiaClient
        connector = TorgiRussiaConnector()
        html, url = connector.client.fetch_lot_page(eid)
        records = [item for item in TorgiRussiaClient._extract_public_lot_records(html, require_linked=False)
                   if str(item.get("id")) == eid.split(":", 1)[1]]
        if len(records) != 1:
            raise ValueError("Torgi Russia exact payload identity was not uniquely verified")
        lot = TorgiRussiaClient.parse_search_payload({"data": records})[0]
        # Reuse the just-observed exact page rather than requesting an unrelated snapshot.
        connector.client.fetch_lot_page = lambda _: (html, url)
        return await connector.enrich_lot(lot)
    if source == "lot-online.ru":
        from bankrotai.connectors.registry.lot_online import LotOnlineConnector
        lot = baseline(report)
        lot = await LotOnlineConnector().enrich_lot(lot)
        raw = lot.raw_data
        if raw.get("detail_identity_verified") is not True or raw.get("detail_external_id") != eid:
            raise ValueError("RAD exact detail identity was not verified")
        observed = set(raw.get("detail_observed_fields", ()))
        if raw.get("cadastral_numbers"):
            observed.add("cadastral_number")
        if not observed:
            raise ValueError("RAD exact publication offered no repairable fields")
        raw["repair_observed_fields"] = sorted(observed)
        return lot
    from bankrotai.connectors.etp_sources import SOURCE_CONNECTOR_TYPES
    connector = SOURCE_CONNECTOR_TYPES[source]()
    if source == "sistematorg.com" and eid.count(":") == 1:
        # Legacy procedure-only row is accepted only when exactly one numbered lot exists.
        from bankrotai.connectors.etp_sources.sistematorg_contract import parse_sistematorg_detail_lots
        trade = eid.split(":")[1]
        response = connector.client.fetch_detail(f"https://sistematorg.com/trade_view.php?trade_nid={trade}")
        lots = parse_sistematorg_detail_lots(response.content, detail_url=response.url)
        if len(lots) != 1:
            raise ValueError("Legacy Sistematorg procedure has multiple individual lots")
        lot = lots[0]
        lot.raw_data["verified_native_external_id"] = lot.external_id
        lot.external_id = eid
        return lot
    return await connector.fetch_lot(eid)


def mark_positive_observations(lot):
    raw = lot.raw_data
    if "repair_observed_fields" in raw:
        return
    observed = {key for key in DEFAULT_REPORT_FIELDS if getattr(lot, key) not in (None, "", [], {})}
    if status_observation(lot) == "unknown":
        observed.discard("auction_status")
    # An exact asset list is evidence even if it has no safe scalar cadastral representative.
    if raw.get("cadastral_numbers"):
        observed.add("cadastral_number")
    from bankrotai.services.bidexpert_gis_evidence import KEY, bidexpert_gis_notice
    if lot.source_system == "bidexpert.ru" and KEY in raw:
        lot.notice_number = bidexpert_gis_notice(raw, lot.source_system, lot.external_id)
        observed.add("notice_number")
    raw["repair_observed_fields"] = sorted(observed)


def select_reports(reports, *, first_report, last_report):
    if not 1 <= first_report <= last_report:
        raise ValueError("Expected an ascending positive report range")
    selected = {}
    for item in sorted(reports, key=lambda row: row["report_id"]):
        if not first_report <= item["report_id"] <= last_report:
            continue
        previous = selected.get(item["lot_id"])
        if previous and any(previous[key] != item[key] for key in ("source_system", "external_id")):
            raise ValueError("Conflicting publication identity in selected reports")
        selected[item["lot_id"]] = item
    if not selected or len(selected) > 100:
        raise ValueError("Unsafe exact report selection")
    return selected


def normalized_sha256(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def reusable_observations(items, selected, now):
    results = []
    seen = set()
    for item in items:
        lot_id = item.get("lot_id")
        expected = selected.get(lot_id)
        normalized = item.get("normalized")
        if expected is None or not isinstance(normalized, dict) or item.get("error"):
            continue
        keys = ("source_system", "external_id")
        if tuple(item.get(key) for key in keys) != tuple(expected[key] for key in keys):
            continue
        if tuple(normalized.get(key) for key in keys) != tuple(expected[key] for key in keys):
            continue
        try:
            age = now - datetime.fromisoformat(item["observed_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if (not timedelta(0) <= age <= timedelta(days=1)
                or normalized_sha256(normalized) != item.get("sha256")):
            continue
        if lot_id in seen:
            raise ValueError("More than one reusable observation for a publication")
        seen.add(lot_id)
        results.append(item)
    return results


def previously_refused_sources(items, selected):
    # --retry-failed reuses the same batch; it is not authorization to
    # recontact an access-refusing or rate-limiting provider in that batch.
    blocked = {"provider_http_401", "provider_http_403", "provider_http_429",
               "source_stopped_after_access_refusal"}
    return {
        item["source_system"] for item in items
        if item.get("error") in blocked
        and (expected := selected.get(item.get("lot_id"))) is not None
        and all(item.get(key) == expected[key] for key in ("source_system", "external_id"))
    }


def collect_observation(report, stopped_sources, *, access_guard=None):
    source = report["source_system"]
    result = {"lot_id": report["lot_id"], "source_system": source,
              "external_id": report["external_id"], "observed_at": datetime.now(timezone.utc).isoformat()}
    if source in stopped_sources:
        return {**result, "error": "source_stopped_after_access_refusal"}
    try:
        require_source_access(source, access_guard)
        lot = asyncio.run(fetch(report))
        if (lot.source_system, lot.external_id) != (source, report["external_id"]):
            raise ValueError("Exact source identity mismatch")
        mark_positive_observations(lot)
        result["normalized"] = asdict(lot)
        result["sha256"] = normalized_sha256(result["normalized"])
    except Exception as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if status is None and type(exc).__name__ in {"SourceAccessError", "HTTPError"}:
            match = re.search(r"\bHTTP\s+(401|403|429)\b", str(exc))
            status = int(match.group(1)) if match else None
        if isinstance(exc, SourceAccessBlocked) or status in {401, 403, 429}:
            stopped_sources.add(source)
            result["error"] = f"provider_http_{status}" if status in {401, 403, 429} else "source_access_gate"
        else:
            result["error"] = type(exc).__name__
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--first-report", type=int, default=1)
    parser.add_argument("--last-report", type=int, default=44)
    parser.add_argument("--public-tbankrot", action="store_true", help="Explicitly collect public fields without asserting authenticated completeness")
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args()
    reports = json.loads(Path(args.snapshot).read_text(encoding="utf-8-sig"))["items"]
    selected = select_reports(reports, first_report=args.first_report, last_report=args.last_report)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if args.public_tbankrot:
        os.environ.pop("TBANKROT_COOKIE_FILE", None)
    previous = json.loads(output.read_text(encoding="utf-8"))["items"] if args.retry_failed and output.exists() else []
    results = reusable_observations(previous, selected, datetime.now(timezone.utc))
    successful = {item["lot_id"] for item in results}
    stopped_sources = previously_refused_sources(previous, selected)

    def save_results():
        temp = output.with_name(output.name + ".tmp")
        temp.write_text(json.dumps({"database_writes": 0, "items": results}, ensure_ascii=False,
                                   indent=2, default=str), encoding="utf-8")
        temp.replace(output)
    for report in selected.values():
        if report["lot_id"] in successful:
            continue
        result = collect_observation(report, stopped_sources)
        print(json.dumps({key: result[key] for key in ("lot_id", "source_system", "error") if key in result}
                         | {"success": "normalized" in result}), flush=True)
        results.append(result)
        save_results()
        time.sleep(0.5)
    # Rewrite even when all observations were reused: drop any observations
    # outside the requested cohort from the file passed to the dry run.
    save_results()


if __name__ == "__main__":
    main()
