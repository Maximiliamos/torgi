"""Incremental public search by the location of the asset, not the debtor.

Public catalogue queries discover candidates. Only cadastral/address evidence
admits a lot to a regional result. Work continues outside the HTTP deadline;
the UI polls the same query while a page is being filled.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Iterator
from uuid import UUID

from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector, FedresursPublicError
from bankrotai.domain import NormalizedLot
from bankrotai.regions import REGIONS_BY_CODE, normalize_region_code
from bankrotai.services.fedresurs_location import asset_region_codes
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot


@dataclass(frozen=True)
class PropertyRegion:
    code: str
    name: str
    source_code: str
    terms: tuple[str, ...]


def resolve_property_region(client: FedresursBiddingsConnector, value: str) -> PropertyRegion | None:
    if not value.strip():
        return None
    canonical = normalize_region_code(value)
    rows = client._get_regions()
    matched = None
    if value.strip().isdigit():
        matched = next((r for r in rows if str(r.get("code", "")).isdigit() and int(r["code"]) == int(value)), None)
    if matched is None and canonical:
        matched = next((r for r in rows if normalize_region_code(r.get("description")) == canonical), None)
    if matched is None:
        raise ValueError("Регион не найден в справочнике Федресурса")
    name = str(matched["description"])
    code = normalize_region_code(name)
    if code is None:
        raise ValueError("Не удалось определить регион местонахождения имущества")
    definition = REGIONS_BY_CODE[code]
    # Distinctive names find assets held by debtors registered elsewhere.
    names = [definition.name.split("(")[0], *re.findall(r"\(([^)]+)\)", definition.name), *definition.aliases]
    terms: list[str] = []
    for candidate in names:
        term = re.sub(r"\b(?:Республика|область|край|автономная|автономный|округ|г)\b[.]?", " ", candidate, flags=re.I)
        term = " ".join(term.split()).strip(" .—–-")
        if len(term) >= 4 and term.casefold() not in {x.casefold() for x in terms}:
            terms.append(term)
    return PropertyRegion(code, name, str(matched["code"]), tuple(terms))


def candidate_batches(client: FedresursBiddingsConnector, region: PropertyRegion | None, search: str, include_closed: bool, price_min: float | None, price_max: float | None) -> Iterator[tuple[list[NormalizedLot], int, int]]:
    common: dict[str, Any] = {}
    if not include_closed:
        common["onlyAvailableToParticipate"] = "true"
    if price_min is not None:
        common["lotStartPrice"] = price_min
    if price_max is not None:
        common["lotFinishPrice"] = price_max
    queries = [{**common, **({"regionCode": region.source_code} if region else {}), **({"searchString": search} if search else {})}]
    if region:
        queries = [{**common, "searchString": " ".join(x for x in (term, search) if x)} for term in region.terms] + queries
    streams: list[dict[str, Any]] = [{"params": q, "offset": 0, "done": False} for q in queries]
    pending: deque = deque()
    seen_biddings: set[str] = set()
    cards: dict[str, dict] = {}
    signatures: dict[tuple[int, int], tuple[str, ...]] = {}
    lot_numbers: dict[str, set[int]] = {}
    lot_totals: dict[str, int] = {}
    ticks = 0
    capped = False
    while pending or any(not stream["done"] for stream in streams):
        if not pending or (ticks % 15 == 0 and len(pending) < 90):
            for index, stream in enumerate(streams):
                if stream["done"]:
                    continue
                params = {**stream["params"], "limit": 15, "offset": stream["offset"]}
                rows, found = client._page(client._get("biddings", params))
                capped = capped or found >= 10_000
                if len(rows) != min(15, max(0, min(found, 10_000) - stream["offset"])):
                    raise FedresursPublicError("Федресурс вернул неполную страницу каталога")
                if "found" in stream and stream["found"] != found:
                    raise FedresursPublicError("Каталог Федресурса изменился во время поиска. Запустите поиск заново.")
                stream["found"] = found
                signature = tuple(str(row.get("guid")) for row in rows)
                known = stream.setdefault("seen", set())
                if len(set(signature)) != len(signature) or known.intersection(signature):
                    raise FedresursPublicError("Федресурс повторил торги при пагинации каталога")
                known.update(signature)
                if rows and signature == signatures.get((index, stream["offset"] - 15)):
                    raise FedresursPublicError("Пагинация каталога Федресурса не продвигается")
                signatures[index, stream["offset"]] = signature
                if not rows and stream["offset"] < min(found, 10_000):
                    raise FedresursPublicError("Федресурс вернул неполную страницу каталога")
                for row in rows:
                    guid = str(UUID(row["guid"]))
                    if guid not in seen_biddings:
                        seen_biddings.add(guid)
                        pending.append((guid, row, 0))
                stream["offset"] += len(rows)
                stream["done"] = not rows or stream["offset"] >= min(found, 10_000)
        if not pending:
            continue
        guid, bidding, offset = pending.popleft()
        rows, found = client._page(client._get(f"biddings/{guid}/lots", {"limit": 15, "offset": offset}))
        expected = lot_totals.setdefault(guid, found)
        if found != expected or len(rows) != min(15, max(0, found - offset)) or found == 0:
            raise FedresursPublicError("Федресурс вернул неполный состав торгов")
        accepted = []
        unknown = 0
        for raw in rows:
            number = raw.get("number")
            seen_numbers = lot_numbers.setdefault(guid, set())
            if type(number) is not int or number < 1 or number in seen_numbers:
                raise FedresursPublicError("Федресурс вернул повторный или некорректный номер лота")
            seen_numbers.add(number)
            lot = client._normalize(guid, bidding, {}, raw)
            if not is_sale_real_estate_lot(lot):
                continue
            codes = asset_region_codes(lot)
            if region and region.code not in codes:
                unknown += not codes
                continue
            if price_min is not None and (lot.start_price is None or lot.start_price < price_min):
                continue
            if price_max is not None and (lot.start_price is None or lot.start_price > price_max):
                continue
            if guid not in cards:
                cards[guid] = client._get(f"biddings/{guid}")
            lot = client._normalize(guid, bidding, cards[guid], raw)
            if codes:
                code = region.code if region else sorted(codes)[0]
                lot.region_name = REGIONS_BY_CODE[code].name if code in REGIONS_BY_CODE else None
                lot.raw_data["region_code"] = code
            accepted.append(lot)
        if offset + len(rows) < found:
            pending.append((guid, bidding, offset + len(rows)))
        ticks += 1
        yield accepted, int(offset == 0), unknown
    if capped:
        raise FedresursPublicError("Каталог ограничен 10 000 торгами. Уточните регион или запрос: полная выдача не подтверждена.")


@dataclass
class SearchJob:
    iterator: Iterator
    generation: str = field(default_factory=lambda: secrets.token_hex(4))
    items: list[NormalizedLot] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    target: int = 16
    scanned: int = 0
    unknown: int = 0
    running: bool = False
    exhausted: bool = False
    cancelled: bool = False
    error: str | None = None
    accessed: float = field(default_factory=time.monotonic)
    lock: Any = field(default_factory=threading.Lock)


_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fedresurs-search")
_JOBS: OrderedDict[str, SearchJob] = OrderedDict()
_LOCK = threading.Lock()


def _fill(job: SearchJob) -> None:
    deadline = time.monotonic() + 300
    try:
        while not job.cancelled:
            with job.lock:
                if len(job.items) >= job.target or job.exhausted:
                    break
            if time.monotonic() > deadline:
                raise FedresursPublicError("Поиск занял слишком много времени. Уточните регион или запрос.")
            try:
                lots, scanned, unknown = next(job.iterator)
            except StopIteration:
                with job.lock:
                    job.exhausted = True
                break
            with job.lock:
                job.scanned += scanned
                job.unknown += unknown
                for lot in lots:
                    if lot.external_id not in job.seen:
                        job.seen.add(lot.external_id)
                        job.items.append(lot)
    except Exception as exc:
        with job.lock:
            job.error = str(exc)
    finally:
        with job.lock:
            job.running = False
            # A request can raise the target just after the worker decides to
            # stop. Keep that request running until its page is actually filled.
            if not job.cancelled and not job.exhausted and job.error is None and len(job.items) < job.target:
                job.running = True
                _POOL.submit(_fill, job)


def _lazy_batches(client, region, search, include_closed, price_min, price_max):
    selected = resolve_property_region(client, region)
    yield from candidate_batches(client, selected, search, include_closed, price_min, price_max)


def property_search_snapshot(*, region: str, search: str, price_min: float | None, price_max: float | None, include_closed: bool, page_size: int, cursor: str | None, refresh: bool = False) -> tuple[list[NormalizedLot], dict]:
    size = min(page_size, 15)
    values = (region.strip().casefold(), search.strip(), price_min, price_max, include_closed)
    key = hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()[:16]
    offset = 0
    generation = None
    if cursor:
        match = re.fullmatch(r"p:(\d{1,6}):([a-f0-9]{16}):([a-f0-9]{8})", cursor)
        if match is None or match[2] != key:
            raise ValueError("Курсор не соответствует условиям поиска")
        offset = int(match[1])
        generation = match[3]
    with _LOCK:
        for old_key, old in list(_JOBS.items()):
            if time.monotonic() - old.accessed > 600:
                old.cancelled = True
                del _JOBS[old_key]
        if refresh and key in _JOBS:
            _JOBS.pop(key).cancelled = True
        if cursor and (key not in _JOBS or _JOBS[key].generation != generation or offset > len(_JOBS[key].items)):
            raise ValueError("Выдача поиска устарела. Запустите поиск заново.")
        if key not in _JOBS:
            if len(_JOBS) >= 8:
                old_key, old = next(iter(_JOBS.items()))
                old.cancelled = True
                del _JOBS[old_key]
            client = FedresursBiddingsConnector(timeout=(3, 10))
            # Resolve the selected region against the provider dictionary once.
            _JOBS[key] = SearchJob(_lazy_batches(client, region, search, include_closed, price_min, price_max))
        job = _JOBS[key]
        _JOBS.move_to_end(key)
        job.accessed = time.monotonic()
        with job.lock:
            job.target = max(job.target, offset + size + 1)
            if not job.running and not job.exhausted and job.error is None and len(job.items) < job.target:
                job.running = True
                _POOL.submit(_fill, job)
            selected_items = list(job.items[offset:offset + size])
            more = len(job.items) > offset + size
            state = "failed" if job.error else "complete" if job.exhausted else "running" if job.running else "ready"
            return selected_items, {
                "search_state": state, "scanned_biddings": job.scanned,
                "verified_lots": len(job.items), "unknown_region_lots": job.unknown,
                "has_more": more, "next_cursor": f"p:{offset + size}:{key}:{job.generation}" if more else None,
                "total": len(job.items) if job.exhausted else None,
                "total_pages": math.ceil(len(job.items) / size) if job.exhausted else None,
                "warnings": [job.error] if job.error else [], "region_scope": "asset_location",
                "complete_source_inventory": False, "archival_enabled": False,
            }
