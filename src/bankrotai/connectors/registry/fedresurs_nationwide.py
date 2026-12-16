"""Resumable, non-reconciling public Fedresurs regional catalogue traversal."""
from __future__ import annotations

from collections import Counter
import hashlib
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from bankrotai.connectors.base import ConnectorPage
from bankrotai.connectors.registry.fedresurs_public import FedresursLotContentError, FedresursPublicError
from bankrotai.domain import NormalizedLot
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
from bankrotai.services.incremental_detail_cache import catalogue_fingerprint

if TYPE_CHECKING:
    from bankrotai.connectors.registry.fedresurs_public import (
        FedresursBiddingsConnector, FedresursBiddingsFilters,
    )

PAGE_SIZE = 15
CATALOGUE_CAP = 10_000
BATCH_PROCEDURES = 10
SLICE_SECONDS = 60 * 60
ACTIVE = {"onlyAvailableToParticipate": "true"}
# Old slices were collected while shares/heritage could be excluded. Replay
# them under the current property policy instead of certifying partial coverage.
# Eligibility/normalization changes must advance this semantic checkpoint version.
CHECKPOINT_VERSION = 6


def _guid(row: dict[str, Any]) -> str:
    try:
        return str(UUID(str(row.get("guid"))))
    except ValueError as exc:
        raise FedresursPublicError("Invalid catalogue bidding GUID") from exc


def _digest(values: list[str] | tuple[str, ...]) -> str:
    return hashlib.sha256("\n".join(values).encode()).hexdigest()


@dataclass
class CrawlState:
    regions: tuple[str, ...]
    scope: str
    witnesses: set[str]
    deadline: float
    rows: list[dict[str, Any]] | None = None
    loaded_region: int = -1
    manifest_digest: str | None = None
    resume_digest: str | None = None
    expected_cursor: str | None = None
    completed_procedures: int = 0
    quarantined_lots: int = 0
    region_counts: dict[str, int] = field(default_factory=dict)
    seen_procedures: dict[str, str] = field(default_factory=dict)


def _catalogue_page(
    connector: FedresursBiddingsConnector, params: dict[str, Any], offset: int,
) -> tuple[list[dict[str, Any]], int]:
    return connector._page(connector._get("biddings", {**params, "limit": PAGE_SIZE, "offset": offset}))


def _collect(
    connector: FedresursBiddingsConnector, params: dict[str, Any],
    first: tuple[list[dict[str, Any]], int],
) -> tuple[dict[str, dict[str, Any]], int]:
    # A live catalogue can gain a row while its pages are being read. Retry
    # discovery from zero, never accept shifted offsets as a complete manifest.
    for attempt in range(3):
        try:
            return _collect_once(connector, params, first)
        except FedresursPublicError as exc:
            if attempt == 2 or not str(exc).startswith(("Incomplete Fedresurs catalogue", "Repeated Fedresurs bidding", "Fedresurs catalogue changed")):
                raise
            first = _catalogue_page(connector, params, 0)
    raise AssertionError("unreachable")


