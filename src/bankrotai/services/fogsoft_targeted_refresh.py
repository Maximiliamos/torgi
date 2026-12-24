"""One explicitly authorized acceptance catalogue; never run global reconciliation."""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
import json
import os
import re
import time

from sqlalchemy import select

from bankrotai.connectors.base import AuctionConnector, ConnectorPage
from bankrotai.connectors.etp_sources.common import EtpSearchFilters
from bankrotai.connectors.registry import connector_registry
from bankrotai.core import get_settings
from bankrotai.db import AppSetting, LotSyncRun, SessionLocal
from bankrotai.services.ingestion import NationwideIngestionService, SourceSyncSpec
from bankrotai.services.ingestion_quarantine import normalized_lot_rejection_reason
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
from bankrotai.services.source_eligibility_evidence import exclusion_reason
from bankrotai.services.source_resilience import source_circuit_blocks, source_global_network_blocks


SOURCES = ("zakazrf.ru", "utender.ru")
MAX_PAGES = 30
MAX_LOTS = 500
MAX_IDLE_WAIT_SECONDS = 1500
IDLE_POLL_SECONDS = 5


class DurableRunBusyError(RuntimeError):
    """The existing durable run must conclude before a targeted operation."""


def check_operator_window(source: str) -> None:
    if source not in SOURCES:
        raise ValueError("Unsupported source")
    with SessionLocal() as session:
        relevant = {"catalogue_paused", f"source_paused:{source}", f"source_retired:{source}"}
        states = session.scalars(select(AppSetting).where(AppSetting.key.in_(relevant))).all()
        if any(str(s.value).strip().lower() in {"1", "true", "yes", "on"} for s in states):
            raise RuntimeError("Explicit source/catalogue hold")
        if source_circuit_blocks(session, source) or source_global_network_blocks(session):
            raise RuntimeError("Provider/network circuit is open")
        if session.scalar(select(LotSyncRun.id).where(LotSyncRun.status.in_(("queued", "running"))).limit(1)):
            # An expired lease is still an unresolved run. No repair is included
            # in this targeted operation.
            raise DurableRunBusyError("Another durable run is queued/running; do not clear its lease")


async def wait_for_operator_window(source: str, *, timeout_seconds: int = 0) -> None:
    """Read-only bounded polling; never clear a lease or bypass a safety gate."""
    if not 0 <= timeout_seconds <= MAX_IDLE_WAIT_SECONDS:
        raise ValueError(f"Idle wait must be between 0 and {MAX_IDLE_WAIT_SECONDS} seconds")
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            check_operator_window(source)
            return
        except DurableRunBusyError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            await asyncio.sleep(min(IDLE_POLL_SECONDS, remaining))


async def probe_catalogue(source: str) -> tuple[list[ConnectorPage], dict]:
    connector = connector_registry.create(source)
    from bankrotai.connectors.etp_sources.acceptance import configure
    configure(connector, source)
    pages: list[ConnectorPage] = []
    seen: set[str] = set()
    counts = dict(observed=0, property_lots=0, rejected_nonproperty=0, missing_dates=0)
    cursor = None
    for _ in range(MAX_PAGES):
        check_operator_window(source)
        page = await connector.search(EtpSearchFilters(page=1), cursor)
        if page.metadata.get("source_scope") != "fogsoft_acceptance_v1" or page.metadata.get("catalogue_pagination") not in {"more", "terminal"}:
            raise RuntimeError("Unproven acceptance catalogue pagination")
        ids = [lot.external_id for lot in page.items]
        if len(set(ids)) != len(ids) or seen.intersection(ids) or len(seen) + len(ids) > MAX_LOTS:
            raise RuntimeError("Repeated identities or bounded probe limit exhausted")
        seen.update(ids)
        details = []
        for lot in page.items:
            await asyncio.sleep(2)
            check_operator_window(source)
            # Exact detail, including nonproperty lots. No reference to the DB
            # and no credentials. Prevent misleading fallback on a failed card.
            detail = await connector.enrich_lot(lot)
            if (normalized_lot_rejection_reason(detail, expected_source=source)
                    or not detail.raw_data.get("detail_identity_verified")
                    or not detail.raw_data.get("detail_status_verified")
                    or detail.auction_status != "active"):
                raise RuntimeError("Detail validation failed")
            if is_sale_real_estate_lot(detail):
                counts["property_lots"] += 1
                if (detail.application_start_at is None or detail.application_deadline is None
                        or (":public-offers-" not in detail.external_id and detail.auction_at is None)):
                    counts["missing_dates"] += 1
            elif exclusion_reason(detail):
                counts["rejected_nonproperty"] += 1
            else:
                raise RuntimeError(f"Detail category remains unresolved: {detail.external_id}, "
                                   f"structured_classifier={detail.raw_data.get('structured_property_classifier')!r}")
            details.append(detail)
        counts["observed"] += len(details)
        pages.append(ConnectorPage(items=details, next_cursor=page.next_cursor, metadata=deepcopy(page.metadata)))
        cursor = page.next_cursor
        if cursor is None and page.metadata.get("catalogue_pagination") == "terminal":
            return pages, counts
        if cursor is None:
            raise RuntimeError("Unproven last page")
        await asyncio.sleep(2)
    raise RuntimeError("Catalogue page bound reached without terminal evidence")


