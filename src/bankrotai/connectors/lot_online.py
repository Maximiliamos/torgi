"""Public RAD / ЛОТ-ОНЛАЙН catalogue client (BAT-308).

Behavior-preserving extraction of the original scraper implementation.
Import through bankrotai.scrapers remains supported and uses identical classes.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from threading import Lock
from dataclasses import replace
from datetime import datetime
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from bankrotai.connectors.transient_http import read_with_dns_retry
from bankrotai.connectors.exact_publication_unavailable import ExactPublicationUnavailable
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_address, extract_area, extract_cadastral_numbers
from bankrotai.logic import classify_category
from bankrotai.scraper_contracts import LotOnlineSearchFilters, parse_money
from bankrotai.services.catalogue_pagination import CataloguePageSignatures
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot


class LotOnlineClientError(RuntimeError):
    """User-facing error raised when the public RAD catalogue cannot be queried."""
    response: requests.Response | None = None


class LotOnlineClient:
    BASE_URL = "https://catalog.lot-online.ru"
    SEARCH_ENDPOINT = f"{BASE_URL}/index.php"
    RETRY_DELAYS_SECONDS = (1, 2, 4, 8)
    RETRY_STATUS_CODES = frozenset({502, 503, 504})
    DEFAULT_CATEGORY_ID = "1"
    CATEGORY_LABELS = {
        "1": "Недвижимое имущество",
        "9876": "Все категории",
    }
    # Values are public CS-Cart feature identifiers exposed by the catalogue.
    REGION_FEATURES = {
        "24392": "Ярославская область",
    }
    REGION_NAME_TO_FEATURE = {label.lower(): code for code, label in REGION_FEATURES.items()}

    def __init__(
        self,
        *,
        timeout: tuple[float, float] | float = (10, 60),
        session: requests.Session | None = None,
        diagnostics: bool = False,
    ) -> None:
        self.timeout = timeout
        self._sales_lock = Lock()
        self._sales_denied = False
        self._catalogue_signatures = CataloguePageSignatures("Lot Online")
        self.diagnostics = diagnostics
        self.session = session or requests.Session()
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/134.0 Safari/537.36 BankrotAI/1.0"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
        })

    def _get_with_retry(self, url: str, *, params: dict[str, str] | None = None):
        for attempt in range(len(self.RETRY_DELAYS_SECONDS) + 1):
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
                status_code = int(getattr(response, "status_code", 0) or 0)
                if status_code in self.RETRY_STATUS_CODES:
                    if attempt >= len(self.RETRY_DELAYS_SECONDS):
                        response.raise_for_status()
                        return response
                    time.sleep(self.RETRY_DELAYS_SECONDS[attempt])
                    continue
                response.raise_for_status()
                return response
            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ):
                if attempt >= len(self.RETRY_DELAYS_SECONDS):
                    raise
                time.sleep(self.RETRY_DELAYS_SECONDS[attempt])
        raise RuntimeError("Lot Online request retry loop exhausted unexpectedly")

    @classmethod
    def _region_feature_hash(cls, value: str | None) -> str | None:
        if not value:
            return None
        normalized = str(value).strip()
        if normalized.startswith("171-"):
            return normalized
        if normalized in {"76", "yaroslavl"}:
            normalized = "Ярославская область"
        feature = cls.REGION_NAME_TO_FEATURE.get(normalized.lower(), normalized)
        if not feature.isdigit():
            raise ValueError(f"Неизвестный регион ЛОТ-ОНЛАЙН: {value}")
        return f"171-{feature}"

    def _build_query_params(self, filters: LotOnlineSearchFilters) -> dict[str, str]:
        archive_mode = str(filters.archive_mode or "false").lower()
        if archive_mode not in {"false", "true", "all"}:
            raise ValueError("archive_mode должен быть false, true или all")
        page_size = max(12, min(int(filters.page_size or 96), 96))
        params = {
            "dispatch": "categories.view",
            "category_id": str(filters.category_id or self.DEFAULT_CATEGORY_ID),
            "filter_fields[is_aggregator]": "all",
            "filter_fields[is_archive]": archive_mode,
            "items_per_page": str(page_size),
            "page": str(max(1, int(filters.page or 1))),
        }
        if filters.search_text.strip():
            params["q"] = filters.search_text.strip()
        region_hash = self._region_feature_hash(filters.region_feature)
        if region_hash:
            params["features_hash"] = region_hash
        return params

    def _prepare_url(self, params: dict[str, str]) -> str:
        return f"{self.SEARCH_ENDPOINT}?{urlencode(params)}"

    @staticmethod
    def _detail_text(node: Any) -> str:
        value = node.get_text(" ", strip=True) if node is not None else ""
        value = re.sub(r"\s+", " ", value).strip()
        # Some catalogue responses have historically contained UTF-8 text
        # decoded once as latin-1. Repair only when the mojibake signature is
        # present; normal Russian text is left untouched.
        if ("Ð" in value or "Ñ" in value) and not re.search(r"[А-Яа-я]", value):
            try:
                value = value.encode("latin-1").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        return value

    @staticmethod
    def _compact_property_address(value: str | None) -> str | None:
        if not value:
            return None
        cleaned = re.sub(r"\s+", " ", value).strip(" ,.;")
        cleaned = re.split(
            r"[,;]?\s+(?=(?:с\s+земельным\s+участком|в\s+составе)\b)",
            cleaned,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" ,.;")
        return cleaned or None

    def fetch_detail_fields(self, url: str, *, expected_external_id: str | None = None) -> dict[str, Any]:
        """Fetch structured address/cadastre fields absent from listing cards."""
        try:
            response = self._get_with_retry(url)
        except requests.RequestException as exc:
            from bankrotai.connectors.lot_online_dates import catalogue_publication_id

            response = exc.response
            requested = catalogue_publication_id(url)
            returned = catalogue_publication_id(getattr(response, "url", None))
            expected = str(expected_external_id or "").removeprefix("lot-online:") or requested
            status = getattr(response, "status_code", None)
            if status in {404, 410} and requested is not None and requested == returned == expected:
                raise ExactPublicationUnavailable("lot-online.ru", f"http_{status}") from None
            error = LotOnlineClientError(f"Не удалось загрузить карточку ЛОТ-ОНЛАЙН: {exc}")
            error.response = exc.response
            raise error from exc
        fields = self.parse_detail_fields(response.content, response.url or url,
                                        expected_external_id=expected_external_id, requested_url=url)
        reference = fields.pop("sales_reference", None)
        primary = fields.get("primary_auction_url")
        from bankrotai.connectors.lot_online_dates import rad_no_separate_auction
        form = str(fields.get("auction_type") or "").casefold()
        no_separate_auction = rad_no_separate_auction(form)
        date_fields = ("application_start_at", "application_deadline") if no_separate_auction else (
            "application_start_at", "application_deadline", "auction_at",
        )
        is_auction = bool(re.search(r"\bаукцион\b", form))
        if (not primary and reference and ("публичн" in form or is_auction)
                and (not fields.get("application_start_at") or not fields.get("application_deadline")
                     or (is_auction and not fields.get("auction_at")))):
            from bankrotai.connectors.rad_sales import sales_period_dates
            # A refusal from the optional timetable is independent of the
            # verified catalogue card. Never follow it or retry in this walk.
            with self._sales_lock:
                linked = None
                deferred = self._sales_denied
                if not deferred:
                    linked = read_with_dns_retry(
                        lambda: self.session.get(reference[0], timeout=self.timeout, allow_redirects=False), method="get",
                        verified_supplement=fields.get("detail_identity_verified") is True,
                    )
                    if 300 <= linked.status_code < 400:
                        if (linked.status_code != 302 or linked.headers.get("Location") != "accessDenied.xhtml"
                                or not fields.get("detail_identity_verified")):
                            raise LotOnlineClientError("RAD sales redirect refused")
                        self._sales_denied = True
                        linked = None
            if linked is None:
                fields["linked_date_outcome"] = "sales_access_denied"
                fields["sales_deferred"] = deferred
            elif linked.status_code in {404, 410}:
                fields["linked_date_outcome"] = "publication_unavailable"
                fields["unavailable_primary_auction_url"] = reference[0]
            else:
                linked.raise_for_status()
                dates = sales_period_dates(
                    linked.content, reference=reference, http_date=linked.headers.get("Date"), auction=is_auction,
                    session=self.session, timeout=self.timeout,
                )
                # The public-offer catalogue can display any current stage deadline.
                # Preserve it alongside the complete verified schedule's final deadline.
                interim = dates.pop("sales_interim_deadlines", ())
                if (not is_auction and "публичн" in form and fields.get("detail_identity_verified")
                        and dates.get("primary_auction_identity_verified")
                        and dates.get("application_deadline")
                        and fields.get("application_deadline") in interim):
                    fields["catalogue_period_deadline"] = fields.pop("application_deadline")
                if any(fields.get(k) and fields[k] != dates.get(k) for k in date_fields if k in dates):
                    raise LotOnlineClientError("RAD sales dates conflict with catalogue")
                fields.update(dates)
        if primary and any(fields.get(field) is None for field in date_fields):
            from bankrotai.connectors.lot_online_dates import parse_primary_dates
            linked = read_with_dns_retry(
                lambda: self.session.get(primary, timeout=self.timeout, allow_redirects=False), method="get",
                verified_supplement=fields.get("detail_identity_verified") is True,
            )
            if 300 <= linked.status_code < 400:
                raise LotOnlineClientError("Primary RAD lot authentication required or redirect refused")
            if linked.status_code in {404, 410}:
                # The linked supplement disappeared, not the exact catalogue
                # publication. Keep the fields already observed on its live form.
                fields["linked_date_outcome"] = "publication_unavailable"
                fields["unavailable_primary_auction_url"] = fields.pop("primary_auction_url")
            else:
                linked.raise_for_status()
                primary_dates = parse_primary_dates(linked.content, primary)
                for key in date_fields:
                    if fields.get(key) and primary_dates.get(key) and fields[key] != primary_dates[key]:
                        raise LotOnlineClientError("RAD primary dates conflict with catalogue")
                for key, value in primary_dates.items():
                    if value is not None and not (no_separate_auction and key == "auction_at"):
                        fields[key] = value
        # Exchange / linked platform clocks can each be individually valid
        # yet belong to different revisions. Validate the merged observation
        # before either ingestion or the date-only worker can certify it.
        start = fields.get("application_start_at")
        end = fields.get("application_deadline")
        auction = fields.get("auction_at")
        if start and end and start > end:
            raise LotOnlineClientError("RAD application interval is inverted")
        if "аукцион" in form and auction and end and auction < end:
            raise LotOnlineClientError("RAD auction precedes the application deadline")
        return fields

    def parse_detail_fields(self, content: bytes, page_url: str, *,
                            expected_external_id: str | None = None,
                            requested_url: str | None = None) -> dict[str, Any]:
        requested = urlsplit(requested_url or page_url)
        final = urlsplit(page_url)
        if final.scheme != "https" or final.hostname != "catalog.lot-online.ru" or final.username or final.password:
            raise LotOnlineClientError("ЛОТ-ОНЛАЙН: detail URL is outside the exact source")
        expected = str(expected_external_id or "").removeprefix("lot-online:")
        requested_id = parse_qs(requested.query).get("product_id", [None])[0]
        if requested_id is None:
            match = re.fullmatch(r"/lot/(\d+)/?", requested.path)
            requested_id = match.group(1) if match else None
        expected = expected or str(requested_id or "")
        final_id = parse_qs(final.query).get("product_id", [None])[0]
        if final_id is None:
            match = re.fullmatch(r"/lot/(\d+)/?", final.path)
            final_id = match.group(1) if match else None
        if (not re.fullmatch(r"\d{1,20}", expected)
                or requested_id is not None and requested_id != expected
                or final_id is not None and final_id != expected):
            raise LotOnlineClientError("ЛОТ-ОНЛАЙН: requested detail identity mismatch")
        document = BeautifulSoup(content, "lxml")
        from bankrotai.connectors.lot_online_dates import embedded_timeline, primary_lot_url, rad_no_separate_auction
        from bankrotai.connectors.rad_sales import sales_reference, title_deadline
        rendered = embedded_timeline(document)
        for element in document(["script", "style", "noscript"]):
            element.decompose()
        visible_text = self._detail_text(document)
        if len(visible_text) < 20:
            raise LotOnlineClientError("ЛОТ-ОНЛАЙН: detail page is empty or script-only")
        forms = [form for form in document.select("form") if form.select_one("h1.ty-product-block-title") is not None]
        if len(forms) != 1:
            raise LotOnlineClientError("ЛОТ-ОНЛАЙН: exact main product form is missing or ambiguous")
        soup = forms[0]
        product = soup.select_one(f'input[name="product_data[{expected}][product_id]"]')
        if soup.get("name") != f"product_form_{expected}" or product is None or product.get("value") != expected:
            raise LotOnlineClientError("ЛОТ-ОНЛАЙН: main product identity mismatch")
        title_node = soup.select_one("h1.ty-product-block-title")
        from bankrotai.connectors.lot_online_dates import catalogue_clocks as clocks, catalogue_interval_clocks

        labelled: dict[str, str] = {}
        date_labels: dict[str, set[str]] = {}

        def add_label(label: str, value: str) -> None:
            if label and value:
                labelled[label] = value
                date_labels.setdefault(label.rstrip(":").strip().replace("ё", "е"), set()).add(value)
        for container in soup.select("dl > div"):
            label_node = container.find("dt")
            value_node = container.find("dd")
            label = self._detail_text(label_node).casefold()
            value = self._detail_text(value_node)
            add_label(label, value)
        for group in soup.select(".ty-control-group"):
            label = self._detail_text(group.select_one(".ty-control-group__label")).casefold()
            value = self._detail_text(group.select_one(".ty-control-group__item"))
            add_label(label, value)
        for row in soup.select(".row-request-date, .row-auction-date"):
            label = self._detail_text(row.select_one("dt, .label")).casefold()
            value = self._detail_text(row.select_one("dd"))
            add_label(label, value)

        def labelled_value(*needles: str) -> str | None:
            return next((value for label, value in labelled.items() if any(needle in label for needle in needles)), None)

        def labelled_text_clock(text: str, label_pattern: str) -> datetime | None:
            # Read only dates attached to an explicit label inside this exact
            # product form. A public-offer result date is not an auction date.
            label_re = re.compile(
                rf"(?<!\w)(?:{label_pattern})\s*[:\-]\s*(?:с\s*)?",
                re.I,
            )
            boundary_re = re.compile(
                r"(?<!\w)(?:начало\s+(?:при[её]ма|подачи|предоставления)\s+заявок|"
                r"окончание\s+(?:при[её]ма|подачи|предоставления)\s+заявок|"
                r"конец\s+(?:при[её]ма|подачи|предоставления)\s+заявок|"
                r"подведение\s+итогов(?:\s+на\s+ЭТП)?|дата\s+(?:торгов|аукциона))"
                r"(?:\s*[:\-]\s*|\s+)",
                re.I,
            )
            values: set[datetime] = set()
            ambiguous = False
            for match in label_re.finditer(text):
                end = min(len(text), match.end() + 180)
                next_label = next(
                    (item for item in boundary_re.finditer(text, match.end())
                     if item.start() < end),
                    None,
                )
                if next_label is not None:
                    end = next_label.start()
                dates = clocks(text[match.end():end])
                if len(dates) == 1:
                    values.add(dates[0])
                elif len(dates) > 1:
                    ambiguous = True
            return next(iter(values)) if len(values) == 1 and not ambiguous else None

        def merge_date(primary: datetime | None, fallback: datetime | None) -> datetime | None:
            if primary is not None and fallback is not None and primary != fallback:
                return None
            return primary or fallback

        day_labels = r"(?:прием\w*|подач\w*|предоставл\w*)\s+(?:заявок|заявлений)"
        start_pattern = rf"(?:(?:дата(?: и время)? )?(?:начала|начало)\s+{day_labels})"
        end_pattern = rf"(?:(?:дата(?: и время)? )?(?:окончания|окончание|конец)\s+{day_labels})"
        auction_pattern = (
            r"(?:дата\s+(?:и\s+время\s+)?(?:проведения\s+)?(?:торгов|аукциона)|"
            r"начало\s+(?:проведения\s+)?(?:торгов|аукциона))"
        )

        def unique_clock(values: set[datetime]) -> datetime | None:
            return next(iter(values)) if len(values) == 1 else None

        def application_period() -> tuple[set[datetime], set[datetime]]:
            starts: set[datetime] = set()
            ends: set[datetime] = set()
            for label, values in date_labels.items():
                if not re.search(day_labels, label):
                    continue
                for value in values:
                    found = clocks(value)
                    start_label = bool(re.fullmatch(start_pattern, label))
                    end_label = bool(re.fullmatch(end_pattern, label))
                    if start_label and len(found) == 1:
                        starts.add(found[0])
                    elif end_label and len(found) == 1:
                        ends.add(found[0])
                    elif ((("начал" in label and ("окончан" in label or "конец" in label))
                           or any(word in label for word in ("период", "срок"))) and len(found) == 2):
                        if interval := catalogue_interval_clocks(value):
                            starts.add(interval[0])
                            ends.add(interval[1])
            return starts, ends

        starts, deadlines = application_period()
        auctions = {
            time for label, values in date_labels.items()
            if re.fullmatch(auction_pattern, label)
            for value in values
            for parsed in (clocks(value),)
            for time in (parsed if len(parsed) <= 1 else catalogue_interval_clocks(value)[:1])
        }
        primary_url = primary_lot_url(soup)
        if rendered and primary_url and rendered[0] == primary_url.split("lotId=")[-1]:
            timeline = rendered[1]
            if interval := timeline.get("прием заявок"):
                starts.add(interval[0])
                deadlines.add(interval[1])
            if interval := timeline.get("время проведения"):
                auctions.add(interval[0])

        def date_field(values: set[datetime], fallback: datetime | None) -> datetime | None:
            return merge_date(unique_clock(values), fallback) if len(values) <= 1 else None

        form_text = self._detail_text(soup)
        application_start = date_field(starts, labelled_text_clock(form_text, start_pattern))
        application_deadline = date_field(deadlines, labelled_text_clock(form_text, end_pattern))
        auction_at = date_field(auctions, labelled_text_clock(form_text, auction_pattern))

        descriptions = [
            self._detail_text(node)
            for node in soup.select(".ty-product__full-description")
        ]
        description = max((value for value in descriptions if value), key=len, default="")
        page_text = " ".join((description, self._detail_text(title_node)))
        # A generic detail-page "Адрес" may belong to the seller or
        # auction venue. The full lot description identifies the property.
        # A generic "Адрес" label may describe a seller or organizer.
        # Prefer the lot's own description and product title, both scoped to
        # the exact opened asset, before any generic labelled fallback.
        title_text = self._detail_text(title_node)
        address = self._compact_property_address(
            extract_address(description)
            or extract_address(title_text)
            or labelled.get("адрес")
            or extract_address(page_text)
        )
        cadastral_numbers = extract_cadastral_numbers(page_text)
        if not cadastral_numbers:
            for group in soup.select(".ty-control-group"):
                label = self._detail_text(group.select_one(".ty-control-group__label")).casefold()
                if "кадастров" in label:
                    cadastral_numbers.extend(extract_cadastral_numbers(self._detail_text(group)))
        schema_shape = {
            # The numeric product ID is identity, not schema. Normalize it so
            # equal provider templates produce the same fingerprint across lots.
            "product_form_pattern": re.sub(r"\d+$", "{product_id}", str(soup.get("name") or "")),
            "field_labels": sorted(labelled),
            "selectors_present": [
                selector for selector in (
                    ".ty-control-group", ".row-request-date", ".row-auction-date",
                    ".ty-product__full-description", ".ty-tabs-content",
                )
                if soup.select_one(selector) is not None
            ],
        }
        schema_fingerprint = hashlib.sha256(json.dumps(
            schema_shape, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        auction_type = labelled_value("вид процедуры", "форма проведения торгов", "форма торгов")
        start_price = parse_money(labelled_value("начальная цена", "стартовая цена"))
        if (not deadlines and not application_deadline and not re.search(end_pattern, form_text, re.I)
                and len(soup.select("h1.ty-product-block-title")) == 1):
            fallback = title_deadline(document, title_text, start_price)
            if fallback and (not application_start or application_start < fallback) and (not auction_at or fallback <= auction_at):
                application_deadline = fallback
        return {
            "address": address,
            "cadastral_numbers": list(dict.fromkeys(cadastral_numbers)),
            "description": description or None,
            "application_start_at": application_start,
            "application_deadline": application_deadline,
            "auction_at": None if rad_no_separate_auction(auction_type) else auction_at,
            "primary_auction_url": primary_url,
            "sales_reference": sales_reference(soup),
            "auction_type": auction_type,
            "start_price": start_price,
            "current_price": parse_money(labelled_value("текущая цена")),
            "url": page_url,
            "requested_url": requested_url or page_url,
            "detail_identity_verified": True,
            "detail_external_id": f"lot-online:{expected}",
            "detail_schema_fingerprint": schema_fingerprint,
        }

    def search_lots(self, filters: LotOnlineSearchFilters) -> tuple[list[NormalizedLot], dict[str, Any]]:
        params = self._build_query_params(filters)
        try:
            response = self._get_with_retry(self.SEARCH_ENDPOINT, params=params)
        except requests.RequestException as exc:
            raise LotOnlineClientError(
                "Не удалось подключиться к catalog.lot-online.ru. "
                f"Проверьте сеть или попробуйте позже. Детали: {exc}"
            ) from exc

        lots, page_meta = self._parse_listing_html(response.content, filters=filters)
        page = max(1, int(filters.page or 1))
        scope = tuple(sorted((key, value) for key, value in params.items() if key != "page"))
        catalogue_ids = frozenset(lot.external_id for lot in lots)
        overlap = self._catalogue_signatures.observe(scope, page, catalogue_ids, catalogue_ids)
        lots = [lot for lot in lots if is_sale_real_estate_lot(lot)]
        page_size = max(12, min(int(filters.page_size or 96), 96))
        meta = {
            "source": "lot-online.ru",
            "mode": "page",
            "page": page,
            "page_size": page_size,
            "items_on_page": len(lots),
            "loaded": len(lots),
            "raw_ids": sorted(catalogue_ids),
            "has_more": page_meta["has_more"],
            "total_pages": page_meta["total_pages"],
            "catalogue_pagination": "unknown" if overlap else page_meta["catalogue_pagination"],
            "raw_endpoint": response.url or self._prepare_url(params),
            "raw_params": params,
            "warnings": [],
        }
        return lots, meta

    def _parse_listing_html(
        self,
        html: str | bytes,
        *,
        filters: LotOnlineSearchFilters,
    ) -> tuple[list[NormalizedLot], dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")
        lots: list[NormalizedLot] = []
        seen: set[str] = set()
        region_feature = str(filters.region_feature or "").removeprefix("171-")
        region_name = self.REGION_FEATURES.get(region_feature)
        status = "closed" if filters.archive_mode == "true" else ("active" if filters.archive_mode == "false" else "unknown")

        for card in soup.select(".ty-grid-list__item"):
            title_link = card.select_one("a.product-title[href*='products.view']")
            if title_link is None:
                continue
            href = urljoin(self.BASE_URL, str(title_link.get("href") or ""))
            product_id_match = re.search(r"(?:[?&]product_id=)(\d+)", href)
            if not product_id_match:
                product_input = card.select_one("input[name*='[product_id]']")
                product_id = str(product_input.get("value") or "") if product_input else ""
            else:
                product_id = product_id_match.group(1)
            if not product_id or product_id in seen:
                continue
            seen.add(product_id)

            title = title_link.get("title") or title_link.get_text(" ", strip=True)
            title = re.sub(r"\s+", " ", str(title)).strip()
            price_node = card.select_one(".ty-price-num")
            price_text = price_node.get_text(" ", strip=True) if price_node else ""
            price = parse_money(price_text)
            code_node = card.select_one(".ty-grid-list__product-code")
            procedure_number = code_node.get_text(" ", strip=True) if code_node else None
            cadastral_numbers = extract_cadastral_numbers(title)
            image_urls: list[str] = []
            for image_node in card.select("img.ty-pict, img.cm-image"):
                image_ref = str(image_node.get("src") or image_node.get("data-src") or "").strip()
                if not image_ref or image_ref.startswith("data:"):
                    continue
                image_url = urljoin(self.BASE_URL, image_ref)
                if image_url not in image_urls:
                    image_urls.append(image_url)

            raw_data = {
                "source": "lot_online_search",
                "product_id": product_id,
                "procedure_number": procedure_number,
                "price_text": price_text,
                "listing_display_price": price,
                "category_id": str(filters.category_id),
                "category_name": self.CATEGORY_LABELS.get(str(filters.category_id)),
                "region_feature": region_feature or None,
                "region_name": region_name,
                "archive_mode": filters.archive_mode,
                "cadastral_numbers": cadastral_numbers,
                "image_url": image_urls[0] if image_urls else None,
                "image_urls": image_urls,
            }
            raw_data["listing_fingerprint"] = hashlib.sha256(json.dumps(
                {
                    "title": title,
                    "price": price,
                    "procedure_number": procedure_number,
                    "image_urls": image_urls,
                    "archive_mode": filters.archive_mode,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")).hexdigest()
            lots.append(NormalizedLot(
                external_id=f"lot-online:{product_id}",
                source="lot-online",
                source_system="lot-online.ru",
                title=title[:500],
                description=title[:5000],
                category=classify_category(title, title),
                region_slug="76" if region_feature == "24392" else region_feature or None,
                region_name=region_name,
                address=extract_address(title),
                cadastral_number=cadastral_numbers[0] if len(cadastral_numbers) == 1 else None,
                vin=None,
                area=extract_area(title),
                start_price=None,
                current_price=None,
                auction_status=status,
                lot_url=href,
                source_url=href,
                detail_level="search",
                raw_data=raw_data,
                platform_name="РАД / ЛОТ-ОНЛАЙН",
                platform_code="rad",
                procedure_number=procedure_number,
            ))

        page = max(1, int(filters.page or 1))
        selected = soup.select_one(".ty-pagination__selected")
        marker = selected.get_text(" ", strip=True) if selected is not None else ""
        observed = int(marker) if re.fullmatch(r"[0-9]+", marker) else None
        if observed is not None and observed != page:
            raise LotOnlineClientError("Lot Online returned the wrong catalogue page")
        page_numbers = {
            int(match[1]) for link in soup.select(".ty-pagination a[href]")
            if (match := re.search(r"(?:[?&]page=)([0-9]+)(?:&|$)", str(link.get("href") or "")))
        }
        disabled_next = soup.select_one(
            ".ty-pagination [rel~=next][aria-disabled=true], "
            ".ty-pagination .ty-pagination__next[aria-disabled=true], "
            ".ty-pagination [rel~=next][disabled], .ty-pagination .ty-pagination__next[disabled]"
        )
        pager = soup.select_one(".ty-pagination[data-total-pages]")
        pager_total = str(pager.get("data-total-pages", "")) if pager is not None else ""
        explicit_last = re.fullmatch(r"[1-9][0-9]{0,8}", pager_total) and int(pager_total) == page
        has_next = any(number > page for number in page_numbers)
        explicit_empty = page == 1 and not soup.select_one(".ty-grid-list__item") and any(
            re.fullmatch(r"(?:Нет товаров|Нет лотов|Лоты не найдены|Товары не найдены|В этой категории нет товаров)[.!]?",
                         node.get_text(" ", strip=True), re.I)
            for node in soup.select(".ty-no-items")
        )
        if not lots and (not explicit_empty or has_next):
            raise LotOnlineClientError("Lot Online catalogue schema/empty result is unverified")
        terminal = explicit_empty or (
            observed == page and not has_next
            and (disabled_next is not None or explicit_last)
        )
        return lots, {
            "has_more": has_next, "total_pages": max({page, *page_numbers}),
            "catalogue_pagination": "more" if has_next else "terminal" if terminal else "unknown",
        }

    def search_all_lots(
        self,
        filters: LotOnlineSearchFilters,
        *,
        max_items: int | None = 5000,
        max_pages: int = 500,
        progress_cb: Callable[[int, int | None, int], None] | None = None,
        page_cb: Callable[[list[NormalizedLot], dict[str, Any]], None] | None = None,
        stop_cb: Callable[[], bool] | None = None,
    ) -> tuple[list[NormalizedLot], dict[str, Any]]:
        all_lots: list[NormalizedLot] = []
        seen: set[str] = set()
        page_diagnostics: list[dict[str, Any]] = []
        last_meta: dict[str, Any] = {}
        stop_reason = "last_page"

        for page in range(max(1, filters.page), max_pages + 1):
            if stop_cb and stop_cb():
                stop_reason = "user_stopped"
                break
            page_filters = replace(filters, page=page)
            lots_on_page, page_meta = self.search_lots(page_filters)
            new_lots = [lot for lot in lots_on_page if lot.external_id not in seen]
            accepted_lots: list[NormalizedLot] = []
            for lot in new_lots:
                seen.add(lot.external_id)
                all_lots.append(lot)
                accepted_lots.append(lot)
                if max_items and len(all_lots) >= max_items:
                    stop_reason = "max_items"
                    break
            last_meta = dict(page_meta)
            last_meta.update({"mode": "all_pages", "pages_loaded": len(page_diagnostics) + 1, "loaded": len(all_lots)})
            page_diagnostics.append({
                "page": page,
                "items_on_page": len(lots_on_page),
                "new_unique": len(accepted_lots),
            })
            if page_cb and accepted_lots:
                page_cb(accepted_lots, last_meta)
            if progress_cb:
                progress_cb(page, page_meta.get("total_pages"), len(all_lots))
            if stop_reason == "max_items":
                break
            if not page_meta.get("has_more"):
                stop_reason = "last_page"
                break
            if lots_on_page and not new_lots:
                stop_reason = "duplicates_only"
                break
            time.sleep(0.2)
        else:
            stop_reason = "max_pages"

        meta = dict(last_meta)
        meta.update({
            "source": "lot-online.ru",
            "mode": "all_pages",
            "loaded": len(all_lots),
            "pages_loaded": len(page_diagnostics),
            "stop_reason": stop_reason,
            "page_diagnostics": page_diagnostics,
        })
        return all_lots, meta
