"""Public GD sales catalogue, verified against the browser's searchServlet request."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from collections.abc import Callable

from bankrotai.connectors.base import ConnectorHealth, ConnectorPage
from bankrotai.connectors.etp_sources.alfalot_audit import (
    canonical_lot_url, extract_detail_fields, lot_entity_from_url, property_candidate,
)
from bankrotai.connectors.etp_sources.common import (
    EtpSearchFilters, HtmlEtpConnector, SourceAccessError, SourceSchemaError, _safe_provider_url,
)
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_area, extract_cadastral_numbers
from bankrotai.services.asset_category import classify_category, explicit_nonproperty_category
from bankrotai.services.property_address_evidence import extract_asset_property_address
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
from bankrotai.services.source_eligibility_evidence import exclusion_reason
from bankrotai.torgi_russia_status import public_auction_status

API_URL = "https://etp.alfalot.ru/searchServlet"
PAGE_SIZE = 20
PROVEN_CATALOGUE_SCOPE = "alfalot_gd_sale_v1"


def catalogue_params(page):
    # The servlet's max is a row count, not an exclusive end offset. The UI
    # sends an increasing max on later pages, which repeats its final rows.
    return {name: json.dumps(value, separators=(",", ":")) for name, value in {
        "query": {"types": ["SALE", "DEBTOR_SALE"]}, "filter": {"state": ["GD"]},
        "sort": {"placementDate": False},
        "limit": {"min": (page-1)*PAGE_SIZE, "max": PAGE_SIZE, "updateTotalCount": True},
    }.items()}


def parse_catalogue(payload, *, page):
    if not isinstance(payload, dict) or not isinstance(payload.get("list"), list):
        raise SourceSchemaError("alfalot.ru: public catalogue schema changed")
    rows, total, count = payload["list"], payload.get("totalCount"), payload.get("count")
    if (not isinstance(total, int) or isinstance(total, bool) or total < 0
            or count != len(rows) or len(rows) > PAGE_SIZE
            or len(rows) != min(PAGE_SIZE, max(0, total-(page-1)*PAGE_SIZE))):
        raise SourceSchemaError("alfalot.ru: catalogue window/count is not proven")
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise SourceSchemaError("alfalot.ru: malformed individual catalogue row")
        entity = lot_entity_from_url(row.get("lotLink") or "")
        if (entity is None or entity.split(":", 1)[1] != row.get("uuid") or entity in seen
                or row.get("type") not in {"SALE", "DEBTOR_SALE"}
                or not re.fullmatch(r"\d{8,12}[A-Z]{2}", str(row.get("identifier", "")))
                or not isinstance(row.get("lotNumber"), int) or row["lotNumber"] < 1):
            raise SourceSchemaError("alfalot.ru: individual catalogue identity is not proven")
        seen.add(entity)
    return rows, total


def _date(value):
    if not isinstance(value, str):
        return None
    match = re.search(r"\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}", value)
    return _labelled_date(match.group()) if match else None


def _labelled_date(value: object) -> datetime | None:
    """Only a full timestamp in the platform's Moscow-time convention."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2})(?:\s*\(?МСК\)?)?\s*", value, re.IGNORECASE)
    if match:
        try:
            return datetime.strptime(match.group(1), "%d.%m.%Y %H:%M")
        except ValueError:
            return None
    # Current LotCard renders labelled timestamps with Russian month names.
    match = re.fullmatch(r"\s*(\d{1,2})\s+([а-яё]{3,8})\.?\s+(\d{4})\s+(\d{2}):(\d{2})\s+МСК\s*",
                         value, re.IGNORECASE)
    if match:
        months = {name: index for index, name in enumerate(
            ("янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"), 1)}
        day, month, year, hour, minute = match.groups()
        month_number = months.get(month.casefold()[:3])
        if month_number is not None:
            try:
                return datetime(int(year), month_number, int(day), int(hour), int(minute))
            except ValueError:
                return None
    return None


