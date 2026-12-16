from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from urllib.parse import parse_qs, urldefrag, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from bankrotai.domain import NormalizedLot
from bankrotai.services.asset_category import explicit_nonproperty_category
from bankrotai.regions import normalize_region_code
from bankrotai.scraper_contracts import TorgiRussiaSearchFilters, parse_money
from bankrotai.torgi_russia_detail_fields import (
    catalogue_dates, collect_timeline_labels, detail_stage_fields, extract_detail_property_address, parse_detail_datetime,
)
from bankrotai.torgi_russia_address import property_location
from bankrotai.torgi_russia_status import public_auction_status
from bankrotai.torgi_russia_title_recovery import classify_rejections, recover_empty_title, recovery_failure_code
from bankrotai.torgi_russia_payload import extract_next_flight_text, extract_named_json_value
BASE_URL = "https://xn----etbpba5admdlad.xn--p1ai"
PUBLIC_SEARCH_PATH = "/search"
PUBLIC_API_SEARCH_URL = "https://xn--80aqu.xn----etbpba5admdlad.xn--p1ai/api/v2/search"
PUBLIC_PAGE_SIZE = 24
REAL_ESTATE_CATEGORY_IDS = (7, 33, 343, 9, 18, 17, 16)
# The public catalog's regions[] parameter is an internal sequential filter ID,
# not the canonical subject code after 79. Verified live on 2026-09-28:
# 80=Nenets AO, 81=KhMAO, 82=Chukotka, 83=Yamal, 84=Crimea,
# 85=Sevastopol, 86="other territories". IDs 87+ currently return no rows.
PUBLIC_REGION_FILTER_EXPECTATIONS: dict[int, str | None] = {
    **{region_id: str(region_id).zfill(2) for region_id in range(1, 80)},
    80: "83",
    81: "86",
    82: "87",
    83: "89",
    84: "82",
    85: "92",
    86: None,
}
PUBLIC_REGION_FILTER_IDS = tuple(PUBLIC_REGION_FILTER_EXPECTATIONS)
PUBLIC_OTHER_REGION_TITLE = "Иные территории, включая город и космодром Байконур"
CADASTRAL_RE = re.compile(r"(?<![\d:])\d{2}\s*:\s*\d{1,3}\s*:\s*\d{5,9}\s*:\s*\d{1,10}(?![\d:])")
def canonical_lot_id(value: object) -> int | None:
    """Accept positive provider ids, including canonical Laravel decimal strings."""
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value):
        return int(value)
    return None


def _pagination_int(value: object, *, minimum: int = 0) -> int | None:
    if type(value) is int:
        return value if value >= minimum else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        return int(value) if int(value) >= minimum else None
    return None