class CapturedConnector(AuctionConnector):
    safe_for_reconciliation = False

    def __init__(self, source: str, pages: list[ConnectorPage]):
        self.source_id = source
        self.pages = pages

    async def search(self, filters, cursor=None):
        index = 0 if cursor is None else int(cursor) - 1
        if index < 0 or index >= len(self.pages):
            raise RuntimeError("Captured page outside verified walk")
        return deepcopy(self.pages[index])


class TargetedIngestion(NationwideIngestionService):
    async def _run_active(self, run_id, specs):
        if len(specs) != 1 or specs[0].source_id not in SOURCES or specs[0].reconcile_missing:
            raise ValueError("Expected exactly one non-archiving FogSoft specification")
        result = await self._sync_source(run_id, specs[0])
        return {"status": result.status, "sources": [self._result_payload(result)],
                "expired_after_auction": 0, "profile": {}}


async def execute(source: str, *, apply: bool, expected_sha: str | None) -> dict:
    if apply and (get_settings().api_read_only or os.environ.get("FOGSOFT_TARGETED_APPROVAL") != "1"
                  or os.environ.get("FOGSOFT_BACKUP_VERIFIED") != "1"
                  or not expected_sha or not re.fullmatch(r"[a-f0-9]{40}", expected_sha)
                  or os.environ.get("BANKROTAI_DEPLOY_SHA") != expected_sha):
        raise PermissionError("Requires exact deployed trusted worker and operator/backup gates")
    started = time.monotonic()
    pages, counts = await probe_catalogue(source)
    evidence = {"source": source, "pages": len(pages), **counts, "catalogue_end": True}
    if not apply:
        return {**evidence, "writes": False}
    if counts["missing_dates"]:
        raise RuntimeError(f"Exact property dates still missing: {counts['missing_dates']}; no writes")
    if time.monotonic() - started > 1800:
        raise RuntimeError("Catalogue captures exceeded 30-minute freshness window")
    check_operator_window(source)
    service = TargetedIngestion(SessionLocal, connector_factory=lambda requested: CapturedConnector(requested, pages))
    spec = SourceSyncSpec(source, EtpSearchFilters(page=1), reconcile_missing=False,
                          max_batches=MAX_PAGES, require_source_end=True)
    run_id = service.create_run(triggered_by="manual-fogsoft-refresh", trigger_type="manual_fogsoft", total_sources=1)
    result = await service.run(run_id, (spec,))
    return {**evidence, "writes": True, "run_id": run_id, "result": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, choices=SOURCES)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-sha")
    parser.add_argument("--wait-only", action="store_true", help="Check gates without contacting sources")
    parser.add_argument("--wait-for-idle-seconds", type=int, default=0)
    args = parser.parse_args()
    if args.wait_only:
        if args.apply:
            parser.error("--wait-only cannot be combined with --apply")
        asyncio.run(wait_for_operator_window(args.source, timeout_seconds=args.wait_for_idle_seconds))
        print(json.dumps({"source": args.source, "idle_window": True, "writes": False}))
        return 0
    if args.wait_for_idle_seconds:
        parser.error("--wait-for-idle-seconds requires --wait-only")
    result = asyncio.run(execute(args.source, apply=args.apply, expected_sha=args.expected_sha))
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0 if (not args.apply or result["result"]["status"] == "success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