def normalize_detail(row, content, *, checked_at):
    entity = lot_entity_from_url(row["lotLink"])
    if entity is None:
        raise SourceSchemaError("alfalot.ru: invalid individual detail identity")
    url = canonical_lot_url(entity)
    fields = extract_detail_fields(content.decode("utf-8"), url)
    expected = f"{row['identifier']}.lot{row['lotNumber']}"
    if fields["visible_lot_number"] != expected or not fields["title"]:
        raise SourceSchemaError("alfalot.ru: catalogue/detail lot-number mismatch")
    title = str(fields["title"])
    cadastres = extract_cadastral_numbers(title)
    cad = cadastres[0] if len(cadastres) == 1 else None
    address = (fields["address"] if isinstance(fields["address"], str) else None) or extract_asset_property_address(
        title=title, description=title, cadastral_number=cad)
    status_text = " ".join(str(fields["status"] or "").casefold().replace("ё", "е").split())
    if re.search(r"\bприостановлен[оыа]?\b", status_text):
        status = "paused"
    elif re.fullmatch(r"(?:(?:торги|лот|аукцион|процедура)\s+)?объявлен[оыа]?[.]?", status_text):
        status = "scheduled"
    else:
        status = public_auction_status(status_text)
    initial_value, current_value = fields["start_price_kopecks"], fields["current_price_kopecks"]
    initial = initial_value if isinstance(initial_value, int) else None
    current = current_value if isinstance(current_value, int) else None
    sha = hashlib.sha256(content).hexdigest()
    proof = {"sha256": sha, "checked_at_utc": checked_at.isoformat()}
    verified = {name: {**proof, "value": value} for name, value in (
        ("title", title[:500]), ("cadastral_number", cad), ("address", address),
        ("auction_status", status),
    ) if value not in (None, "", "unknown")}
    return NormalizedLot(
        external_id="alfalot.ru:"+entity, source="alfalot", source_system="alfalot.ru",
        title=title[:500], description=title[:5000], category=classify_category(title, ""),
        region_slug=None, region_name=None, address=address, cadastral_number=cad,
        vin=None, area=extract_area(title) if len(cadastres) <= 1 else None, start_price=initial/100 if initial is not None else None,
        current_price=current/100 if current is not None else None, auction_status=status,
        lot_url=url, source_url=url, detail_level="detail", procedure_number=row["identifier"],
        application_start_at=_labelled_date(fields["application_start"]) or _date(row.get("gdStartDate")),
        application_deadline=_labelled_date(fields["application_end"]) or _date(row.get("gdEndDate")),
        auction_at=_labelled_date(fields["auction_start"]), auction_timezone="Europe/Moscow",
        auction_type=fields["procedure_type"] if isinstance(fields["procedure_type"], str) else None,
        raw_data={"cadastral_numbers": cadastres, "native_lot_entity": entity,
            "lot_number": row["lotNumber"], "source_status_text": fields["status"],
            "catalogue_scope": "public_GD_SALE_DEBTOR_SALE", "complete_source_inventory": False,
            "safe_for_archival": False, "reconcile_missing": False,
            "detail_identity_verified": True, "detail_enrichment_status": "success",
            "detail_start_price_verified": initial is not None,
            "detail_current_price_verified": current is not None,
            "detail_status_verified": status != "unknown", "detail_enrichment_version": 1,
            "verified_source_fields": verified, "source_response_sha256": sha},
    )


