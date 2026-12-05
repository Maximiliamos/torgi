"""Public online-search payloads and bounded Fedresurs source operations."""
from __future__ import annotations

import asyncio

from fastapi import HTTPException

from bankrotai.connectors.registry.fedresurs_public import (
    FedresursBiddingsConnector, FedresursBiddingsFilters, FedresursPublicError,
)
from bankrotai.domain import NormalizedLot


def normalized_lot_to_dict(lot: NormalizedLot) -> dict:
    return {
        "external_id": lot.external_id,
        "source": lot.source,
        "source_system": lot.source_system,
        "title": lot.title,
        "description": lot.description,
        "category": lot.category,
        "region_slug": lot.region_slug,
        "region_name": lot.region_name,
        "address": lot.address,
        "cadastral_number": lot.cadastral_number,
        "area": lot.area,
        "start_price": lot.start_price,
        "current_price": lot.current_price,
        "auction_status": lot.auction_status,
        "lot_url": lot.lot_url,
        "source_url": lot.source_url,
        "detail_level": lot.detail_level,
        "published_at": lot.published_at.isoformat() if lot.published_at else None,
        "raw_data": lot.raw_data,
    }


async def search_fedresurs_public(
    *, search: str, region: str, price_min: float | None, price_max: float | None,
    page_size: int, include_closed: bool, cursor: str | None, page: int,
) -> tuple[list[NormalizedLot], dict]:
    if page > 1 and cursor is None:
        raise HTTPException(status_code=422, detail="Fedresurs continuation requires a source cursor")
    connector = FedresursBiddingsConnector(timeout=(1.5, 2.0), request_budget_seconds=6)
    try:
        region_code = await asyncio.to_thread(connector.resolve_region, region)
        filters = FedresursBiddingsFilters(
            region_code=region_code, search_text=search, page_size=min(page_size, 15),
            price_min=price_min, price_max=price_max, include_closed=include_closed,
        )
        result = await connector.search(filters, cursor)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result.items, result.metadata


def refresh_fedresurs_lot(external_id: str) -> NormalizedLot:
    try:
        return FedresursBiddingsConnector(timeout=(2, 5), request_budget_seconds=7).fetch_lot_sync(external_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid Fedresurs lot identity") from exc
    except FedresursPublicError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
