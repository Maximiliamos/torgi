"""Public fedresurs.ru biddings catalogue, with individual-lot identities.

The website's regionNumber filter is sent as regionCode to its backend.
Catalogue regions describe the bidding/debtor, not necessarily the property.
This live, availability-filtered catalogue never proves archival coverage.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import requests
from bs4 import BeautifulSoup

from bankrotai.business_time import to_moscow_datetime
from bankrotai.connectors.base import AuctionConnector, ConnectorHealth, ConnectorPage
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_area, extract_cadastral_numbers
from bankrotai.logic import _to_datetime
from bankrotai.services.asset_category import classify_category
from bankrotai.services.fedresurs_location import asset_region_codes, extract_property_address
from bankrotai.regions import REGIONS_BY_CODE


TRANSPORT_ENV = "FEDRESURS_TRANSPORT"


class FedresursPublicError(RuntimeError):
    pass


class FedresursLotContentError(FedresursPublicError):
    """One row is unusable; pagination and identifier errors remain structural."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


_CLOCK_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?"
)


def _clock(value: Any) -> datetime | None:
    if not isinstance(value, str) or not _CLOCK_RE.fullmatch(value.strip()):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return to_moscow_datetime(parsed)


@dataclass(frozen=True, slots=True)
class FedresursBiddingsFilters:
    region_code: str | None = None
    search_text: str = ""
    page_size: int = 15
    include_closed: bool = False
    price_min: float | None = None
    price_max: float | None = None
    trade_type: str = "all"
    full_catalogue: bool = False

    def __post_init__(self) -> None:
        if not 1 <= self.page_size <= 15:
            raise ValueError("Fedresurs page_size must be between 1 and 15")
        if self.region_code and not re.fullmatch(r"\d{1,3}", self.region_code):
            raise ValueError("Fedresurs region_code must be a region code")
        for value in (self.price_min, self.price_max):
            if value is not None and (isinstance(value, bool) or not math.isfinite(value) or value < 0):
                raise ValueError("Invalid Fedresurs price")
        if self.price_min is not None and self.price_max is not None and self.price_min > self.price_max:
            raise ValueError("Fedresurs price_min must not exceed price_max")

    @classmethod
    def from_url(cls, url: str) -> FedresursBiddingsFilters:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in {"fedresurs.ru", "www.fedresurs.ru"} or parsed.path.rstrip("/") != "/biddings":
            raise ValueError("Expected an HTTPS fedresurs.ru/biddings URL")
        values = {key: items[-1] for key, items in parse_qs(parsed.query).items()}
        price = json.loads(values.get("price", "null"))
        if price is None:
            price = {}
        if not isinstance(price, dict) or any(isinstance(price.get(key), bool) for key in ("begin", "end")):
            raise ValueError("Invalid Fedresurs price")
        return cls(
            region_code=values.get("regionNumber") if values.get("regionNumber") not in {None, "all", "null"} else None,
            search_text=values.get("searchString", ""),
            page_size=int(values.get("limit", "15")),
            include_closed=values.get("onlyAvailableToParticipate", "false").lower() != "true",
            price_min=float(price["begin"]) if price.get("begin") is not None else None,
            price_max=float(price["end"]) if price.get("end") is not None else None,
            trade_type=values.get("tradeType", "all"),
        )


