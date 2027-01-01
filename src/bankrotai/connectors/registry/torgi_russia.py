from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from bankrotai.connectors.base import AuctionConnector, ConnectorPage
from bankrotai.scraper_contracts import TorgiRussiaSearchFilters
from bankrotai.regions import region_code_from_cadastral_number, region_code_from_text
from bankrotai.torgi_russia import PUBLIC_REGION_FILTER_IDS, TorgiRussiaClient, primary_cadastral_number
from bankrotai.torgi_russia_detail_fields import is_public_offer



class TorgiRussiaConnector(AuctionConnector):
    source_id = "torgi-russia.ru"
    safe_for_reconciliation = False
    # Revision 9 is for newly fetched observations. Keep v7/v8 under the
    # existing TTL to avoid a catalogue-wide burst of detail requests.
    detail_enrichment_version = 9
    compatible_detail_enrichment_versions = frozenset({7, 8, 9})
    # Listing-page price/status/photo changes do not invalidate stable detail
    # fields such as address/cadastral/procedure data. This also prevents the
    # new Next.js transport shape from forcing a mass detail refetch.
    detail_enrichment_on_listing_change = False
    capabilities = frozenset({"search", "detail_enrichment"})

    def __init__(self) -> None:
        self.client = TorgiRussiaClient()
        # The new public site caps an unsegmented search at 5,000 rows while
        # advertising substantially more active real-estate lots. regions[]
        # uses the site's verified internal sequential filter IDs.
        self._region_ids = list(PUBLIC_REGION_FILTER_IDS)
        self._active_region: int | None = None
        self._region_seen_ids: set[int | str] = set()
        self._region_raw_count = 0
        self._region_expected_total: int | None = None
        self._region_started_on_first_page = False

    @staticmethod
    def _decode_cursor(cursor: str | None) -> tuple[int, int]:
        if not cursor:
            return 0, 1
        if cursor.startswith("region:"):
            match cursor.split(":"):
                case ["region", region_index, page]:
                    return max(0, int(region_index)), max(1, int(page))
                case _:
                    raise ValueError(f"Invalid Torgi Russia cursor: {cursor}")
        # Compatibility with the short-lived unsegmented public-catalog cursor.
        return 0, max(1, int(cursor))

    async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
        normalized = (
            filters
            if isinstance(filters, TorgiRussiaSearchFilters)
            else TorgiRussiaSearchFilters(**filters)
        )
        retry = bool(cursor and cursor.startswith("region:") and cursor.endswith(":retry"))
        region_index, page = self._decode_cursor(cursor.removesuffix(":retry") if retry and cursor else cursor)
        if region_index >= len(self._region_ids):
            return ConnectorPage(
                items=[],
                next_cursor=None,
                metadata={"regions_complete": len(self._region_ids)},
            )

        region_id = self._region_ids[region_index]
        normalized = replace(normalized, page=page, region_id=region_id)
        lots, metadata = await asyncio.to_thread(self.client.search_lots, normalized)

        if self._active_region != region_id or page == 1:
            self._active_region = region_id
            self._region_seen_ids.clear()
            self._region_raw_count = 0
            self._region_expected_total = None
            self._region_started_on_first_page = page == 1

        page_ids = set(metadata.pop("catalogue_ids", [lot.external_id for lot in lots]))
        total = metadata.get("total")
        drift = total is not None and self._region_expected_total is not None and total != self._region_expected_total
        if self._region_seen_ids & page_ids and (not drift or page_ids <= self._region_seen_ids):
            raise RuntimeError("Torgi Russia repeated pagination identity within a region")
        self._region_seen_ids.update(page_ids)
        self._region_raw_count += metadata.get("catalogue_rows", len(lots))
        if total is not None:
            self._region_expected_total = total
        if drift:
            # Keep every observed lot, then replay just this region once. Even a
            # stable replay cannot certify that the whole walk was a snapshot.
            metadata["catalogue_pagination"] = "unknown"
            self._region_started_on_first_page = False
        if retry:
            metadata["region_walk_retry"] = True
            metadata["catalogue_pagination"] = "unknown"
        if (
            not metadata.get("has_more") and self._region_started_on_first_page
            and self._region_expected_total is not None
            and self._region_expected_total != self._region_raw_count
        ):
            raise RuntimeError(
                f"Torgi Russia regional catalogue is incomplete; region={region_id} "
                f"advertised={self._region_expected_total} observed={self._region_raw_count}"
            )

        if drift and not retry:
            next_cursor = f"region:{region_index}:1:retry"
        elif metadata.get("has_more"):
            next_cursor = f"region:{region_index}:{page + 1}" + (":retry" if retry else "")
        elif region_index + 1 < len(self._region_ids):
            next_cursor = f"region:{region_index + 1}:1"
        else:
            next_cursor = None

        metadata.update(
            {
                "region_index": region_index,
                "regions_total": len(self._region_ids),
                "region_id": region_id,
                "current_category": f"Регион {region_index + 1} из {len(self._region_ids)}",
                "progress_current": region_index + 1,
                "progress_total": len(self._region_ids),
            }
        )
        return ConnectorPage(items=lots, next_cursor=next_cursor, metadata=metadata)

    async def enrich_schedule(self, lot):
        return await self.enrich_lot(lot, schedule_only=True)

    async def enrich_lot(self, lot, *, schedule_only=False):
        html, page_url = await asyncio.to_thread(self.client.fetch_lot_page, lot.external_id)
        detail = self.client.parse_lot_page(html, page_url)
        if not detail.detail_identity_verified or detail.detail_external_id != lot.external_id:
            raise RuntimeError("Torgi Russia detail identity is unverified")
        # Do not publish a synthetic joint location when this exact card
        # supplies a single cadastre and an explicit address in different subjects.
        if detail.address and len(detail.cadastral_numbers) == 1:
            address_region = region_code_from_text(detail.address)
            cadastre_region = region_code_from_cadastral_number(detail.cadastral_numbers[0])
            if address_region and cadastre_region and address_region != cadastre_region:
                if not schedule_only:
                    raise ValueError("torgi_russia_exact_property_region_conflict")
                # The exact publication is verified. Quarantine both conflicting
                # property claims and any fallback listing location on this read.
                detail = replace(detail, address=None, cadastral_numbers=[], description=None,
                                 gis_torgi_url=None, etp_url=None, image_urls=[], auction_status=None)
                lot = replace(lot, address=None, cadastral_number=None, description="", raw_data={})
        raw = dict(lot.raw_data or {})
        listing_cadastres = raw.get("cadastral_numbers") or []
        raw.update(detail.as_dict())
        cadastres = detail.cadastral_numbers or listing_cadastres
        raw["cadastral_numbers"] = cadastres
        raw["property_address_evidence"] = "exact_detail" if detail.address else (
            "catalogue" if lot.address else "unobserved"
        )
        raw["property_cadastre_evidence"] = (
            "exact_detail" if detail.cadastral_numbers else "catalogue" if cadastres else "unobserved"
        )
        if detail.trade_form:
            raw["trade_form"] = detail.trade_form
            lot.auction_type = detail.trade_form[:100]
        raw["detail_enrichment_status"] = "success"
        raw["detail_enrichment_version"] = self.detail_enrichment_version
        lot.raw_data = raw
        lot.description = str(detail.description or lot.description)[:5000]
        lot.address = detail.address or lot.address
        lot.cadastral_number = primary_cadastral_number(cadastres)
        # A conflicting primary timeline must not silently fall back to
        # potentially older listing clocks.
        for field in ("application_start_at", "application_deadline", "auction_at"):
            value = None if field in detail.date_conflicts else getattr(detail, field) or getattr(lot, field)
            setattr(lot, field, value)
        if is_public_offer(detail.trade_form, lot.auction_type, raw.get("trade_type"), raw.get("trade_form")):
            lot.auction_at = None
            raw["auction_at"] = None
            raw["auction_at_applicable"] = False
        if (lot.application_start_at and lot.application_deadline
                and lot.application_start_at > lot.application_deadline):
            lot.application_start_at = lot.application_deadline = None
            raw["application_start_at"] = raw["application_deadline"] = None
            raw["date_conflicts"] = sorted(set(raw["date_conflicts"]) | {
                "application_start_at", "application_deadline",
            })
        if detail.auction_status not in {None, "", "unknown"}:
            lot.auction_status = detail.auction_status
        lot.procedure_number = detail.procedure_number or lot.procedure_number
        lot.auction_timezone = lot.auction_timezone or "Europe/Moscow"
        lot.detail_level = "detail"
        if not schedule_only:
            from bankrotai.services.exact_primary_nonproperty import verified_primary_nonproperty
            if verified_primary_nonproperty(lot) == "receivable":
                lot.category = "receivable"
        return lot
