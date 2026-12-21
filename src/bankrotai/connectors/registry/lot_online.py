from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from bankrotai.connectors.base import AuctionConnector, ConnectorPage, json_safe_value
from bankrotai.connectors.lot_online_dates import rad_no_separate_auction
from bankrotai.scraper_contracts import LotOnlineSearchFilters


class LotOnlineConnector(AuctionConnector):
    source_id = "lot-online.ru"
    safe_for_reconciliation = False
    detail_enrichment_version = 6
    compatible_detail_enrichment_versions = frozenset({5, 6})
    capabilities = frozenset({"search", "detail_enrichment"})

    def __init__(self) -> None:
        from bankrotai.scrapers import LotOnlineClient

        self.client = LotOnlineClient()

    async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
        normalized = filters if isinstance(filters, LotOnlineSearchFilters) else LotOnlineSearchFilters(**filters)
        if cursor:
            normalized = replace(normalized, page=max(1, int(cursor)))
        lots, metadata = await asyncio.to_thread(self.client.search_lots, normalized)
        next_cursor = str(normalized.page + 1) if metadata.get("has_more") else None
        return ConnectorPage(items=lots, next_cursor=next_cursor, metadata=metadata)

    async def enrich_lot(self, lot):
        detail = await asyncio.to_thread(self.client.fetch_detail_fields, lot.source_url or lot.lot_url or "",
                                         expected_external_id=lot.external_id)
        raw = dict(lot.raw_data or {})
        raw.pop("linked_date_outcome", None)
        raw.pop("sales_deferred", None)
        raw.update(json_safe_value(detail))
        raw["detail_observed_fields"] = [name for name in (
            "address", "description", "application_start_at", "application_deadline", "auction_at",
            "start_price", "current_price",
        ) if detail.get(name) not in (None, "")]
        raw["detail_enrichment_status"] = "success"
        raw["detail_enrichment_version"] = self.detail_enrichment_version
        lot.raw_data = raw
        lot.address = detail.get("address") or lot.address
        cadastral_numbers = detail.get("cadastral_numbers") or []
        if cadastral_numbers:
            lot.cadastral_number = cadastral_numbers[0] if len(set(cadastral_numbers)) == 1 else None
        lot.description = detail.get("description") or lot.description
        lot.start_price = detail.get("start_price")
        lot.current_price = detail.get("current_price")
        lot.application_start_at = detail.get("application_start_at") or lot.application_start_at
        lot.application_deadline = detail.get("application_deadline") or lot.application_deadline
        lot.auction_at = None if rad_no_separate_auction(detail.get("auction_type")) else (
            detail.get("auction_at") or lot.auction_at
        )
        lot.auction_type = detail.get("auction_type") or lot.auction_type
        lot.auction_timezone = lot.auction_timezone or "Europe/Moscow"
        lot.detail_level = "detail"
        return lot