class AlfalotConnector(HtmlEtpConnector):
    _seen_entities: set[str]
    _catalogue_rows: dict[str, dict]
    _scope_total: int | None
    _scope_clean: bool
    _scope_next_page: int
    safe_for_reconciliation = False
    detail_enrichment_version = 1
    capabilities = frozenset({"search", "fetch_lot", "detail_enrichment", "healthcheck"})

    def _request(self, page):
        return self._read_request("get", API_URL, params=catalogue_params(page),
                                  timeout=self.timeout, allow_redirects=False)

    async def audit_sample(
        self, *, detail: bool = True, before_request: Callable[[], None] | None = None,
    ) -> ConnectorPage:
        """One catalogue GET and at most one scoped detail GET; never retry."""
        if self.profile.blocked_reason:
            raise SourceAccessError(self.profile.blocked_reason)

        def once(url, **kwargs):
            checked_url = _safe_provider_url(self.profile, url)
            if before_request is not None:
                before_request()
            return self._check_response(self.session.get(
                checked_url, timeout=self.timeout, allow_redirects=False, **kwargs,
            ))

        def run() -> ConnectorPage:
            response = once(API_URL, params=catalogue_params(1))
            rows, total = parse_catalogue(response.json(), page=1)
            lots = []
            expected_id = None
            candidates = [
                row for row in rows
                if classify_category(row.get("title") or "", "") not in {
                    "other", "car", "equipment", "receivable", "commodity",
                }
            ]
            if detail and candidates:
                row = candidates[0]
                entity = lot_entity_from_url(row["lotLink"])
                if not entity:
                    raise SourceSchemaError("alfalot.ru: audit identity is not proven")
                expected_id = "alfalot.ru:" + entity
                exact = once(canonical_lot_url(entity))
                candidate = normalize_detail(row, exact.content, checked_at=datetime.now(timezone.utc))
                if is_sale_real_estate_lot(candidate):
                    lots.append(candidate)
            return ConnectorPage(items=lots, next_cursor="2" if total > len(rows) else None, metadata={
                "source": self.source_id, "page": 1, "response_url": response.url,
                "catalogue_items": len(rows), "total_items": total, "items_on_page": len(lots),
                "sample_only": True, "audit_detail_observed": bool(lots),
                "audit_request_count": 1 + int(expected_id is not None),
                "audit_detail_external_id": expected_id,
                "audit_catalogue_rows": len(rows), "audit_candidate_count": len(candidates),
                "complete_source_inventory": False, "safe_for_archival": False, "reconcile_missing": False,
            })

        return await asyncio.to_thread(run)

    async def search(self, filters, cursor=None):
        normalized = filters if isinstance(filters, EtpSearchFilters) else EtpSearchFilters(**(filters or {}))
        page = max(1, int(cursor or normalized.page))
        if page == 1 or not hasattr(self, "_seen_entities"):
            self._seen_entities, self._catalogue_rows = set(), {}
            self._scope_total, self._scope_clean, self._scope_next_page = None, page == 1, 1
        response = await asyncio.to_thread(self._request, page)
        rows, total = parse_catalogue(response.json(), page=page)
        if self._scope_total is None:
            self._scope_total = total
        self._scope_clean = self._scope_clean and self._scope_total == total and page == self._scope_next_page
        self._scope_next_page = page + 1
        lots = []
        for row in rows:
            entity = lot_entity_from_url(row["lotLink"])
            if entity is None:
                raise SourceSchemaError("alfalot.ru: invalid individual catalogue identity")
            if entity in self._seen_entities:
                raise SourceSchemaError("alfalot.ru: repeated individual entity across pages")
            self._seen_entities.add(entity)
            self._catalogue_rows[entity] = row
            # Scope comes from this individual asset, never the procedure title.
            category = classify_category(row.get("title") or "", "")
            if category in {"other", "car", "equipment", "receivable", "commodity"}:
                # A generic "other" or incidental vehicle mention is not a
                # proven exclusion. Keep existing import behavior, but never
                # emit a complete scope receipt for unclassified raw rows.
                title = row.get("title") or ""
                if (not explicit_nonproperty_category(title) or extract_cadastral_numbers(title)
                        or property_candidate(title) in {"mixed_unverified", "property_candidate_unverified"}):
                    self._scope_clean = False
                continue
            lot = await self.fetch_lot("alfalot.ru:"+entity)
            if (lot.raw_data or {}).get("detail_identity_verified") is not True or (lot.raw_data or {}).get("detail_status_verified") is not True:
                self._scope_clean = False
            if is_sale_real_estate_lot(lot):
                lots.append(lot)
            elif not exclusion_reason(lot):
                self._scope_clean = False
        more = (page-1)*PAGE_SIZE+len(rows) < total
        scope = (PROVEN_CATALOGUE_SCOPE if not more and self._scope_clean
                 and len(self._seen_entities) == total else None)
        return ConnectorPage(items=lots, next_cursor=str(page+1) if more else None, metadata={
            "raw_ids": ["alfalot.ru:" + str(lot_entity_from_url(row["lotLink"])) for row in rows],
            "source": self.source_id, "page": page, "catalogue_items": len(rows), "total_items": total,
            "items_on_page": len(lots), "complete_source_inventory": False, "safe_for_archival": False,
            "reconcile_missing": False, "catalogue_scope": "public_GD_SALE_DEBTOR_SALE",
            "terminal_verified": not more, "response_url": response.url,
            "source_scope": scope, "progress_current": len(self._seen_entities), "progress_total": total})

    async def fetch_lot(self, external_id):
        prefix = "alfalot.ru:"
        entity = external_id[len(prefix):] if external_id.startswith(prefix) else ""
        row = getattr(self, "_catalogue_rows", {}).get(entity)
        if row is None:
            raise SourceSchemaError("alfalot.ru: observed individual catalogue binding required")
        response = await asyncio.to_thread(self._read_request, "get", canonical_lot_url(entity),
                                           timeout=self.timeout, allow_redirects=False)
        return normalize_detail(row, response.content, checked_at=datetime.now(timezone.utc))

    async def fetch_saved_publication(self, *, external_id, lot_url, procedure_number, raw_data):
        """Read only the exact saved publication, without a new catalogue walk.

        Stored identity is evidence for selecting the card, not evidence of
        its current dates. Require the current heading/labelled lot number
        to independently agree with the stored catalogue binding.
        """
        entity = lot_entity_from_url(lot_url or "")
        number = raw_data.get("lot_number")
        if (entity is None or external_id != "alfalot.ru:" + entity
                or raw_data.get("native_lot_entity") != entity
                or raw_data.get("detail_identity_verified") is not True
                or not isinstance(number, int) or isinstance(number, bool) or number < 1
                or not isinstance(procedure_number, str)
                or not re.fullmatch(r"\d{8,12}[A-Z]{2}", procedure_number)):
            raise SourceSchemaError("alfalot.ru: saved individual catalogue binding required")
        url = canonical_lot_url(entity)
        response = await asyncio.to_thread(self._read_request, "get", url,
                                           timeout=self.timeout, allow_redirects=False)
        return normalize_detail(
            {"lotLink": url, "identifier": procedure_number, "lotNumber": number},
            response.content, checked_at=datetime.now(timezone.utc),
        )

    async def enrich_lot(self, lot):
        if (lot.raw_data or {}).get("detail_identity_verified") and lot.detail_level == "detail":
            return lot
        return await self.fetch_lot(lot.external_id)

    async def healthcheck(self):
        try:
            response = await asyncio.to_thread(self._request, 1)
            rows, total = parse_catalogue(response.json(), page=1)
            return ConnectorHealth("ok", "Public GD sales catalogue verified",
                                   {"source": self.source_id, "rows": len(rows), "total": total})
        except Exception as exc:
            return ConnectorHealth("degraded", str(exc), {"source": self.source_id})