def _collect_once(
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


def _types(connector: FedresursBiddingsConnector) -> dict[str, str]:
    rows = connector._request("reference-book/bidding-types")
    if not isinstance(rows, list):
        raise FedresursPublicError("Invalid Fedresurs bidding types")
    result = {str(row["code"]): str(row["name"]) for row in rows
              if isinstance(row, dict) and row.get("code") and row.get("name")}
    if not result or len(result) != len(rows):
        raise FedresursPublicError("Incomplete Fedresurs bidding type reference")
    return result


def prepare(connector: FedresursBiddingsConnector, filters: FedresursBiddingsFilters) -> dict[str, Any]:
    if filters.region_code or filters.search_text or filters.price_min is not None or filters.price_max is not None or filters.trade_type != "all" or filters.include_closed:
        raise ValueError("Full Fedresurs scan requires the unfiltered active catalogue")
    first = _catalogue_page(connector, ACTIVE, 0)
    if first[1] < CATALOGUE_CAP:
        inventory, pages = _collect(connector, ACTIVE, first)
        connector._nationwide_state = CrawlState(
            ("",), "nationwide_uncapped", set(), time.monotonic() + SLICE_SECONDS,
            rows=list(inventory.values()), loaded_region=0, manifest_digest=_digest(list(inventory)),
        )
        return {"pages": pages, "procedures": len(inventory)}
    reference = connector._get_regions()
    codes = tuple(sorted({str(row["code"]) for row in reference if str(row.get("code", "")).isdigit()}))
    if not codes or len(codes) != len(reference):
        raise FedresursPublicError("Invalid Fedresurs region reference")
    witnesses = {_guid(row) for row in first[0]}
    connector._nationwide_state = CrawlState(
        codes, "all_provider_regions", witnesses, time.monotonic() + SLICE_SECONDS,
    )
    return {"pages": 1, "regions": len(codes), "national_count_capped": True}


def _region_rows(
    connector: FedresursBiddingsConnector, code: str,
) -> dict[str, dict[str, Any]]:
    params = {**ACTIVE, **({"regionCode": code} if code else {})}
    first = _catalogue_page(connector, params, 0)
    if first[1] < CATALOGUE_CAP:
        return _collect(connector, params, first)[0]
    inventory: dict[str, dict[str, Any]] = {}
    for kind, name in _types(connector).items():
        scoped = {**params, "tradeType": kind}
        rows, _ = _collect(connector, scoped, _catalogue_page(connector, scoped, 0))
        if any(row.get("type") != name for row in rows.values()) or inventory.keys() & rows.keys():
            raise FedresursPublicError("Fedresurs trade type partition is not disjoint")
        inventory.update(rows)
    if len(inventory) < first[1] or not {_guid(row) for row in first[0]} <= inventory.keys():
        raise FedresursPublicError("Fedresurs type partitions do not cover observed regional window")
    return inventory


def _cursor(value: str | None) -> tuple[int, int]:
    if value is None:
        return 0, 0
    match = re.fullmatch(r"r:(\d{1,3}):(\d{1,6})", value)
    if not match:
        raise ValueError("Invalid Fedresurs nationwide cursor")
    return int(match[1]), int(match[2])


def restore(connector: FedresursBiddingsConnector, checkpoint: dict[str, Any]) -> str | None:
    state = connector._nationwide_state
    if not isinstance(state, CrawlState) or checkpoint.get("version") != CHECKPOINT_VERSION or checkpoint.get("scope") != state.scope:
        return None
    if checkpoint.get("regions_digest") != _digest(state.regions):
        return None
    try:
        cursor = checkpoint["next_cursor"]
        index, offset = _cursor(cursor)
        witness = {_guid({"guid": value}) for value in checkpoint["witnesses"]}
        completed = checkpoint["completed_procedures"]
        quarantined = checkpoint.get("quarantined_lots", 0)
        if type(quarantined) is not int or quarantined < 0:
            return None
        counts = checkpoint["region_counts"]
        seen = checkpoint.get("seen_procedures", {})
        if not isinstance(seen, dict) or any(
            _guid({"guid": guid}) != guid or not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
            for guid, value in seen.items()
        ):
            return None
        if index >= len(state.regions) or type(completed) is not int or completed < 0:
            return None
        if not isinstance(counts, dict) or set(counts) != set(state.regions[:index]):
            return None
        if any(type(value) is not int or value < 0 for value in counts.values()) or sum(counts.values()) != completed:
            return None
        digest = checkpoint.get("manifest_digest")
        if offset and (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            return None
    except (KeyError, TypeError, ValueError, FedresursPublicError):
        return None
    state.witnesses, state.completed_procedures, state.region_counts = witness, completed, counts
    state.seen_procedures = dict(seen)
    state.quarantined_lots = quarantined
    state.resume_digest = digest if offset else None
    state.expected_cursor = cursor
    state.rows = None
    state.loaded_region = -1
    return str(cursor)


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
    if not isinstance(connector._nationwide_state, CrawlState):
        prepare(connector, filters)
    state: CrawlState = connector._nationwide_state
    if cursor != state.expected_cursor:
        raise ValueError("Unexpected Fedresurs nationwide cursor")
    index, offset = _cursor(cursor)
    if index >= len(state.regions):
        raise ValueError("Invalid Fedresurs region cursor")
    code = state.regions[index]
    if state.rows is None or state.loaded_region != index:
        inventory = _region_rows(connector, code)
        state.rows = list(inventory.values())
        state.loaded_region = index
        state.manifest_digest = _digest(list(inventory))
        if offset and state.resume_digest != state.manifest_digest:
            # Offset on a changed live catalogue is unsafe. Revisit this region.
            offset = 0
        state.resume_digest = None
    rows = state.rows
    assert rows is not None
    if offset > len(rows):
        raise FedresursPublicError("Fedresurs resume offset exceeds verified manifest")
    selected = rows[offset:offset + BATCH_PROCEDURES]
    items: list[NormalizedLot] = []
    detail_attempts = 0
    repeated = 0
    rejected = Counter()
    samples: list[dict[str, str]] = []
    catalogue_lots = 0
    for bidding in selected:
        guid = _guid(bidding)
        fingerprint = catalogue_fingerprint({key: bidding.get(key) for key in ("guid", "number", "type", "status", "dateStart", "dateFinish", "dateCreate")})
        if state.seen_procedures.get(guid) == fingerprint:
            state.witnesses.discard(guid)
            repeated += 1
            continue
        lots = list(individual_rows(connector, guid))
        catalogue_lots += len(lots)
        prelim = []
        for row in lots:
            try:
                prelim.append((row, connector._normalize(guid, bidding, {}, row)))
            except FedresursLotContentError as exc:
                rejected[exc.code] += 1
                if len(samples) < 20:
                    identity = f"{guid}:{row['number']}"
                    samples.append({
                        "external_id": identity, "reason": exc.code,
                        "record_sha256": _digest([identity, exc.code]),
                    })
        if any(is_sale_real_estate_lot(lot) for _, lot in prelim):
            card = connector._get(f"biddings/{guid}")
            items.extend(connector._normalize(guid, bidding, card, row) for row, _ in prelim)
            detail_attempts += 1
        else:
            items.extend(lot for _, lot in prelim)
        state.witnesses.discard(guid)
        state.seen_procedures[guid] = fingerprint
    state.quarantined_lots += sum(rejected.values())
    offset += len(selected)
    next_cursor: str | None = f"r:{index}:{offset}"
    if offset == len(rows):
        state.region_counts[code] = len(rows)
        state.completed_procedures += len(rows)
        state.rows = None
        next_cursor = f"r:{index+1}:0" if index+1 < len(state.regions) else None
    if next_cursor is None and state.witnesses:
        raise FedresursPublicError("Regional scan did not observe every nationwide sample procedure")
    checkpoint = None
    if next_cursor:
        _, next_offset = _cursor(next_cursor)
        checkpoint = {"version": CHECKPOINT_VERSION, "scope": state.scope, "regions_digest": _digest(state.regions),
                      "next_cursor": next_cursor, "manifest_digest": state.manifest_digest if next_offset else None,
                      "witnesses": sorted(state.witnesses), "completed_procedures": state.completed_procedures,
                      "quarantined_lots": state.quarantined_lots,
                      "region_counts": dict(state.region_counts),
                      "seen_procedures": dict(state.seen_procedures)}
    state.expected_cursor = next_cursor
    return ConnectorPage(items, next_cursor, {
        "current_category": f"region:{code}" if code else "nationwide",
        "progress_current": state.completed_procedures + (offset if state.rows is not None else 0),
        "progress_total": len(rows) if state.scope == "nationwide_uncapped" else None,
        "catalogue_lots": catalogue_lots, "detail_attempts": detail_attempts,
        "quarantined_records": sum(rejected.values()), "quarantine_reasons": dict(rejected),
        "quarantine_samples": samples, "cycle_quarantined_lots": state.quarantined_lots,
        "verified_property_lots": sum(is_sale_real_estate_lot(lot) for lot in items),
        "has_more": next_cursor is not None, "next_cursor": next_cursor,
        "complete_source_inventory": False, "archival_enabled": False,
        "source_scope": state.scope, "overlapping_procedures_skipped": repeated,
        "regions_completed": len(state.region_counts),
        "regions_total": len(state.regions), "pages_fetched": max(1, len(selected)),
        "resume_checkpoint": checkpoint,
        "continuation_required": next_cursor is not None and time.monotonic() >= state.deadline,
    })
