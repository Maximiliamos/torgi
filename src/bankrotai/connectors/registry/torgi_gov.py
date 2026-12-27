from __future__ import annotations

import asyncio
import queue
import threading
import time

import requests
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from bankrotai.connectors.base import AuctionConnector, ConnectorPage
from bankrotai.scraper_contracts import TorgiGovSearchFilters


from bankrotai.services.catalogue_pagination import CataloguePageSignatures, RepeatedCataloguePage


class TorgiGovConnector(AuctionConnector):
    source_id = "torgi.gov.ru"
    safe_for_reconciliation = False
    # Explicit exact-ID detail is available for controlled GEO recovery.
    # Do not advertise detail_enrichment: a nationwide scan must not fan out
    # thousands of detail requests until the bounded GEO canary is accepted.
    capabilities = frozenset({"search", "detail"})

    RETRY_DELAYS_SECONDS = (1.0, 2.0, 4.0, 8.0)

    def __init__(self, *, concurrency: int = 3, requests_per_second: float = 2.0) -> None:
        from bankrotai.scrapers import TorgiGovClient

        # Nationwide scans are long-lived and should not turn one slow upstream
        # response into a failed source run.  The public API supports 100 rows
        # per page, so use the caller's requested page size and leave enough
        # read headroom for the larger payload.
        self.client = TorgiGovClient(timeout=(10, 60))
        self.concurrency = max(1, min(concurrency, 4))
        self._limiter = _DeterministicRateLimiter(requests_per_second)
        self._batch_clients = [
            TorgiGovClient(
                timeout=(10, 60),
                rate_limit=(0, 0),
                allow_html_fallback=False,
            )
            for _ in range(self.concurrency)
        ]
        for client in self._batch_clients:
            client._respect_rate_limit = self._limiter.wait
        self._client_pool: queue.Queue[Any] = queue.Queue()
        for client in self._batch_clients:
            self._client_pool.put(client)
        self._page_jobs: list[tuple[str, str, int]] | None = None
        self._total_pages = 0
        self._catalogue_signatures = CataloguePageSignatures("GIS")
        self._advertised_totals: dict[str, int] = {}
        self._batch_number = 0
        self._repair_pages: dict[tuple[str, str, int], None] = {}
        self._repairing = False

    async def fetch_lot(self, external_id: str):
        return await asyncio.to_thread(self.client.fetch_lot_detail, external_id)

    async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
        normalized = filters if isinstance(filters, TorgiGovSearchFilters) else TorgiGovSearchFilters(**filters)
        categories = self._category_sequence(normalized.category_code)
        if cursor is None:
            self._catalogue_signatures.reset()
            self._advertised_totals.clear()
        if len(categories) > 1:
            return await asyncio.to_thread(self._search_batch, normalized, categories, cursor)
        category_index, page_number = self._cursor_position(cursor, len(categories), normalized.page)
        requested_group, source_category = categories[category_index]
        normalized = replace(normalized, category_code=source_category, page=page_number)
        lots, metadata = await asyncio.to_thread(self.client.search_lots, normalized)
        self._check_page(source_category, page_number, metadata)
        metadata = {
            **metadata,
            "requested_category_group": requested_group,
            "source_category_code": source_category,
            "category_index": category_index,
            "category_count": len(categories),
        }
        if metadata.get("has_more"):
            next_cursor = self._encode_cursor(category_index, page_number + 1, len(categories))
        elif category_index + 1 < len(categories):
            next_cursor = self._encode_cursor(category_index + 1, 1, len(categories))
        else:
            next_cursor = None
        return ConnectorPage(items=lots, next_cursor=next_cursor, metadata=metadata)

    def _search_batch(
        self,
        normalized: TorgiGovSearchFilters,
        categories: list[tuple[str, str]],
        cursor: str | None,
    ) -> ConnectorPage:
        if cursor is None:
            self._repair_pages.clear()
            self._repairing = False
            first_jobs = [(group, category, 1) for group, category in categories]
            first_results = self._run_jobs(normalized, first_jobs)
            remaining: list[tuple[str, str, int]] = []
            for job, (_lots, metadata) in zip(first_jobs, first_results, strict=True):
                total_pages = metadata.get("total_pages")
                if total_pages is not None:
                    remaining.extend((job[0], job[1], page) for page in range(2, max(1, int(total_pages)) + 1))
            self._page_jobs = remaining
            self._total_pages = len(first_jobs) + len(remaining)
            jobs, results = first_jobs, first_results
            self._batch_number = 1
        else:
            if self._page_jobs is None:
                raise ValueError("GIS batch cursor cannot be resumed by a different connector instance")
            jobs = self._page_jobs[: self.concurrency]
            self._page_jobs = self._page_jobs[self.concurrency :]
            results = self._run_jobs(normalized, jobs)
            self._batch_number += 1

        items = []
        seen = set()
        category_pages: dict[str, int] = {}
        request_ms = json_decode_ms = normalize_ms = 0.0
        response_bytes = http_requests = 0
        pagination_seen: set[str | None] = set()
        quarantined: dict[str, int] = {}
        for index, (job, response) in enumerate(zip(jobs, results, strict=True)):
            group, category, requested_page = job
            lots, metadata = response
            try:
                self._check_page(category, requested_page, metadata, repair=self._repairing)
            except RepeatedCataloguePage:
                # A transient offset replay must neither duplicate lots nor
                # certify the catalogue. A second replay still aborts the walk.
                previous_timings = metadata.get("timings", {})
                lots, metadata = self._run_jobs(normalized, [job])[0]
                self._check_page(category, requested_page, metadata)
                metadata["catalogue_pagination"] = "unknown"
                metadata["timings"] = {
                    key: previous_timings.get(key, 0) + metadata.get("timings", {}).get(key, 0)
                    for key in ("request_ms", "json_decode_ms", "normalize_ms", "response_bytes", "http_requests")
                }
                results[index] = (lots, metadata)
            # Live listings shift across offsets. Revisit both sides of each
            # affected boundary once, after the primary walk, through the same
            # request limiter. A repair cannot prove full catalogue coverage.
            if not self._repairing and metadata.get("boundary_overlap"):
                for offset in (requested_page - 1, requested_page):
                    if offset > 0 and len(self._repair_pages) < 128:
                        self._repair_pages[(group, category, offset)] = None
            pagination_seen.add(metadata.get("catalogue_pagination"))
            for reason, count in metadata.get("quarantine_reasons", {}).items():
                quarantined[reason] = quarantined.get(reason, 0) + int(count)
            if not self._repairing and metadata.get("has_more") is True:
                candidate = (group, category, requested_page + 1)
                if candidate not in self._page_jobs and candidate not in jobs:
                    self._page_jobs.append(candidate)
                    self._total_pages += 1
            category_pages[group] = category_pages.get(group, 0) + 1
            for lot in lots:
                if lot.external_id not in seen:
                    seen.add(lot.external_id)
                    items.append(lot)
            timings = metadata.get("timings", {})
            request_ms += float(timings.get("request_ms") or 0)
            json_decode_ms += float(timings.get("json_decode_ms") or 0)
            normalize_ms += float(timings.get("normalize_ms") or 0)
            response_bytes += int(timings.get("response_bytes") or 0)
            http_requests += int(timings.get("http_requests") or 0)
        repairing = self._repairing
        if not self._page_jobs and not repairing and self._repair_pages:
            self._page_jobs = list(self._repair_pages)
            self._total_pages += len(self._page_jobs)
            self._repairing = True
        next_cursor = f"batch:{self._batch_number + 1}" if self._page_jobs else None
        return ConnectorPage(items=items, next_cursor=next_cursor, metadata={
            "page_manifest": [
                {"group": group, "category": category, "requested": number, "repair": repairing,
                 "observed_zero": meta.get("page_number"), "signature": meta.get("raw_page_signature"),
                 "pagination": meta.get("catalogue_pagination"), "ids": meta.get("raw_ids", []),
                 "advertised_total": meta.get("advertised_total"),
                 "unique_ids_seen": meta.get("unique_ids_seen"),
                 "count_proof_issue": meta.get("count_proof_issue"),
                 "boundary_overlap": bool(meta.get("boundary_overlap"))}
                for (group, category, number), (_, meta) in zip(jobs, results, strict=True)
            ],
            "pages_fetched": len(jobs),
            "category_pages": category_pages,
            "current_category": jobs[-1][0] if jobs else None,
            "total_pages": self._total_pages,
            **({"catalogue_pagination": "unknown" if "unknown" in pagination_seen else
                "more" if next_cursor else "terminal"} if pagination_seen - {None} else {}),
            "quarantined_records": sum(quarantined.values()),
            "quarantine_reasons": quarantined,
            "timings": {
                "request_ms": request_ms,
                "json_decode_ms": json_decode_ms,
                "normalize_ms": normalize_ms,
                "response_bytes": response_bytes,
                "http_requests": http_requests,
            },
        })

    def _check_page(self, category, requested_page, metadata, *, repair=False) -> None:
        observed_page = metadata.get("page_number")
        if observed_page is not None and int(observed_page) != requested_page - 1:
            raise RuntimeError(
                f"GIS returned the wrong page for category {category}: "
                f"requested={requested_page} observed_zero_based={observed_page}"
            )
        page_info = metadata.get("page_info")
        if not isinstance(page_info, dict):
            page_info = {}
        # Only the explicit provider totalElements is a catalogue-wide count;
        # a generic count can be a page count and cannot certify a walk.
        raw_total = page_info.get("totalElements")
        expected: int | None = None
        if type(raw_total) is int or (isinstance(raw_total, str) and raw_total.isdecimal()):
            expected = int(raw_total)
        if expected is not None and expected >= 0:
            metadata["advertised_total"] = expected
        if repair:
            metadata["catalogue_pagination"] = "unknown"
            return
        overlap = self._catalogue_signatures.observe(
            category, requested_page, metadata.get("raw_page_signature"),
            metadata.pop("raw_page_identities", ()),
        )
        if overlap:
            metadata["boundary_overlap"] = True
            metadata["catalogue_pagination"] = "unknown"
        if expected is not None and expected >= 0 and isinstance(metadata.get("raw_ids"), list):
            previous_total = self._advertised_totals.setdefault(category, expected)
            observed = self._catalogue_signatures.unique_count(category)
            metadata["unique_ids_seen"] = observed
            if previous_total != expected:
                metadata["count_proof_issue"] = "advertised_total_changed"
            elif metadata.get("has_more") is False and expected != observed:
                metadata["count_proof_issue"] = "terminal_unique_count_mismatch"
            if metadata.get("count_proof_issue"):
                # Record verified peers as before, but never certify a live
                # offset walk whose explicit count proof contradicts its IDs.
                metadata["catalogue_pagination"] = "unknown"

    def _run_jobs(
        self,
        normalized: TorgiGovSearchFilters,
        jobs: list[tuple[str, str, int]],
    ) -> list[tuple[list[Any], dict[str, Any]]]:
        def run(job: tuple[str, str, int]) -> tuple[list[Any], dict[str, Any]]:
            _group, category, page = job
            client = self._client_pool.get()
            page_size = max(1, min(int(normalized.page_size or 100), 100))
            page_filters = replace(
                normalized,
                category_code=category,
                page=page,
                page_size=page_size,
            )
            try:
                attempts = len(self.RETRY_DELAYS_SECONDS) + 1
                for attempt in range(attempts):
                    try:
                        return client.search_lots(page_filters)
                    except Exception as exc:
                        message = str(exc).casefold()
                        transient = (
                            isinstance(exc, (requests.ConnectionError, requests.Timeout))
                            or any(
                                marker in message
                                for marker in (
                                    "429",
                                    "500",
                                    "502",
                                    "503",
                                    "504",
                                    "connection aborted",
                                    "connection reset",
                                    "remotedisconnected",
                                    "timeout",
                                    "timed out",
                                    "ssl",
                                    "tls",
                                )
                            )
                        )
                        if not transient or attempt == attempts - 1:
                            raise
                        time.sleep(self.RETRY_DELAYS_SECONDS[attempt])
                raise RuntimeError("unreachable GIS retry state")
            finally:
                self._client_pool.put(client)

        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            futures = [pool.submit(run, job) for job in jobs]
            return [future.result() for future in futures]

    def _category_sequence(self, category_code: str | None) -> list[tuple[str, str]]:
        requested = [item.strip() for item in (category_code or "").split(",") if item.strip()]
        if not requested:
            requested = self.client.REAL_ESTATE_ROOT_CATEGORY_CODES.split(",")
        categories: list[tuple[str, str]] = []
        for group in requested:
            expanded = self.client.CATEGORY_GROUP_CODE_MAP.get(group, group)
            categories.extend((group, child.strip()) for child in expanded.split(",") if child.strip())
        return categories

    @staticmethod
    def _cursor_position(cursor: str | None, category_count: int, initial_page: int) -> tuple[int, int]:
        if not cursor:
            return 0, max(1, initial_page)
        if ":" not in cursor:
            return 0, max(1, int(cursor))
        category_index_text, page_text = cursor.split(":", 1)
        category_index = int(category_index_text)
        if category_index < 0 or category_index >= category_count:
            raise ValueError("invalid GIS category cursor")
        return category_index, max(1, int(page_text))

    @staticmethod
    def _encode_cursor(category_index: int, page_number: int, category_count: int) -> str:
        if category_count == 1:
            return str(page_number)
        return f"{category_index}:{page_number}"


class _DeterministicRateLimiter:
    def __init__(self, requests_per_second: float) -> None:
        if requests_per_second <= 0:
            raise ValueError("requests_per_second must be positive")
        self.interval = 1.0 / requests_per_second
        self.lock = threading.Lock()
        self.next_request_at = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_request_at - now)
            self.next_request_at = max(now, self.next_request_at) + self.interval
        if delay:
            time.sleep(delay)
