from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from bankrotai.connectors.base import AuctionConnector, ConnectorPage
from bankrotai.domain import NormalizedLot
from bankrotai.scraper_contracts import TBankrotSearchFilters
from bankrotai.tbankrot_detail import tbankrot_detail_id


class TBankrotConnector(AuctionConnector):
    source_id = "tbankrot.ru"
    safe_for_reconciliation = False
    capabilities = frozenset({"search", "detail_enrichment"})
    detail_enrichment_version = 8
    compatible_detail_enrichment_versions = frozenset({6, 7, 8})

    def __init__(self) -> None:
        from bankrotai.scrapers import TBankrotClient

        self.client = TBankrotClient()

    async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
        normalized = filters if isinstance(filters, TBankrotSearchFilters) else TBankrotSearchFilters(**filters)
        if cursor:
            normalized = replace(normalized, page=max(1, int(cursor)))
        lots, metadata = await asyncio.to_thread(self.client.search_filtered_lots, normalized)
        next_cursor = str(normalized.page + 1) if metadata.get("has_more") else None
        return ConnectorPage(items=lots, next_cursor=next_cursor, metadata=metadata)


    async def enrich_lot(self, lot: NormalizedLot) -> NormalizedLot:
        """Fill missing source-backed fields without requiring every listing to hit detail."""
        if lot.lot_url:
            url_id = tbankrot_detail_id(lot.lot_url)
            if url_id is None or lot.external_id != f"tbankrot:{url_id}":
                raise ValueError("TBankrot detail identity mismatch")
        raw = lot.raw_data if isinstance(lot.raw_data, dict) else {}
        listing_complete = (
            bool(lot.address and (lot.cadastral_number or raw.get("cadastral_numbers")))
            and lot.start_price is not None
            and lot.application_deadline is not None
            and lot.auction_at is not None
            and lot.auction_status not in {"", "unknown"}
        )
        if listing_complete:
            raw.update({
                "detail_enrichment_status": "success",
                "detail_enrichment_version": self.detail_enrichment_version,
                "detail_enrichment_skipped": "listing_complete",
            })
            lot.raw_data = raw
            return lot
        if not lot.lot_url:
            raw["detail_enrichment_status"] = "failed"
            lot.raw_data = raw
            return lot

        fields = await asyncio.to_thread(self.client.fetch_detail_fields, lot.lot_url)
        if fields.get("detail_identity_verified") is not True or fields.get("detail_external_id") != lot.external_id:
            raise ValueError("TBankrot detail lacks independent exact-lot identity")
        if fields.get("detail_identity_verified"):
            from bankrotai.logic import classify_category
            from bankrotai.services.asset_category import explicit_nonproperty_category
            lot.title = fields.get("title") or lot.title
            lot.description = fields.get("description") or lot.description
            lot.address = fields.get("address") or lot.address
            numbers = fields.get("cadastral_numbers") or []
            if numbers:
                lot.cadastral_number = numbers[0] if len(numbers) == 1 else None
                raw["cadastral_numbers"] = numbers
            # The heading can describe the location of a timber sale as
            # land. Only the exact detail's primary asset description wins.
            lot.category = (
                "commodity" if explicit_nonproperty_category(fields.get("description") or "") == "commodity"
                else classify_category(lot.title, lot.description)
            )
            raw["detail_identity_verified"] = True
            raw["detail_external_id"] = fields["detail_external_id"]
        if fields.get("start_price") is not None:
            lot.start_price = fields["start_price"]
        rejected_current_price = None
        if fields.get("current_price") is not None:
            lot.current_price = fields["current_price"]
        elif (
            fields.get("auction_step_amount") is not None
            and fields.get("start_price") is not None
            and lot.current_price == fields["auction_step_amount"]
            and lot.current_price != fields["start_price"]
        ):
            # Bound to this exact card's expressly labelled step, matching
            # the legacy selector error. Missing evidence alone clears nothing.
            rejected_current_price = lot.current_price
            lot.current_price = None
        for name in ("auction_step_amount", "deposit_amount"):
            if fields.get(name) is not None:
                setattr(lot, name, fields[name])
        for name in ("application_start_at", "deposit_deadline", "published_at"):
            if fields.get(name) is not None:
                setattr(lot, name, fields[name])
        if fields.get("application_deadline") is not None:
            lot.application_deadline = fields["application_deadline"]
        if fields.get("auction_at") is not None:
            lot.auction_at = fields["auction_at"]
        if fields.get("auction_status") not in {None, "", "unknown"}:
            lot.auction_status = str(fields["auction_status"])
        if lot.application_deadline or lot.auction_at:
            lot.auction_timezone = "Europe/Moscow"
        images = fields.get("image_urls") or []
        if images:
            raw["image_urls"] = list(dict.fromkeys([*raw.get("image_urls", []), *images]))
        raw.update({
            "detail_enrichment_status": "success",
            "detail_enrichment_version": self.detail_enrichment_version,
            "detail_source_url": fields.get("detail_url"),
            "detail_start_price_verified": fields.get("start_price") is not None,
            "detail_current_price_verified": fields.get("current_price") is not None,
            "detail_current_price_rejected_as_auction_step": rejected_current_price,
            "detail_status_verified": fields.get("auction_status") not in {None, "", "unknown"},
            "detail_dates_verified": bool(
                fields.get("application_deadline") or fields.get("auction_at")
            ),
        })
        lot.raw_data = raw
        lot.detail_level = "detail"
        return lot
