"""Guarded Electro-torgi adapter. The profile remains blocked by default."""
from __future__ import annotations

import asyncio
import hashlib
import re
from contextlib import contextmanager
from collections.abc import Callable, Iterator
from typing import Any

import requests

from bankrotai.connectors.base import ConnectorHealth, ConnectorPage
from bankrotai.connectors.etp_sources.common import (
    EtpSearchFilters, HtmlEtpConnector, SourceAccessError, SourceSchemaError,
)
from bankrotai.connectors.etp_sources.electro_torgi import (
    HOST, LISTING_URL, SOURCE, ElectroCatalogueError, parse_catalogue_page,
    parse_individual_lot, parse_procedure,
)
from bankrotai.connectors.etp_sources.electro_torgi_browser import (
    BrowserDocument, ElectroBrowserTransport, browser_mode,
)
from bankrotai.domain import NormalizedLot


Reader = Callable[[str], requests.Response | BrowserDocument]


class ElectroTorgiConnector(HtmlEtpConnector):
    safe_for_reconciliation = False

    def _require_access(self) -> None:
        if self.profile.status == "blocked" or self.profile.blocked_reason:
            raise SourceAccessError(self.profile.blocked_reason or "Electro-torgi ingestion is blocked")

    def _read_exact(self, url: str) -> requests.Response:
        from bankrotai.services.electro_torgi_access import provider_response_failure, retry_after_seconds
        from bankrotai.services.electro_torgi_request_budget import electro_request_slot
        from bankrotai.services.source_access_guard import require_source_access

        def access_check() -> None:
            self._require_access()
            require_source_access(SOURCE)

        # Both listing and detail requests share the same source-wide lease.
        with electro_request_slot(access_check) as slot:
            response = self.session.get(url, timeout=min(25.0, max(1.0, self.timeout)), allow_redirects=False)
            retry_after = response.headers.get("Retry-After")
            failure = provider_response_failure(response.status_code, response.content, retry_after)
            if failure:
                slot.note_refusal(retry_after_seconds(retry_after))
                raise SourceAccessError(failure)
            self._check_response(response)
            if response.status_code != 200 or response.url != url:
                raise SourceAccessError(f"{SOURCE}: expected exact public GET")
        return response

    @contextmanager
    def _reader(self) -> Iterator[tuple[Reader, str]]:
        self._require_access()
        if browser_mode():
            # No fallback to HTTP when the selected browser capability fails.
            with ElectroBrowserTransport(timeout=self.timeout) as browser:
                yield browser.read, "browser"
        else:
            yield self._read_exact, "http"

    def _search_page(self, page: int) -> ConnectorPage:
        with self._reader() as (read, transport):
            return self._collect_page(page, read, transport)

    def _collect_page(self, page: int, read: Reader, transport: str) -> ConnectorPage:
        self._require_access()
        url = LISTING_URL if page == 1 else f"{LISTING_URL}&page={page}"
        response = read(url)
        try:
            catalogue = parse_catalogue_page(response.content, url=response.url, page=page)
            result: list[NormalizedLot] = []
            seen: set[str] = set()
            for observation in catalogue.procedures:
                procedure_url = f"https://{HOST}{observation.identity}"
                procedure_response = read(procedure_url)
                procedure = parse_procedure(
                    procedure_response.content, url=procedure_response.url, expected=observation,
                )
                for item in procedure.lots:
                    individual = read(item.url)
                    lot = parse_individual_lot(individual.content, url=individual.url, procedure=procedure)
                    if lot.external_id in seen:
                        raise ElectroCatalogueError("repeated individual identity on page")
                    seen.add(lot.external_id)
                    result.append(lot)
            # If even one procedure or individual is unsupported or ambiguous,
            # fail the page, preserving real review work instead of claiming
            # completeness or silently dropping unknown property classification.
            if len(result) != sum(item.lot_count for item in catalogue.procedures):
                raise ElectroCatalogueError("individual proof count contradicts catalogue")
        except ElectroCatalogueError as exc:
            raise SourceSchemaError(str(exc)) from exc

        return ConnectorPage(
            items=result, next_cursor=str(catalogue.next_page) if catalogue.next_page else None,
            metadata={
                "source": SOURCE, "page": page, "items_on_page": len(result),
                "catalogue_procedures": len(catalogue.procedures),
                "body_sha256": hashlib.sha256(response.content).hexdigest(), "transport": transport,
                "catalogue_pagination": "terminal" if catalogue.terminal_proven else "more",
                "terminal_page_proven": catalogue.terminal_proven,
                "complete_source_inventory": False, "safe_for_archival": False,
                "reconcile_missing": False, "response_url": response.url,
            },
        )

    async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
        self._require_access()
        normalized = filters if isinstance(filters, EtpSearchFilters) else EtpSearchFilters(**(filters or {}))
        return await asyncio.to_thread(self._search_page, max(1, int(cursor or normalized.page)))

    def _fetch_exact(self, external_id: str) -> NormalizedLot:
        with self._reader() as (read, _transport):
            return self._collect_exact(external_id, read)

    def _collect_exact(self, external_id: str, read: Reader) -> NormalizedLot:
        self._require_access()
        match = re.fullmatch(r"electro-torgi\.ru:(oaof|otpp|ztpp|oacf|ocof)-([0-9]+)-([0-9]+)", external_id)
        if match is None:
            raise SourceSchemaError("Electro-torgi: unsupported external lot identity")
        route, procedure_id, lot_id = match.groups()
        procedure_url = f"https://{HOST}/{route}/{procedure_id}"
        individual_url = f"{procedure_url}/lots/{lot_id}"
        try:
            response = read(procedure_url)
            procedure = parse_procedure(response.content, url=response.url)
            if not any(item.url == individual_url for item in procedure.lots):
                raise ElectroCatalogueError("requested lot is not in exact procedure")
            individual = read(individual_url)
            lot = parse_individual_lot(individual.content, url=individual.url, procedure=procedure)
            if lot.external_id != external_id:
                raise ElectroCatalogueError("exact lot identity differs from requested ID")
            return lot
        except ElectroCatalogueError as exc:
            raise SourceSchemaError(str(exc)) from exc

    async def fetch_lot(self, external_id: str) -> NormalizedLot:
        self._require_access()
        return await asyncio.to_thread(self._fetch_exact, external_id)

    async def healthcheck(self) -> ConnectorHealth:
        if self.profile.status == "blocked" or self.profile.blocked_reason:
            return ConnectorHealth("blocked", self.profile.blocked_reason or "Electro-torgi blocked",
                                   {"source": SOURCE})
        try:
            page = await self.search({})
        except Exception as exc:
            return ConnectorHealth("degraded", str(exc), {"source": SOURCE})
        return ConnectorHealth(
            "degraded", "One scoped page verified; full catalogue and inventory not yet proven",
            page.metadata,
        )