class FedresursBiddingsConnector(AuctionConnector):
    source_id = "fedresurs.ru"
    capabilities = frozenset({"search", "fetch_lot"})
    safe_for_reconciliation = False
    BASE_URL = "https://fedresurs.ru/backend"
    SITE_URL = "https://fedresurs.ru/biddings"

    def __init__(self, *, session: requests.Session | None = None, timeout: tuple[float, float] = (3, 10), request_interval: float = 1, request_budget_seconds: float | None = None) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout
        self.request_interval = request_interval
        self._deadline = time.monotonic() + request_budget_seconds if request_budget_seconds is not None else None
        self._previous_pages: dict[tuple[str, int], tuple[str, ...]] = {}
        self._nationwide_state: Any = None
        self._refusal: str | None = None

    def _request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if os.environ.get(TRANSPORT_ENV, "public") != "public":
            raise FedresursPublicError("Fedresurs non-public transport selected; JSON request stopped")
        if self._refusal:
            raise FedresursPublicError(self._refusal)
        from bankrotai.services.fedresurs_request_budget import wait_for_request

        try:
            wait_for_request(self.request_interval, deadline=self._deadline)
        except RuntimeError as exc:
            raise FedresursPublicError(str(exc)) from exc
        timeout = self.timeout
        if self._deadline is not None:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise FedresursPublicError("Федресурс не ответил за отведённое время")
            timeout = (min(timeout[0], remaining / 2), min(timeout[1], remaining / 2))
        try:
            response = self.session.get(
                f"{self.BASE_URL}/{path}", params=params,
                headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json, text/plain, */*", "Referer": self.SITE_URL},
                timeout=timeout, allow_redirects=False,
            )
            if 300 <= response.status_code < 400:
                self._refusal = "Fedresurs access_limited: unexpected redirect"
                raise FedresursPublicError(self._refusal)
            if response.status_code in {401, 403, 429, 451}:
                from bankrotai.services.fedresurs_request_budget import retry_after_seconds

                headers = getattr(response, "headers", {})
                retry = retry_after_seconds(headers.get("Retry-After"), reference_date=headers.get("Date"))
                suffix = f"; retry-after: {retry}" if retry is not None else ""
                location = ", ".join(f"{key}={params[key]}" for key in ("limit", "offset", "regionCode", "tradeType") if params and key in params)
                self._refusal = f"Fedresurs HTTP {response.status_code}; request stopped{suffix}; endpoint={path}; {location}"
                raise FedresursPublicError(self._refusal)
            response.raise_for_status()
            payload = response.json()
        except requests.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else "unknown"
            raise FedresursPublicError(f"Fedresurs HTTP {status_code}; request stopped") from exc
        except (requests.RequestException, ValueError) as exc:
            raise FedresursPublicError("Публичный каталог Федресурса временно недоступен") from exc
        return payload

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = self._request(path, params)
        if not isinstance(payload, dict):
            raise FedresursPublicError("Unexpected Fedresurs response envelope")
        return payload

    @staticmethod
    def _page(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
        rows, found = payload.get("pageData"), payload.get("found")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows) or type(found) is not int or found < 0:
            raise FedresursPublicError("Unexpected Fedresurs pageData/found contract")
        return rows, found

    def resolve_region(self, region: str) -> str | None:
        if not region.strip():
            return None
        if re.fullmatch(r"\d{1,3}", region.strip()):
            return region.strip()
        rows = self._get_regions()
        key = region.strip().casefold()
        match = next((str(row["code"]) for row in rows if key in {str(row.get("code", "")).casefold(), str(row.get("description", "")).casefold()}), None)
        if match is None:
            raise ValueError("Регион не найден в справочнике Федресурса")
        return match

    def _get_regions(self) -> list[dict[str, Any]]:
        # This endpoint has a list envelope, unlike biddings and lots.
        rows = self._request("reference-book/regions")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise FedresursPublicError("Unexpected Fedresurs regions contract")
        return rows

    @staticmethod
    def _cursor(cursor: str | None) -> tuple[int, int, str | None]:
        if cursor is None:
            return 0, 0, None
        match = re.fullmatch(r"(\d{1,5}):(\d{1,6}):([a-fA-F0-9-]{36}|-)", cursor)
        if match is None:
            raise ValueError("Invalid Fedresurs cursor")
        offset, lot_offset, guid = int(match[1]), int(match[2]), match[3]
        if guid != "-":
            guid = str(UUID(guid))
        if offset >= 10_000 or (lot_offset and guid == "-"):
            raise ValueError("Invalid Fedresurs cursor range")
        return offset, lot_offset, None if guid == "-" else guid

    def _search_sync(self, filters: FedresursBiddingsFilters, cursor: str | None = None) -> ConnectorPage:
        offset, lot_offset, pinned_guid = self._cursor(cursor)
        params: dict[str, Any] = {"limit": 1, "offset": offset}
        if filters.region_code:
            params["regionCode"] = filters.region_code
        if not filters.include_closed:
            params["onlyAvailableToParticipate"] = "true"
        if filters.search_text.strip():
            params["searchString"] = filters.search_text.strip()
        if filters.trade_type != "all":
            params["tradeType"] = filters.trade_type
        if filters.price_min is not None:
            params["lotStartPrice"] = filters.price_min
        if filters.price_max is not None:
            params["lotFinishPrice"] = filters.price_max
        rows, found = self._page(self._get("biddings", params))
        if not rows and pinned_guid is None:
            if offset < found:
                raise FedresursPublicError("Fedresurs returned an empty page before the advertised end")
            return ConnectorPage([], metadata={"total_biddings": found, "has_more": False})
        bidding = rows[0] if rows and (pinned_guid is None or rows[0].get("guid") == pinned_guid) else {}
        guid = str(UUID(pinned_guid or str(bidding.get("guid", ""))))
        card = self._get(f"biddings/{guid}")
        lots, lot_count = self._page(self._get(f"biddings/{guid}/lots", {"limit": filters.page_size, "offset": lot_offset}))
        identities = tuple(str(row.get("number")) for row in lots)
        previous = self._previous_pages.get((guid, lot_offset - filters.page_size))
        if lot_offset and identities and identities == previous:
            raise FedresursPublicError("Fedresurs lot pagination did not advance")
        self._previous_pages[(guid, lot_offset)] = identities
        if not lots and lot_offset < lot_count:
            raise FedresursPublicError("Fedresurs returned an incomplete lot page")
        items = [self._normalize(guid, bidding, card, row) for row in lots]
        if len(set(item.external_id for item in items)) != len(items):
            raise FedresursPublicError("Fedresurs returned duplicate lot numbers")
        if filters.price_min is not None:
            items = [item for item in items if item.start_price is not None and item.start_price >= filters.price_min]
        if filters.price_max is not None:
            items = [item for item in items if item.start_price is not None and item.start_price <= filters.price_max]
        next_cursor: str | None
        if lot_offset + len(lots) < lot_count:
            next_cursor = f"{offset}:{lot_offset + len(lots)}:{guid}"
        else:
            next_cursor = f"{offset + 1}:0:-" if offset + 1 < min(found, 10_000) else None
        return ConnectorPage(items, next_cursor, {
            "total_biddings": found, "bidding_lots": lot_count, "has_more": next_cursor is not None,
            "next_cursor": next_cursor, "complete_source_inventory": False,
            "catalogue_capped": found >= 10_000, "archival_enabled": False,
        })

    async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
        values = filters if isinstance(filters, FedresursBiddingsFilters) else FedresursBiddingsFilters(**(filters or {}))
        if values.full_catalogue:
            from bankrotai.connectors.registry.fedresurs_nationwide import search_batch

            return await asyncio.to_thread(search_batch, self, values, cursor)
        return await asyncio.to_thread(self._search_sync, values, cursor)

    async def prepare_catalogue(self, filters: Any) -> dict[str, Any] | None:
        if not isinstance(filters, FedresursBiddingsFilters) or not filters.full_catalogue:
            return None
        from bankrotai.connectors.registry.fedresurs_nationwide import prepare

        return await asyncio.to_thread(prepare, self, filters)

    def restore_resume_checkpoint(self, checkpoint: dict[str, Any]) -> str | None:
        from bankrotai.connectors.registry.fedresurs_nationwide import restore

        return restore(self, checkpoint)

    @staticmethod
    def _normalize(guid: str, bidding: dict[str, Any], card: dict[str, Any], lot: dict[str, Any]) -> NormalizedLot:
        number = lot.get("number")
        if type(number) is not int or number < 1:
            raise FedresursPublicError("Fedresurs lot has no stable positive lot number")
        description = BeautifulSoup(str(lot.get("tradeObject") or ""), "html.parser").get_text(" ", strip=True)
        if not description:
            raise FedresursLotContentError("fedresurs_missing_description", "Fedresurs lot has no property description")
        title = re.sub(r"\s+", " ", description)[:500]
        cadastres = extract_cadastral_numbers(description)
        # Avoid storing private identifiers unrelated to the offered property.
        public_card = {key: value for key, value in card.items() if key not in {"debtor", "arbitrManager"}}
        public_bidding = {key: value for key, value in bidding.items() if key not in {"bankrupt", "debtor"}}
        classifiers = lot.get("classifiers")
        category_titles = [value for value in classifiers if isinstance(value, str)] if isinstance(classifiers, list) else []
        raw: dict[str, Any] = {"bidding": public_bidding, "card": public_card, "lot": lot, "lot_number": number, "cadastral_numbers": cadastres, "category_titles": category_titles}
        status = (lot.get("status") or bidding.get("status") or card.get("status") or {}).get("code", "")
        state = {"BiddingDeclared": "scheduled", "ApplicationSessionStarted": "active", "BiddingStarted": "active", "BiddingCompleted": "closed", "BiddingCancelled": "cancelled", "BiddingFailed": "failed", "Finished": "closed", "BiddingFail": "failed", "BiddingCanceled": "cancelled"}.get(status, "unknown")
        start = lot.get("startPrice")
        if isinstance(start, bool):
            raise FedresursLotContentError("fedresurs_invalid_start_price", "Invalid Fedresurs lot price")
        try:
            price = float(start) if start is not None else None
        except (ValueError, TypeError) as exc:
            raise FedresursLotContentError("fedresurs_invalid_start_price", "Invalid Fedresurs lot price") from exc
        if price is not None and (not math.isfinite(price) or price < 0):
            raise FedresursLotContentError("fedresurs_invalid_start_price", "Invalid Fedresurs lot price")
        period, bidding_period = card.get("applicationPeriod") or {}, card.get("biddingPeriod") or {}
        message = card.get("message") or {}
        auction_type = (card.get("type") or {}).get("code") or {
            "Открытый аукцион": "OpenAuction", "Закрытый аукцион": "CloseAuction",
            "Открытый конкурс": "OpenConcours", "Закрытый конкурс": "CloseConcours",
            "Публичное предложение": "PublicOffer", "Закрытое публичное предложение": "ClosePublicOffer",
        }.get(str(bidding.get("type") or ""))
        # The observed public-offer priceReduction is prose, not a verified
        # machine-readable schedule. Never invent a current price from it.
        public_offer = auction_type in {"PublicOffer", "ClosePublicOffer"}
        standard_bidding = auction_type in {"OpenAuction", "CloseAuction", "OpenConcours", "CloseConcours"}
        current_price = price if standard_bidding and (
            state == "scheduled" or (state == "active" and status == "ApplicationSessionStarted")
        ) else None
        raw["current_price_evidence"] = "initial_before_bidding" if current_price is not None else "unverified"
        if lot.get("currentPrice") is not None:
            try:
                value = lot["currentPrice"]
                if isinstance(value, bool):
                    raise ValueError("Unexpected boolean price")
                observed = float(value)
                if not math.isfinite(observed) or observed <= 0:
                    raise ValueError("Invalid current price")
                current_price = observed
                raw["current_price_evidence"] = "explicit_lot_field"
            except (TypeError, ValueError):
                # An explicit but unusable current-price field does not
                # authorize substituting the initial amount.
                current_price = None
                raw["current_price_evidence"] = "invalid_lot_field"
        application_start = _clock(period.get("startDate"))
        application_deadline = _clock(period.get("endDate"))
        if application_start and application_deadline and application_start > application_deadline:
            application_start = application_deadline = None
            raw["date_conflicts"] = ["application_start_at", "application_deadline"]
        if public_offer:
            raw["auction_at_applicable"] = False
            if (state in {"active", "scheduled"} and application_deadline
                    and application_deadline <= to_moscow_datetime(datetime.now(timezone.utc))):
                raw["source_status_conflict"] = "public_offer_application_period_elapsed"
                raw["reported_auction_status"] = state
                state = "unknown"
        category = classify_category(title, description)
        if category == "other" and category_titles:
            category = classify_category(" ".join(category_titles), "")
        normalized = NormalizedLot(
            external_id=f"{guid}:{number}", source="fedresurs", source_system="fedresurs.ru",
            title=title, description=description[:5000], category=category,
            region_slug=None, region_name=None, address=extract_property_address(description),
            cadastral_number=cadastres[0] if len(cadastres) == 1 else None, vin=None, area=extract_area(description),
            start_price=price, current_price=current_price, auction_status=state,
            lot_url=f"https://fedresurs.ru/biddings/{guid}", source_url=f"https://fedresurs.ru/biddings/{guid}",
            detail_level="public_api_lot", raw_data=raw,
            published_at=_to_datetime(message.get("datePublish") or bidding.get("dateCreate")),
            procedure_number=bidding.get("number") or card.get("number"), efresb_message_number=message.get("number"),
            debtor_name=(card.get("debtor") or bidding.get("bankrupt") or {}).get("name"),
            platform_name=(card.get("tradePlace") or bidding.get("tradePlace") or {}).get("name"),
            organizer_name=(card.get("organizer") or {}).get("name"),
            auction_manager_name=(card.get("arbitrManager") or {}).get("name"),
            bankruptcy_case_number=(card.get("legalCase") or {}).get("number"),
            application_start_at=application_start,
            application_deadline=application_deadline,
            auction_at=None if public_offer else _clock(bidding_period.get("startDate")),
            deposit_percent=lot.get("advancePercent"), auction_step_percent=lot.get("stepPricePercent"),
            auction_step_amount=lot.get("stepPrice"), auction_type=auction_type,
        )
        codes = asset_region_codes(normalized)
        if len(codes) == 1:
            code = next(iter(codes))
            raw["region_code"] = code
            normalized.region_name = REGIONS_BY_CODE[code].name
        return normalized

    def fetch_lot_sync(self, external_id: str) -> NormalizedLot:
        guid, number = external_id.rsplit(":", 1)
        guid = str(UUID(guid))
        if not number.isdigit() or int(number) < 1:
            raise ValueError("Invalid Fedresurs lot identity")
        card = self._get(f"biddings/{guid}")
        main = self._get(f"biddings/{guid}/main")
        from bankrotai.connectors.registry.fedresurs_nationwide import individual_rows

        for row in individual_rows(self, guid):
            if str(row.get("number")) == number:
                return self._normalize(guid, main, card, row)
        raise FedresursPublicError("Fedresurs lot was not found in its bidding")

    async def fetch_lot(self, external_id: str) -> NormalizedLot:
        return await asyncio.to_thread(self.fetch_lot_sync, external_id)

    async def healthcheck(self) -> ConnectorHealth:
        try:
            payload = await asyncio.to_thread(self._get, "biddings", {"limit": 1, "offset": 0, "onlyAvailableToParticipate": "true"})
            rows, found = self._page(payload)
            if len(rows) != min(1, found):
                raise FedresursPublicError("Incomplete Fedresurs health probe")
            return ConnectorHealth("healthy", "Public Fedresurs catalogue is available")
        except Exception as exc:
            return ConnectorHealth("unavailable", str(exc))
