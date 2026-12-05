"""Strict discovery and per-lot traversal for scheduled Fedresurs imports.

Use only observed public GET endpoints and ordinary catalogue filters.
A capped, drifting or incomplete catalogue must fail, not certify coverage.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any
from uuid import UUID

from bankrotai.connectors.base import ConnectorPage
from bankrotai.connectors.registry.fedresurs_public import FedresursPublicError
from bankrotai.domain import NormalizedLot

if TYPE_CHECKING:
    from bankrotai.connectors.registry.fedresurs_public import (
        FedresursBiddingsConnector, FedresursBiddingsFilters,
    )

PAGE_SIZE = 15
CATALOGUE_CAP = 10_000
BATCH_PROCEDURES = 10


def _guid(row: dict[str, Any]) -> str:
    try:
        return str(UUID(str(row.get("guid"))))
    except ValueError as exc:
        raise FedresursPublicError("Invalid catalogue bidding GUID") from exc


def _catalogue_page(
    connector: FedresursBiddingsConnector, params: dict[str, Any], offset: int,
) -> tuple[list[dict[str, Any]], int]:
    return connector._page(connector._get("biddings", {**params, "limit": PAGE_SIZE, "offset": offset}))


def _collect(
    connector: FedresursBiddingsConnector, params: dict[str, Any],
    first: tuple[list[dict[str, Any]], int],
) -> tuple[dict[str, dict[str, Any]], int]:
    rows, total = first
    if total >= CATALOGUE_CAP:
        raise FedresursPublicError("Fedresurs catalogue partition is capped; completeness unverified")
    result: dict[str, dict[str, Any]] = {}
    pages = 1
    offset = 0
    while True:
        if len(rows) != min(PAGE_SIZE, total - offset):
            raise FedresursPublicError("Incomplete Fedresurs catalogue page")
        for row in rows:
            guid = _guid(row)
            if guid in result:
                raise FedresursPublicError("Repeated Fedresurs bidding across catalogue pages")
            result[guid] = row
        offset += len(rows)
        if offset == total:
            return result, pages
        rows, found = _catalogue_page(connector, params, offset)
        pages += 1
        if found != total:
            raise FedresursPublicError("Fedresurs catalogue changed during discovery; retry required")


def discover(
    connector: FedresursBiddingsConnector, filters: FedresursBiddingsFilters,
) -> tuple[list[dict[str, Any]], int]:
    if filters.region_code or filters.search_text or filters.price_min is not None or filters.price_max is not None or filters.trade_type != "all" or filters.include_closed:
        raise ValueError("Full Fedresurs scan requires the unfiltered active catalogue")
    params = {"onlyAvailableToParticipate": "true"}
    first = _catalogue_page(connector, params, 0)
    total = first[1]
    if total < CATALOGUE_CAP:
        inventory, pages = _collect(connector, params, first)
        return list(inventory.values()), pages
    # The nationwide search window is limited. The public region filter can
    # partition it, but a union alone is not proof: compare to the unfiltered
    # reported total and refuse an ambiguous count exactly at the cap.
    if total == CATALOGUE_CAP:
        raise FedresursPublicError("Nationwide reported count equals search cap; true total unverified")
    regions = connector._get_regions()
    codes = sorted({str(row.get("code")) for row in regions if str(row.get("code", "")).isdigit()})
    if not codes:
        raise FedresursPublicError("Fedresurs region reference is empty")
    inventory = {}
    pages = 1
    for code in codes:
        regional = {**params, "regionCode": code}
        found, checked = _collect(connector, regional, _catalogue_page(connector, regional, 0))
        pages += checked
        inventory.update(found)
    if len(inventory) != total or not {_guid(row) for row in first[0]} <= inventory.keys():
        raise FedresursPublicError("Regional union does not cover the reported nationwide catalogue")
    if _catalogue_page(connector, params, 0)[1] != total:
        raise FedresursPublicError("Nationwide catalogue changed during discovery")
    return list(inventory.values()), pages + 1


def individual_rows(
    connector: FedresursBiddingsConnector, guid: str,
) -> Iterator[dict[str, Any]]:
    offset = 0
    expected: int | None = None
    seen: set[int] = set()
    while True:
        rows, found = connector._page(connector._get(f"biddings/{guid}/lots", {"limit": PAGE_SIZE, "offset": offset}))
        if expected is None:
            expected = found
        if found != expected or len(rows) != min(PAGE_SIZE, found - offset):
            raise FedresursPublicError("Incomplete or drifting Fedresurs individual-lot page")
        for row in rows:
            number = row.get("number")
            if type(number) is not int or number < 1 or number in seen:
                raise FedresursPublicError("Invalid or repeated Fedresurs individual lot number")
            seen.add(number)
            yield row
        offset += len(rows)
        if offset == found:
            if not seen:
                raise FedresursPublicError("Fedresurs bidding has no individual lots")
            return


def search_batch(
    connector: FedresursBiddingsConnector, filters: FedresursBiddingsFilters, cursor: str | None,
) -> ConnectorPage:
    if connector._nationwide_rows is None:
        connector._nationwide_rows, _ = discover(connector, filters)
    rows = connector._nationwide_rows
    if cursor is not None and (not cursor.isdigit() or int(cursor) < 1 or int(cursor) >= len(rows)):
        raise ValueError("Invalid Fedresurs nationwide cursor")
    offset = int(cursor or 0)
    selected = rows[offset:offset + BATCH_PROCEDURES]
    items: list[NormalizedLot] = []
    for bidding in selected:
        guid = _guid(bidding)
        card = connector._get(f"biddings/{guid}")
        items.extend(connector._normalize(guid, bidding, card, lot) for lot in individual_rows(connector, guid))
    next_offset = offset + len(selected)
    next_cursor = str(next_offset) if next_offset < len(rows) else None
    return ConnectorPage(items, next_cursor, {
        "progress_current": next_offset, "progress_total": len(rows),
        "total_biddings": len(rows), "catalogue_lots": len(items),
        "has_more": next_cursor is not None, "next_cursor": next_cursor,
        "complete_source_inventory": False, "archival_enabled": False,
        "pages_fetched": max(1, len(selected)),
    })