def checked_page_metadata(meta: dict, page: int, *, transport: str) -> dict:
    observed = _pagination_int(meta.get("current_page"), minimum=1)
    if observed != page:
        raise RuntimeError(
            f"Torgi Russia {transport} returned the wrong page; requested={page} observed={observed}"
        )
    total = _pagination_int(meta.get("total"))
    size = _pagination_int(meta.get("per_page"), minimum=1)
    last = _pagination_int(meta.get("last_page"), minimum=1)
    if last is None and meta.get("last_page") is None and total is not None and size is not None:
        last = max(1, (total + size - 1) // size)
    if last is None or last < page:
        raise RuntimeError(f"Torgi Russia {transport} pagination end is unverified; page={page}")
    if total is not None and size is not None and total > last * size:
        raise RuntimeError(f"Torgi Russia {transport} pagination contradicts total; page={page}")
    return {"has_more": page < last, "total_pages": last, "total": total, "per_page": size}


def structured_cadastres(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    result = [
        normalize_cadastral_number(item) for item in value
        if isinstance(item, str) and CADASTRAL_RE.fullmatch(item.strip())
    ]
    return list(dict.fromkeys(result))


def primary_cadastral_number(values: list[str]) -> str | None:
    unique = list(dict.fromkeys(values))
    return unique[0] if len(unique) == 1 else None


LOT_OBJECT_START_RE = re.compile(r'\{"id":\d+,"title":')
TORGI_RUSSIA_RETRY_DELAYS_SECONDS = (1, 2, 4, 8)
TORGI_RUSSIA_RETRY_STATUS_CODES = frozenset({502, 503, 504})
def normalize_cadastral_number(value: str) -> str:
    return re.sub(r"\s+", "", value or "")


@dataclass(slots=True)
class TorgiRussiaDetails:
    torgi_russia_url: str | None = None
    gis_torgi_url: str | None = None
    etp_url: str | None = None
    image_urls: list[str] = field(default_factory=list)
    cadastral_numbers: list[str] = field(default_factory=list)
    description: str | None = None
    procedure_number: str | None = None
    address: str | None = None
    category: str | None = None
    auction_status: str | None = None
    application_start_at: datetime | None = None
    application_deadline: datetime | None = None
    auction_at: datetime | None = None
    trade_form: str | None = None
    detail_identity_verified: bool = False
    detail_external_id: str | None = None
    date_conflicts: set[str] = field(default_factory=set)

    def as_dict(self) -> dict:
        return {
            "torgi_russia_url": self.torgi_russia_url,
            "gis_torgi_url": self.gis_torgi_url,
            "etp_url": self.etp_url,
            "torgi_russia_image_urls": list(self.image_urls),
            "cadastral_numbers": list(self.cadastral_numbers),
            "description": self.description,
            "address": self.address,
            "category": self.category,
            "auction_status": self.auction_status,
            "application_start_at": self.application_start_at.isoformat() if self.application_start_at else None,
            "application_deadline": self.application_deadline.isoformat() if self.application_deadline else None,
            "auction_at": self.auction_at.isoformat() if self.auction_at else None,
            "date_conflicts": sorted(self.date_conflicts),
            "detail_identity_verified": self.detail_identity_verified,
            "detail_external_id": self.detail_external_id,
        }


class TorgiRussiaClient:
    """Read the public Next.js site without depending on the retired API host."""
    def __init__(self, *, timeout: float = 30, session: requests.Session | None = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Cache-Control": "no-cache",
            }
        )

    def _get_with_retry(self, url: str, *, params=None):
        """GET with bounded retries for transient transport/upstream failures only."""
        for attempt in range(len(TORGI_RUSSIA_RETRY_DELAYS_SECONDS) + 1):
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
                status_code = int(getattr(response, "status_code", 0) or 0)
                if status_code in TORGI_RUSSIA_RETRY_STATUS_CODES:
                    if attempt >= len(TORGI_RUSSIA_RETRY_DELAYS_SECONDS):
                        response.raise_for_status()
                        return response
                    time.sleep(TORGI_RUSSIA_RETRY_DELAYS_SECONDS[attempt])
                    continue
                response.raise_for_status()
                return response
            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ):
                if attempt >= len(TORGI_RUSSIA_RETRY_DELAYS_SECONDS):
                    raise
                time.sleep(TORGI_RUSSIA_RETRY_DELAYS_SECONDS[attempt])
        raise RuntimeError("Torgi Russia request retry loop exhausted unexpectedly")

    def _post_json_with_retry(self, url: str, *, payload: dict[str, object]):
        """POST the browser-observed JSON contract with bounded retries."""
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": BASE_URL,
            "Referer": f"{BASE_URL}/",
        }
        for attempt in range(len(TORGI_RUSSIA_RETRY_DELAYS_SECONDS) + 1):
            try:
                response = self.session.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self.timeout,
                )
                status_code = int(getattr(response, "status_code", 0) or 0)
                if status_code in TORGI_RUSSIA_RETRY_STATUS_CODES:
                    if attempt >= len(TORGI_RUSSIA_RETRY_DELAYS_SECONDS):
                        response.raise_for_status()
                        return response
                    time.sleep(TORGI_RUSSIA_RETRY_DELAYS_SECONDS[attempt])
                    continue
                response.raise_for_status()
                return response
            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ):
                if attempt >= len(TORGI_RUSSIA_RETRY_DELAYS_SECONDS):
                    raise
                time.sleep(TORGI_RUSSIA_RETRY_DELAYS_SECONDS[attempt])
        raise RuntimeError("Torgi Russia JSON request retry loop exhausted unexpectedly")

    def find_by_cadastral_numbers(self, values: list[str]) -> TorgiRussiaDetails | None:
        cadastral_numbers = [normalize_cadastral_number(value) for value in values if value]
        for cadastral_number in dict.fromkeys(cadastral_numbers):
            response = self._get_with_retry(
                urljoin(BASE_URL, PUBLIC_SEARCH_PATH),
                params={"search": cadastral_number, "page": 1},
            )
            records, _ = self.parse_next_search_payload(
                response.text,
                page_url=response.url,
                current_page=1,
            )
            lot_url = self._matching_lot_url_from_payload({"data": records}, cadastral_number)
            if lot_url:
                detail = self._get_with_retry(lot_url)
                return self.parse_lot_page(detail.text, detail.url or lot_url)
        return None

    def search_lots(self, filters: TorgiRussiaSearchFilters) -> tuple[list[NormalizedLot], dict]:
        page = max(1, int(filters.page))
        category_ids = (
            REAL_ESTATE_CATEGORY_IDS
            if str(filters.category_id) == "6"
            else (int(filters.category_id),)
        )
        params: list[tuple[str, str | int]] = [("search", "")]
        params.extend(("categorie_childs[]", category_id) for category_id in category_ids)
        params.append(("page", page))
        if filters.history_only:
            params.append(("history_only", 1))
        if filters.region_id is not None:
            params.append(("regions[]", int(filters.region_id)))

        transport = "public-nextjs-html"
        api_payload: dict | None = None
        if page == 1:
            response = self._get_with_retry(
                urljoin(BASE_URL, PUBLIC_SEARCH_PATH),
                params=params,
            )
            records, page_meta = self.parse_next_search_payload(
                response.text,
                page_url=response.url,
                current_page=page,
            )
        else:
            # The public /search route always embeds page=1 in its SSR flight
            # payload, even when the browser URL says page=2+. The hydrated UI
            # obtains the requested page from this first-party API. Reading SSR
            # again would repeat page 1 and falsely stop every regional scan.
            request_payload: dict[str, object] = {
                "search": "",
                "history_only": int(filters.history_only),
                "categorie_childs": list(category_ids),
                "regions": [],
                "page": page,
            }
            if filters.region_id is not None:
                request_payload["regions"] = [int(filters.region_id)]
            response = self._post_json_with_retry(
                PUBLIC_API_SEARCH_URL,
                payload=request_payload,
            )
            try:
                candidate = response.json()
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    f"Torgi Russia public page API returned invalid JSON; page={page}"
                ) from exc
            if not isinstance(candidate, dict) or not isinstance(candidate.get("data"), list):
                raise RuntimeError(
                    f"Torgi Russia public page API schema is invalid; page={page}"
                )
            api_payload = candidate
            candidate_meta = candidate.get("meta")
            if candidate_meta is None:
                # Retain compatibility with the briefly observed flat fixture,
                # but prefer the real Laravel-style {data, links, meta} contract.
                candidate_meta = {
                    key: candidate.get(key)
                    for key in ("current_page", "last_page", "total", "per_page")
                }
            if not isinstance(candidate_meta, dict):
                raise RuntimeError(
                    f"Torgi Russia public page API pagination schema is invalid; page={page}"
                )
            api_meta = candidate_meta
            records = candidate["data"]
            page_meta = checked_page_metadata(api_meta, page, transport="public page API")
            transport = "public-first-party-json"

        # Do not accept a 200 interstitial, unrecognised SSR schema or
        # silently dropped lot records as an empty/complete catalogue page.
        # A legitimate empty region still carries explicit initialLots=[] and
        # initialMeta with total=0. Never publish missing-lot archival evidence
        # after parsing a page whose data contract cannot be proven.
        if transport == "public-nextjs-html":
            flight = self._extract_next_flight_text(response.text)
            initial_lots = self._extract_named_json_value(flight, "initialLots")
            initial_meta = self._extract_named_json_value(flight, "initialMeta")
            if not isinstance(initial_lots, list) or not isinstance(initial_meta, dict):
                fingerprint = sha256(response.content).hexdigest()[:16] if hasattr(response, "content") else sha256(response.text.encode("utf-8")).hexdigest()[:16]
                raise RuntimeError(
                    "Torgi Russia public search SSR schema is missing or invalid; "
                    f"page={page} region_id={filters.region_id} "
                    f"html_sha256_prefix={fingerprint} "
                    "(possible upstream layout change or access interstitial)"
                )
            if not records and initial_lots:
                raise RuntimeError(
                    "Torgi Russia public search lost records while parsing nonempty initialLots; "
                    f"page={page} region_id={filters.region_id}"
                )
            reported_total = page_meta.get("total")
            if not records and page_meta.get("total") != 0:
                raise RuntimeError(
                    "Torgi Russia public search reported positive total but parsed zero lots; "
                    f"page={page} region_id={filters.region_id} total={reported_total}"
                )
        elif not records and api_payload is not None:
            raise RuntimeError(
                "Torgi Russia public page API returned an empty advertised page; "
                f"page={page} region_id={filters.region_id}"
            )

        if filters.region_id is not None and records:
            source_region_id = int(filters.region_id)
            expected_code = PUBLIC_REGION_FILTER_EXPECTATIONS.get(source_region_id)
            raw_titles = {
                str(
                    item.get("region_title")
                    or (
                        item.get("region", {}).get("title")
                        if isinstance(item.get("region"), dict) else ""
                    )
                    or ""
                ).strip()
                for item in records
                if isinstance(item, dict) and (
                    item.get("region_title")
                    or (isinstance(item.get("region"), dict) and item.get("region", {}).get("title"))
                )
            }
            if source_region_id not in PUBLIC_REGION_FILTER_EXPECTATIONS:
                raise RuntimeError(
                    "Torgi Russia public region filter is not supported: "
                    f"source_region_id={source_region_id}"
                )
            if expected_code is None:
                if raw_titles != {PUBLIC_OTHER_REGION_TITLE}:
                    raise RuntimeError(
                        "Torgi Russia public region filter was not applied: "
                        f"source_region_id={source_region_id} expected={PUBLIC_OTHER_REGION_TITLE!r} "
                        f"observed={sorted(raw_titles)}"
                    )
            else:
                observed_codes = {
                    code
                    for title in raw_titles
                    for code in [normalize_region_code(title)]
                    if code is not None
                }
                if observed_codes != {expected_code}:
                    raise RuntimeError(
                        "Torgi Russia public region filter was not applied: "
                        f"source_region_id={source_region_id} expected={expected_code} "
                        f"observed={sorted(observed_codes)} titles={sorted(raw_titles)}"
                    )

        row_ids = [canonical_lot_id(item.get("id")) for item in records if isinstance(item, dict)]
        valid_ids = [item for item in row_ids if item is not None]
        if len(valid_ids) != len(set(valid_ids)):
            raise RuntimeError(f"Torgi Russia repeated lot identity within page; page={page}")
        recovered_records: list = []
        recovery_failures: dict[str, str] = {}
        for item in records:
            if isinstance(item, dict) and not str(item.get("title") or "").strip():
                try:
                    item = recover_empty_title(
                        item,
                        base_url=BASE_URL,
                        get_with_retry=self._get_with_retry,
                        extract_records=self._extract_public_lot_records,
                        parse_price=parse_money,
                    )
                except (RuntimeError, ValueError, requests.RequestException) as exc:
                    recovery_failures[str(item.get("id"))] = recovery_failure_code(exc)
            recovered_records.append(item)
        records = recovered_records

        payload = {"data": records}
        lots = self.parse_search_payload(payload, history_only=filters.history_only)
        rejection_counts: dict[str, int] = {}
        quarantine_samples: list[dict[str, str | None]] = []
        if len(lots) != len(records):
            rejection_counts, quarantine_samples = classify_rejections(
                records, lots, recovery_failures,
            )
            rejected = sum(rejection_counts.values())
            if rejected > 3:
                raise RuntimeError(
                    "Torgi Russia page has systemic malformed records; "
                    f"page={page} region_id={filters.region_id} "
                    f"records={len(records)} normalized={len(lots)} "
                    f"rejections={json.dumps(rejection_counts, sort_keys=True)}"
                )
        for lot in lots:
            raw = dict(lot.raw_data or {})
            raw["raw_endpoint"] = response.url
            raw["transport"] = transport
            lot.raw_data = raw

        return lots, {
            "source": "torgi-russia.ru",
            "page": page,
            "loaded": len(lots),
            "has_more": bool(page_meta["has_more"]),
            "total_pages": page_meta["total_pages"],
            "total": page_meta.get("total"),
            "per_page": page_meta.get("per_page"),
            "catalogue_rows": len(records),
            "catalogue_ids": valid_ids,
            "raw_endpoint": response.url,
            "region_id": filters.region_id,
            "transport": transport,
            "quarantined_records": sum(rejection_counts.values()),
            "quarantine_reasons": rejection_counts,
            "quarantine_samples": quarantine_samples,
            "complete_source_inventory": False,
            "safe_for_archival": False,
        }

    def fetch_lot_page(self, external_id: str) -> tuple[str, str]:
        numeric_id = external_id.rsplit(":", 1)[-1]
        lot_url = urljoin(BASE_URL, f"/lot/{numeric_id}")
        response = self._get_with_retry(lot_url)
        final_url = response.url or lot_url
        if (urlparse(final_url).path.rstrip("/") != f"/lot/{numeric_id}"
                or str(urlparse(final_url).hostname).encode("idna").decode() != urlparse(BASE_URL).hostname):
            raise RuntimeError("Torgi Russia detail redirect changed source identity")
        return response.text, final_url

    @staticmethod
    def _extract_next_flight_text(html: str) -> str:
        return extract_next_flight_text(html)

    @staticmethod
    def _extract_named_json_value(text: str, key: str):
        return extract_named_json_value(text, key)

    @staticmethod
    def _extract_balanced_json_object(text: str, start: int) -> str | None:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start : index + 1]
        return None

    @classmethod
    def _extract_public_lot_records(cls, html: str, *, require_linked: bool = True) -> list[dict]:
        flight = cls._extract_next_flight_text(html)
        initial_lots = cls._extract_named_json_value(flight, "initialLots")
        records: dict[int, dict] = {}
        def add_record(item) -> None:
            if not isinstance(item, dict) or canonical_lot_id(item.get("id")) is None:
                return
            if not isinstance(item.get("title"), str):
                return
            region, region_title = item.get("region"), item.get("region_title")
            if not isinstance(region, dict) and not isinstance(region_title, str):
                return
            if "start_price" in item or "current_price" in item:
                records.setdefault(canonical_lot_id(item["id"]), item)
        # The explicitly named catalogue array owns this page. Do not erase
        # bad rows before quarantine or replace them with recommendation data.
        if require_linked and isinstance(initial_lots, list):
            return initial_lots
        if isinstance(initial_lots, list):
            for item in initial_lots:
                if isinstance(item, dict) and canonical_lot_id(item.get("id")) is not None:
                    records.setdefault(canonical_lot_id(item["id"]), item)
        cursor, marker = 0, '"lot":'
        while (start := flight.find(marker, cursor)) >= 0:
            value_start = start + len(marker)
            try:
                item, cursor = json.JSONDecoder().raw_decode(flight, value_start)
            except (TypeError, ValueError, json.JSONDecodeError):
                cursor = value_start
                continue
            add_record(item)
        for match in LOT_OBJECT_START_RE.finditer(flight):
            raw_object = cls._extract_balanced_json_object(flight, match.start())
            if raw_object is None:
                continue
            try:
                item = json.loads(raw_object)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            add_record(item)
        soup = BeautifulSoup(html, "html.parser")
        linked_ids: set[int] = set()
        for anchor in soup.select("a[href*='/lot/']"):
            candidate = urljoin(BASE_URL, str(anchor.get("href") or ""))
            link_match = re.fullmatch(r"/lot/(\d+)/?", urlparse(candidate).path)
            if link_match:
                linked_ids.add(int(link_match.group(1)))
        if require_linked and linked_ids:
            records = {key: value for key, value in records.items() if key in linked_ids}
        return list(records.values())

    @staticmethod
    def _pagination_metadata(html: str, *, page_url: str, current_page: int, loaded: int) -> dict:
        flight = TorgiRussiaClient._extract_next_flight_text(html)
        initial_meta = TorgiRussiaClient._extract_named_json_value(flight, "initialMeta")
        if isinstance(initial_meta, dict):
            return checked_page_metadata(initial_meta, current_page, transport="public search SSR")

        last_page_match = re.search(r'"(?:last_page|lastPage)"\s*:\s*(\d+)', flight)
        total_match = re.search(r'"total"\s*:\s*(\d+)', flight)
        if last_page_match:
            last_page = max(current_page, int(last_page_match.group(1)))
            return {
                "has_more": current_page < last_page,
                "total_pages": last_page,
                "total": int(total_match.group(1)) if total_match else None,
                "per_page": None,
            }

        soup = BeautifulSoup(html, "html.parser")
        observed_pages: set[int] = {max(1, current_page)}
        for anchor in soup.select("a[href]"):
            candidate = urljoin(page_url, str(anchor.get("href") or ""))
            try:
                values = parse_qs(urlparse(candidate).query).get("page") or []
                observed_pages.update(int(value) for value in values if str(value).isdigit())
            except (TypeError, ValueError):
                continue

        larger_pages = [page for page in observed_pages if page > current_page]
        if larger_pages:
            return {
                "has_more": True,
                "total_pages": max(observed_pages),
                "total": None,
                "per_page": None,
            }

        # The verified new SSR search renders 24 lots per page. If pagination
        # controls are client-only, one extra request after an exact full final
        # page is harmless and safer than silently truncating a complete source.
        has_more = loaded >= PUBLIC_PAGE_SIZE
        return {
            "has_more": has_more,
            "total_pages": current_page + 1 if has_more else current_page,
            "total": None,
            "per_page": PUBLIC_PAGE_SIZE,
        }

    @classmethod
    def parse_next_search_payload(
        cls,
        html: str,
        *,
        page_url: str,
        current_page: int,
    ) -> tuple[list[dict], dict]:
        records = cls._extract_public_lot_records(html)
        metadata = cls._pagination_metadata(
            html,
            page_url=page_url,
            current_page=current_page,
            loaded=len(records),
        )
        return records, metadata

    _property_address_from_description = staticmethod(extract_detail_property_address)

    @classmethod
    def parse_detail_payload(cls, data: dict) -> dict:
        information_html = str(data.get("information") or "")
        description = BeautifulSoup(information_html, "html.parser").get_text("\n", strip=True)
        cadastres = structured_cadastres(data.get("cadastrals"))
        if not cadastres:
            # Stop at separately labelled contact/instructions sections: their
            # cadastral identifiers do not belong to this lot.
            property_text = re.split(
                r"(?:^|[;\n]|\.\s+)\s*(?:организатор торгов|арбитражный управляющий|"
                r"порядок ознакомления|адрес осмотра|контактные данные)\b",
                description, maxsplit=1, flags=re.I,
            )[0]
            cadastres = [normalize_cadastral_number(value) for value in CADASTRAL_RE.findall(property_text)]
        address = cls._property_address_from_description(description)
        raw_pictures = data.get("pictures")
        pictures: list = raw_pictures if isinstance(raw_pictures, list) else []
        image_urls = [
            str(item.get("link") or item.get("url") or item.get("thumb_link"))
            for item in pictures
            if isinstance(item, dict) and (item.get("link") or item.get("url") or item.get("thumb_link"))
        ]
        return {
            "description": description,
            "address": address,
            "cadastral_numbers": list(dict.fromkeys(cadastres)),
            "image_urls": list(dict.fromkeys(image_urls)),
            "etp_url": data.get("trade_link"),
            "source_status": data.get("status"),
            "updated_at": data.get("updated_at"),
            **detail_stage_fields(data),
        }

    @staticmethod
    def parse_search_payload(payload: object, *, history_only: bool = False) -> list[NormalizedLot]:
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise RuntimeError("Torgi Russia search returned an invalid payload")
        lots: list[NormalizedLot] = []
        for item in payload["data"]:
            if not isinstance(item, dict):
                continue
            raw_id = canonical_lot_id(item.get("id"))
            if raw_id is None:
                continue
            external_id = str(raw_id)
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            region_value = item.get("region")
            region: dict = region_value if isinstance(region_value, dict) else {}
            region_name = (
                str(item.get("region_title") or region.get("title") or "").strip()
                or None
            )
            status_value = item.get("status")
            status = (
                status_value
                if isinstance(status_value, (dict, str))
                else {}
            )
            pictures_value = item.get("pictures")
            pictures: list = pictures_value if isinstance(pictures_value, list) else []
            photos = [
                str(picture.get("url") or picture.get("link") or picture.get("thumb_link"))
                for picture in pictures
                if isinstance(picture, dict)
                and (picture.get("url") or picture.get("link") or picture.get("thumb_link"))
            ]
            explicit_cadastres = structured_cadastres(item.get("cadastrals"))
            cadastres = explicit_cadastres or [
                normalize_cadastral_number(value) for value in CADASTRAL_RE.findall(title)
            ]
            address = property_location(title)
            lot_url = urljoin(BASE_URL, f"/lot/{external_id}")
            start_price = parse_money(str(item.get("start_price") or ""))
            current_price = parse_money(str(item.get("current_price") or ""))
            start, deadline, auction = catalogue_dates(item)
            trade_type_value = item.get("trade_type") or item.get("trade_type_title")
            if isinstance(trade_type_value, dict):
                auction_type = str(
                    trade_type_value.get("title")
                    or trade_type_value.get("name")
                    or trade_type_value.get("id")
                    or ""
                ).strip() or None
            else:
                auction_type = str(trade_type_value or "").strip() or None
            lots.append(
                NormalizedLot(
                    external_id=f"torgi-russia:{external_id}",
                    source="torgi-russia",
                    source_system="torgi-russia.ru",
                    title=title[:500],
                    description=title[:5000],
                    category=explicit_nonproperty_category(title) or "real_estate",
                    region_slug=normalize_region_code(region_name),
                    region_name=region_name,
                    address=address,
                    cadastral_number=primary_cadastral_number(cadastres),
                    vin=None,
                    area=None,
                    start_price=start_price,
                    current_price=current_price,
                    auction_status=public_auction_status(status, history_only=history_only),
                    auction_type=auction_type,
                    application_start_at=start,
                    application_deadline=deadline,
                    auction_at=auction,
                    auction_timezone="Europe/Moscow" if start or deadline or auction else None,
                    lot_url=lot_url,
                    source_url=lot_url,
                    detail_level="search",
                    raw_data={
                        "raw_endpoint": urljoin(BASE_URL, PUBLIC_SEARCH_PATH),
                        "image_urls": list(dict.fromkeys(photos)),
                        "cadastral_numbers": list(dict.fromkeys(cadastres)),
                        "property_address_evidence": "catalogue" if address else "unobserved",
                        "property_cadastre_evidence": (
                            "catalogue_structured" if explicit_cadastres else "catalogue" if cadastres else "unobserved"
                        ),
                        "source_status": status,
                        "trade_link": item.get("trade_link"),
                        "category_ids": item.get("category_ids"),
                        "marketplace": item.get("marketplace") or item.get("marketplace_title"),
                        "trade_type": trade_type_value,
                        "trade_form": item.get("trade_form"),
                        "title_evidence": item.get("title_evidence") or "catalogue",
                        "title_evidence_url": item.get("title_evidence_url"),
                        "title_evidence_canonical_url": item.get("title_evidence_canonical_url"),
                        "title_evidence_external_id": item.get("title_evidence_external_id"),
                        "begin_offer_time": item.get("begin_offer_time"),
                        "status_id": item.get("status_id"),
                        "days_remaining": item.get("days_remaining"),
                        "listing_fingerprint": sha256(
                            json.dumps(
                                {
                                    "title": title,
                                    "address": address,
                                    "start_price": start_price,
                                    "current_price": current_price,
                                    "photos": photos,
                                    "status": status,
                                },
                                ensure_ascii=False,
                                sort_keys=True,
                            ).encode()
                        ).hexdigest(),
                    },
                )
            )
        return lots

    @staticmethod
    def _matching_lot_url_from_payload(payload: object, cadastral_number: str) -> str | None:
        expected = normalize_cadastral_number(cadastral_number)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return None
        for item in payload["data"]:
            if not isinstance(item, dict):
                continue
            observed = {
                normalize_cadastral_number(value)
                for value in CADASTRAL_RE.findall(str(item.get("title") or ""))
            }
            identity = canonical_lot_id(item.get("id"))
            if expected in observed and identity is not None:
                return urljoin(BASE_URL, f"/lot/{identity}")
        return None

    @staticmethod
    def parse_search_page(html: str, page_url: str) -> list[NormalizedLot]:
        """Compatibility parser for the pre-Next.js card markup."""
        soup = BeautifulSoup(html, "html.parser")
        lots: list[NormalizedLot] = []
        for card in soup.select("main article.card"):
            title_link = card.select_one("h3.card__title a[href*='/lot/']")
            if title_link is None:
                continue
            lot_url = urljoin(page_url, str(title_link.get("href") or ""))
            match = re.search(r"/lot/(\d+)", urlparse(lot_url).path)
            if match is None:
                continue
            external_id = match.group(1)
            title = title_link.get_text(" ", strip=True)
            excerpt = card.select_one(".card__excerpt")
            description = excerpt.get_text(" ", strip=True) if excerpt else title
            bid = card.select_one(".card__bids")
            start_price = parse_money(str(bid.get("data-start-bid") or "")) if bid else None
            current_price = parse_money(str(bid.get("data-current-bid") or "")) if bid else None
            meta = [item.get_text(" ", strip=True) for item in card.select(".card-meta__item")]
            raw_status = card.select_one(".card__status, .card-status, [data-lot-status]")
            source_status = (
                str(raw_status.get("data-lot-status") or "").strip()
                or raw_status.get_text(" ", strip=True)
            ) if raw_status else ""
            region_name = next((item for item in meta if normalize_region_code(item)), None)
            region_code = normalize_region_code(region_name)
            cadastres = [
                normalize_cadastral_number(item)
                for item in CADASTRAL_RE.findall(f"{title} {description}")
            ]
            address = property_location(title) or property_location(description)
            gallery = card.select_one(".card-gallery")
            photos: list[str] = []
            if gallery:
                try:
                    raw_photos = json.loads(str(gallery.get("data-photos") or "[]"))
                except (TypeError, ValueError, json.JSONDecodeError):
                    raw_photos = []
                photos = [
                    urljoin(page_url, str(item.get("url")))
                    for item in raw_photos
                    if isinstance(item, dict) and item.get("url")
                ]
            lots.append(
                NormalizedLot(
                    external_id=f"torgi-russia:{external_id}",
                    source="torgi-russia",
                    source_system="torgi-russia.ru",
                    title=title[:500],
                    description=description[:5000],
                    category="real_estate",
                    region_slug=region_code,
                    region_name=region_name,
                    address=address,
                    cadastral_number=primary_cadastral_number(cadastres),
                    vin=None,
                    area=None,
                    start_price=start_price,
                    current_price=current_price,
                    auction_status=public_auction_status(
                        source_status, history_only="history_only=1" in page_url
                    ),
                    lot_url=lot_url,
                    source_url=lot_url,
                    detail_level="search",
                    raw_data={
                        "raw_endpoint": page_url,
                        "image_urls": list(dict.fromkeys(photos)),
                        "cadastral_numbers": list(dict.fromkeys(cadastres)),
                        "listing_fingerprint": sha256(
                            json.dumps(
                                {
                                    "title": title,
                                    "description": description,
                                    "address": address,
                                    "start_price": start_price,
                                    "current_price": current_price,
                                    "photos": photos,
                                },
                                ensure_ascii=False,
                                sort_keys=True,
                            ).encode()
                        ).hexdigest(),
                    },
                )
            )
        return lots

    @staticmethod
    def _matching_lot_url(html: str, cadastral_number: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        expected = normalize_cadastral_number(cadastral_number)
        for article in soup.select("article"):
            observed = {
                normalize_cadastral_number(item)
                for item in CADASTRAL_RE.findall(article.get_text(" "))
            }
            if expected not in observed:
                continue
            for anchor in article.select('a[href*="/lot/"]'):
                candidate = urljoin(BASE_URL, str(anchor.get("href") or ""))
                parsed = urlparse(candidate)
                if re.fullmatch(r"/lot/\d+/?", parsed.path):
                    return urldefrag(candidate).url
        return None

    @classmethod
    def parse_lot_page(cls, html: str, page_url: str) -> TorgiRussiaDetails:
        from bankrotai.torgi_russia_scoped_detail import parse_structured_lot_page
        structured = parse_structured_lot_page(html, page_url, cls)
        if structured is not None:
            return structured
        soup = BeautifulSoup(html, "html.parser")
        labels: dict[str, str] = {}
        for term in soup.select("dt"):
            value = term.find_next_sibling("dd")
            if value:
                labels[term.get_text(" ", strip=True).lower()] = value.get_text(" ", strip=True)
        for row in soup.select("tr"):
            cells = row.select("th, td")
            if len(cells) >= 2:
                labels[cells[0].get_text(" ", strip=True).lower()] = cells[1].get_text(" ", strip=True)
        for row in soup.select(".lot-data__text"):
            label_node = row.select_one("span")
            if label_node is None:
                continue
            label = label_node.get_text(" ", strip=True).rstrip(":").casefold()
            value = row.get_text(" ", strip=True)
            prefix = label_node.get_text(" ", strip=True)
            if value.startswith(prefix):
                value = value[len(prefix) :].strip()
            if label and value:
                labels[label] = value

        for label, value in collect_timeline_labels(soup).items():
            labels.setdefault(label, value)

        def labelled(*needles: str) -> str | None:
            return next(
                (value for needle in needles for key, value in labels.items() if needle in key),
                None,
            )

        image_urls: list[str] = []
        gallery = soup.select_one("#lot-gallery[data-gallery]")
        if gallery:
            try:
                items = json.loads(str(gallery.get("data-gallery") or "[]"))
            except (TypeError, ValueError, json.JSONDecodeError):
                items = []
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                candidate = item.get("url") or item.get("src")
                if candidate:
                    image_urls.append(urljoin(page_url, str(candidate)))

        gis_torgi_url = None
        etp_url = None
        for anchor in soup.select("a[href]"):
            candidate = urljoin(page_url, str(anchor.get("href") or ""))
            parsed = urlparse(candidate)
            if "torgi.gov.ru" in parsed.netloc and "/lots/lot/" in parsed.path:
                gis_torgi_url = candidate
            if "lot-online.ru" in parsed.netloc:
                etp_url = candidate

        numeric_match = re.search(r"/lot/(\d+)", urlparse(page_url).path)
        flight_record = None
        if numeric_match:
            numeric_id = int(numeric_match.group(1))
            flight_record = next(
                (
                    item
                    for item in cls._extract_public_lot_records(html, require_linked=False)
                    if item.get("id") == numeric_id
                ),
                None,
            )
        flight_detail = cls.parse_detail_payload(flight_record) if isinstance(flight_record, dict) else {}

        labelled_description = labelled(
            "описание лота", "описание имущества", "сведения об имуществе"
        )
        description = (
            str(flight_detail.get("description") or "").strip()
            or str(labelled_description or "").strip()
            or None
        )
        property_address = cls._property_address_from_description(description or "")

        text = soup.get_text(" ", strip=True)
        cadastres = list(
            dict.fromkeys(
                [
                    *[normalize_cadastral_number(value) for value in CADASTRAL_RE.findall(text)],
                    *list(flight_detail.get("cadastral_numbers") or []),
                ]
            )
        )
        image_urls.extend(list(flight_detail.get("image_urls") or []))
        etp_url = flight_detail.get("etp_url") or etp_url

        return TorgiRussiaDetails(
            torgi_russia_url=urldefrag(page_url).url,
            gis_torgi_url=gis_torgi_url,
            etp_url=etp_url,
            image_urls=list(dict.fromkeys(image_urls)),
            cadastral_numbers=cadastres,
            description=description,
            procedure_number=(
                match.group(0)
                if (match := re.search(r"\b[A-Z0-9]{7,12}-\d{4}-\d{4}-\d\b", text))
                else None
            ),
            address=(
                property_address
                or flight_detail.get("address")
                or labelled("адрес местонахождения имущества", "местонахождение имущества")
            ),
            category=labelled("категор", "вид имущества"),
            auction_status=public_auction_status(
                flight_detail.get("source_status")
                or labelled("статус торгов", "статус")
            ),
            application_start_at=(
                parse_detail_datetime(flight_detail.get("application_start_at"))
                or parse_detail_datetime(labelled(
                    "начало приема заявок",
                    "начало приёма заявок",
                    "начало подачи заявок",
                ))
            ),
            application_deadline=(
                parse_detail_datetime(flight_detail.get("application_deadline"))
                or parse_detail_datetime(labelled(
                    "конец приема заявок",
                    "конец приёма заявок",
                    "окончание приема заявок",
                    "окончание приёма заявок",
                    "конец подачи заявок",
                    "окончание подачи заявок",
                ))
            ),
            auction_at=(
                parse_detail_datetime(flight_detail.get("auction_at"))
                or parse_detail_datetime(labelled(
                    "дата торгов",
                    "дата аукцион",
                    "дата проведения",
                    "проведен",
                    "начало приема предложений о цене",
                    "начало приёма предложений о цене",
                    "начало приема ценовых предложений",
                    "начало приёма ценовых предложений",
                ))
            ),
        )
