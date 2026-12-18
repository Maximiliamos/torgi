from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_address, extract_cadastral_numbers
from bankrotai.logic import classify_category
from bankrotai.regions import REGIONS_BY_CODE, region_code_from_text
from bankrotai.scraper_contracts import BidExpertSearchFilters, parse_money
from bankrotai.services.catalogue_pagination import CataloguePageSignatures
from bankrotai.services.bidexpert_gis_evidence import KEY as GIS_PUBLICATION_RECEIPT, make_bidexpert_gis_receipt
from bankrotai.services.property_address_evidence import extract_asset_property_address


class BidExpertClient:
    BASE_URL = "https://bidexpert.ru"
    SEARCH_ENDPOINT = f"{BASE_URL}/bids/"
    RETRY_DELAYS_SECONDS = (1.0, 2.0, 4.0, 8.0)
    RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
    LEASE_LISTING_PATTERNS = (
        re.compile(r"\bобъект\s+аренды\b", re.I),
        re.compile(r"\bк\s+аренде\s+предлага", re.I),
        re.compile(r"\bправо\s+заключения\s+договора\s+аренды\b", re.I),
        re.compile(r"\b(?:размер|предмет\s+аукциона)[^.]{0,160}\bарендн\w*\s+плат", re.I),
        re.compile(r"\bаукцион\w*[^.]{0,160}\bпо\s+(?:продаже\s+)?\(аренде\)", re.I),
    )

    def __init__(self, *, timeout: tuple[float, float] | float = (10, 45), session: requests.Session | None = None) -> None:
        self.timeout = timeout
        self._catalogue_signatures = CataloguePageSignatures("BidExpert")
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": "BankrotAI/1.0 (+https://sterdez.online)", "Accept-Language": "ru-RU,ru;q=0.9"})

    def _params(self, filters: BidExpertSearchFilters) -> dict[str, str]:
        category = filters.category.strip().lower()
        if category not in {"realty", "land"}:
            raise ValueError("BidExpert category must be realty or land")
        params = {f"category-{category}": "1", "p": str(max(1, filters.page))}
        if filters.region:
            params["geo[0]"] = filters.region
        if filters.price_min is not None:
            params["minprice"] = str(int(filters.price_min))
        if filters.price_max is not None:
            params["maxprice"] = str(int(filters.price_max))
        return params

    def _get_with_retry(self, *, params: dict[str, str]):
        attempts = len(self.RETRY_DELAYS_SECONDS) + 1
        for attempt in range(attempts):
            try:
                response = self.session.get(
                    self.SEARCH_ENDPOINT, params=params, timeout=self.timeout
                )
            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ):
                if attempt == attempts - 1:
                    raise
                time.sleep(self.RETRY_DELAYS_SECONDS[attempt])
                continue
            if response.status_code in self.RETRY_STATUS_CODES:
                if attempt == attempts - 1:
                    response.raise_for_status()
                    return response
                time.sleep(self.RETRY_DELAYS_SECONDS[attempt])
                continue
            response.raise_for_status()
            return response
        raise RuntimeError("BidExpert request retry loop exhausted")

    def _get_detail_with_retry(self, url: str):
        attempts = len(self.RETRY_DELAYS_SECONDS) + 1
        for attempt in range(attempts):
            try:
                response = self.session.get(
                    url,
                    timeout=self.timeout,
                    allow_redirects=False,
                )
            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ):
                if attempt == attempts - 1:
                    raise
                time.sleep(self.RETRY_DELAYS_SECONDS[attempt])
                continue
            if response.status_code in self.RETRY_STATUS_CODES:
                if attempt == attempts - 1:
                    response.raise_for_status()
                    return response
                time.sleep(self.RETRY_DELAYS_SECONDS[attempt])
                continue
            response.raise_for_status()
            if 300 <= response.status_code < 400:
                raise RuntimeError("BidExpert detail redirected; exact lot identity is unverified")
            return response
        raise RuntimeError("BidExpert detail request retry loop exhausted")

    @staticmethod
    def _detail_field(card, label: str) -> str | None:
        expected = label.casefold().rstrip(":")
        for item in card.select(".bid-card-content-item"):
            title_node = item.select_one(".title")
            title = (
                " ".join(title_node.get_text(" ", strip=True).split())
                if title_node is not None
                else ""
            )
            if title.casefold().rstrip(":") != expected:
                continue
            value_node = item.select_one(".content")
            if value_node is not None:
                value = " ".join(value_node.get_text(" ", strip=True).split())
            else:
                full = " ".join(item.get_text(" ", strip=True).split())
                value = full[len(title):].strip(" :") if full.startswith(title) else full
            return value or None
        return None

    @classmethod
    def _detail_gallery_images(cls, card) -> list[str]:
        # The verified detail card and its gallery are direct siblings inside
        # .bid-info. Never scan other cards, docs, page chrome or CSS URLs.
        scope = card.parent
        if scope is None or "bid-info" not in scope.get("class", []):
            return []
        if scope.select(":scope > .bid-card") != [card]:
            return []
        galleries = scope.select(":scope > .bid-gallery")
        if len(galleries) != 1:
            return []
        images: list[str] = []
        for anchor in galleries[0].select('a[data-fancybox="gallery"][href]', limit=100):
            raw = str(anchor.get("href") or "").strip()
            if not raw or re.search(r"[\\\x00-\x20\x7f]", raw):
                continue
            try:
                url = urlsplit(urljoin(cls.BASE_URL, raw))
                if (
                    url.scheme != "https" or url.username is not None
                    or url.password is not None or url.port not in (None, 443)
                ):
                    continue
                if url.hostname in {"bidexpert.ru", "www.bidexpert.ru"}:
                    if not re.search(r"\.(?:jpe?g|png|webp|gif|avif)$", url.path, re.I):
                        continue
                elif url.hostname in {"torgi.gov.ru", "www.torgi.gov.ru"}:
                    if not re.fullmatch(r"/new/file-store/v1/[0-9a-fA-F]{24}", url.path):
                        continue
                    if parse_qsl(url.query, keep_blank_values=True) != [("disposition", "inline")]:
                        continue
                else:
                    continue
            except ValueError:
                continue
            src = url._replace(fragment="").geturl()
            if src not in images:
                images.append(src)
            if len(images) == 30:
                break
        return images

    def parse_detail_html(
        self,
        html: str,
        *,
        lot_id: str,
        endpoint: str,
    ) -> NormalizedLot:
        if not re.fullmatch(r"\d{1,20}", str(lot_id or "")):
            raise ValueError("Invalid BidExpert lot identity")
        soup = BeautifulSoup(html, "lxml")
        page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if not re.search(rf"\bлот\s*№\s*{re.escape(lot_id)}\b", page_title, re.I):
            raise ValueError("BidExpert detail identity mismatch")

        cards = soup.select(".bid-card")
        if not cards:
            raise ValueError("BidExpert detail lot card is missing")
        card = cards[0]

        section = card.find_previous(class_="section-title")
        if section is not None and section.get_text(" ", strip=True).casefold() == "этапы процедуры":
            section = None
        title = (
            " ".join(section.get_text(" ", strip=True).split())
            if section is not None
            else ""
        )
        description = self._detail_field(card, "Описание лота") or title
        location = self._detail_field(card, "Месторасположение")
        def scoped_gis_anchor(anchor) -> bool:
            for parent in anchor.parents:
                if parent is card:
                    return True
                if {"bid-card", "recommendations", "related-lots", "bid-item"} & set(parent.get("class", [])):
                    return False
            return False

        gis_ids = {str(a.get("gotoid")) for a in card.select('[gotoclicksource="torgigovrulot"][gotoid]')
                   if scoped_gis_anchor(a)
                   and re.fullmatch(r"[0-9]{10,25}_[0-9]{1,6}", str(a.get("gotoid")))}
        gis_id = next(iter(gis_ids)) if len(gis_ids) == 1 else None
        scoped_text = " ".join(
            part for part in (title, description, location or "") if part
        )
        numbers = extract_cadastral_numbers(scoped_text)
        # Never scan the whole page: footer/recommendation cards can contain
        # unrelated addresses and cadastral numbers.
        address = extract_asset_property_address(
            title=title, description=description,
            cadastral_number=numbers[0] if len(numbers) == 1 else None,
        ) or (
            " ".join(location.split()).strip(" ,.;:-") if location else None
        )
        region_code = (
            numbers[0].split(":", 1)[0].zfill(2)
            if numbers
            else region_code_from_text(" ".join(part for part in (address, title) if part))
        )
        region_name = (
            REGIONS_BY_CODE[region_code].name
            if region_code in REGIONS_BY_CODE
            else None
        )
        price = parse_money(self._detail_field(card, "Начальная цена"))
        # Public notices can show a zero placeholder without offering a price.
        price = price if price is not None and price > 0 else None
        source_status = self._detail_field(card, "Статус") or ""
        schedules = soup.select(".bid-info > .bids-stages > .stages-list")
        if not schedules:
            schedules = soup.select("body > .stages-list")
        # The primary timeline is source-scoped; do not borrow a clock or a
        # status from a second embedded schedule.
        stages = schedules[0].find_all("div", class_="stage-item", recursive=False) if len(schedules) == 1 else []
        current_stages = [stage.get_text(" ", strip=True) for stage in stages if "current" in stage.get("class", [])]
        status_evidence = " ".join(current_stages) or source_status
        from bankrotai.connectors.etp_sources.status_normalization import _status
        status = "closed" if "процедура завершена" in status_evidence.casefold() else _status(status_evidence)
        current_nodes = [stage for stage in stages if "current" in stage.get("class", [])]
        date_only_stage = bool(current_nodes) and all(
            (label := stage.select_one(".title")) is not None
            and re.fullmatch(r"дата\s+проведения\s+торгов\s*:?", label.get_text(" ", strip=True), re.I)
            for stage in current_nodes
        )
        # A highlighted date is context, not a status. Prefer the card's
        # explicit state here; never infer closure from a past auction date or
        # override an unsupported/intermediate current stage.
        if status == "unknown" and date_only_stage:
            card_status = _status(source_status)
            if card_status != "unknown":
                status, status_evidence = card_status, source_status
        if status == "unknown" and source_status.casefold() in {"опубликован", "опубликована"} and not current_stages:
            status = "scheduled"
        timeline: dict[str, set[datetime]] = {
            "application_start_at": set(), "application_deadline": set(), "auction_at": set(),
        }
        for stage in stages:
            label = stage.select_one(".title")
            if label is None:
                continue
            name = label.get_text(" ", strip=True).casefold().replace("ё", "е").rstrip(":")
            nodes = stage.select(".date")
            # Keep slots even when an individual value is missing. Filtering
            # them out first makes a one-sided application interval ambiguous.
            dates = [self._parse_moscow_datetime(node.get_text(" ", strip=True)) for node in nodes]
            dates_by_field: list[tuple[str, datetime | None]] = []
            if name in {"дата проведения торгов", "дата проведения аукциона"}:
                if len(set(dates)) == 1:
                    dates_by_field.append(("auction_at", dates[0]))
            elif re.search(r"\b(?:прием\w*|подач\w*)\s+заявок\b", name):
                if any(node.find_parent("div", class_="date-item") for node in nodes):
                    for node, value in zip(nodes, dates, strict=True):
                        slot = node.find_parent("div", class_="date-item")
                        prefix = slot.select_one(".prefix") if slot else None
                        direction = prefix.get_text(" ", strip=True).casefold() if prefix else ""
                        if direction in {"с", "от"}:
                            dates_by_field.append(("application_start_at", value))
                        elif direction in {"до", "по"}:
                            dates_by_field.append(("application_deadline", value))
                        elif len(dates) == 1 and "начал" in name:
                            dates_by_field.append(("application_start_at", value))
                        elif len(dates) == 1 and ("оконча" in name or "конец" in name):
                            dates_by_field.append(("application_deadline", value))
                elif len(dates) == 2:
                    dates_by_field.extend(zip(("application_start_at", "application_deadline"), dates, strict=True))
                elif len(dates) == 1:
                    if "начал" in name:
                        dates_by_field.append(("application_start_at", dates[0]))
                    elif "оконча" in name or "конец" in name:
                        dates_by_field.append(("application_deadline", dates[0]))
            for field, value in dates_by_field:
                if value is not None:
                    timeline[field].add(value)
        schedule = {field: next(iter(values)) if len(values) == 1 else None for field, values in timeline.items()}
        conflicts = {field for field, values in timeline.items() if len(values) > 1}
        application_start = schedule["application_start_at"]
        deadline, auction_at = schedule["application_deadline"], schedule["auction_at"]
        if application_start and deadline and application_start > deadline:
            application_start = deadline = None
            conflicts.update(("application_start_at", "application_deadline"))
        lot_url = f"{self.BASE_URL}/bids/lot/?n={lot_id}"
        image_urls = self._detail_gallery_images(card)
        media = {
            "image_urls": image_urls,
            "bidexpert_gallery_v1": {
                "source_system": "bidexpert.ru",
                "external_id": f"bidexpert:{lot_id}",
                "image_urls": image_urls,
            },
        } if image_urls else {}
        kind = self._detail_field(card, "Форма проведения торгов") or self._detail_field(card, "Форма торгов")
        zone_tokens = {
            token.upper() for stage in stages for node in stage.select(".date")
            for token in re.findall(r"\b(?:МСК|UTC|GMT)(?:\s*[+-]\s*\d{1,2})?|"
                                    r"(?<=\d:\d\d)[+-]\d{2}:?\d{2}", node.get_text(" ", strip=True), re.I)
        }
        declared_zone = ("moscow" if zone_tokens == {"МСК"} else "utc" if zone_tokens == {"UTC"}
                         else "unknown" if zone_tokens else None)
        gis_publication = make_bidexpert_gis_receipt(
            f"bidexpert:{lot_id}", gis_id, numbers,
            {"application_start_at": application_start, "application_deadline": deadline, "auction_at": auction_at},
            conflicts=conflicts, auction_type=kind, declared_zone=declared_zone,
        ) if len(cards) == 1 and len(soup.select(".stages-list")) == 1 else None
        return NormalizedLot(
            external_id=f"bidexpert:{lot_id}",
            source="bidexpert",
            source_system="bidexpert.ru",
            title=(title or description or f"Лот №{lot_id}")[:500],
            description=(description or title)[:5000],
            category=classify_category(title, description or ""),
            region_slug=region_code,
            region_name=region_name,
            address=address,
            cadastral_number=numbers[0] if len(numbers) == 1 else None,
            vin=None,
            area=None,
            start_price=price,
            current_price=None,
            auction_status=status,
            lot_url=lot_url,
            source_url=lot_url,
            detail_level="detail",
            raw_data={
                "source": "bidexpert_detail_html",
                "geo_gis_lot_id": gis_id,
                # An exact detail with no reliable link explicitly revokes an
                # old observation. Catalogue-only refetches do not.
                GIS_PUBLICATION_RECEIPT: gis_publication,
                "detail_enrichment_status": "success",
                "cadastral_numbers": numbers,
                "region_code": region_code,
                "source_status": source_status,
                "provider_trade_category": self._detail_field(card, "Вид торгов"),
                "date_conflicts": sorted(conflicts),
                "detail_status_evidence": status_evidence,
                "current_stage_evidence": current_stages,
                "raw_endpoint": endpoint,
                **media,
            },
            auction_type=kind,
            application_start_at=application_start,
            application_deadline=deadline,
            auction_at=auction_at,
            auction_timezone="Europe/Moscow",
        )

    def fetch_lot_detail(self, external_id: str) -> NormalizedLot:
        raw_id = str(external_id or "").strip()
        if raw_id.startswith("bidexpert:"):
            raw_id = raw_id.split(":", 1)[1]
        if not re.fullmatch(r"\d{1,20}", raw_id):
            raise ValueError("Invalid BidExpert lot identity")
        url = f"{self.BASE_URL}/bids/lot/?n={raw_id}"
        response = self._get_detail_with_retry(url)
        return self.parse_detail_html(
            response.text,
            lot_id=raw_id,
            endpoint=response.url or url,
        )

    @classmethod
    def _listing_lot_id(cls, href: object) -> str | None:
        """Accept only exact native lot links on the provider's own HTTPS hosts."""
        if not isinstance(href, str) or not href or re.search(r"\s", href):
            return None
        try:
            url = urlsplit(urljoin(cls.BASE_URL, href))
            if (url.scheme != "https" or url.hostname not in {"bidexpert.ru", "www.bidexpert.ru"}
                    or url.username is not None or url.password is not None or url.port not in (None, 443)
                    or url.path.rstrip("/") != "/bids/lot"):
                return None
            identifiers = [value for key, value in parse_qsl(url.query, keep_blank_values=True) if key == "n"]
        except ValueError:
            return None
        return identifiers[0] if len(identifiers) == 1 and re.fullmatch(r"[0-9]{1,20}", identifiers[0]) else None

    def search_lots(self, filters: BidExpertSearchFilters) -> tuple[list[NormalizedLot], dict[str, Any]]:
        params = self._params(filters)
        response = self._get_with_retry(params=params)
        page = int(params["p"])
        soup = BeautifulSoup(response.text, "lxml")
        page_pairs = {
            tuple(map(int, matched.groups())) for node in soup.select(".pages")
            if (matched := re.fullmatch(r"Страница\s+([0-9]+)\s+из\s+([0-9]+)",
                                        node.get_text(" ", strip=True), re.I))
        }
        if len(page_pairs) > 1:
            raise RuntimeError("BidExpert contradictory catalogue pagination")
        observed, total = next(iter(page_pairs), (None, None))
        if observed is not None and (observed != page or total is None or (total < observed and (observed, total) != (1, 0))):
            raise RuntimeError("BidExpert returned the wrong catalogue page")
        card_id_sets = [
            {ident for anchor in card.select("a[href]") if (ident := self._listing_lot_id(anchor.get("href")))}
            for card in soup.select(".bid-item")
        ]
        if any(len(identifiers) > 1 for identifiers in card_id_sets):
            raise RuntimeError("BidExpert catalogue card identity is contradictory")
        ids = frozenset().union(*card_id_sets)
        explicit_empty = page == 1 and (
            (observed, total) == (1, 0) or any(
                re.fullmatch(r"(?:Лотов не найдено|По вашему запросу ничего не найдено)[.!]?",
                             node.get_text(" ", strip=True), re.I)
                for node in soup.select(".no-results, .no-items, .lots-empty")
            )
        )
        if (not ids and not explicit_empty) or (ids and explicit_empty):
            raise RuntimeError("BidExpert catalogue schema/empty result is unverified")
        scope = tuple(sorted((key, value) for key, value in params.items() if key != "p"))
        overlap = self._catalogue_signatures.observe(scope, page, ids, ids)
        more = total is not None and page < total
        lots = self.parse_listing_html(response.text, filters=filters, endpoint=response.url)
        return lots, {
            "raw_ids": sorted("bidexpert:" + key for key in ids),
            "source": "bidexpert.ru", "page": page, "total_pages": total, "has_more": more,
            "raw_endpoint": response.url,
            "catalogue_pagination": "unknown" if overlap else (
                "more" if more else "terminal" if explicit_empty or total is not None else "unknown"
            ),
        }

    def parse_listing_html(self, html: str, *, filters: BidExpertSearchFilters, endpoint: str = "fixture") -> list[NormalizedLot]:
        soup = BeautifulSoup(html, "lxml")
        result: list[NormalizedLot] = []
        seen_cards = set()
        for link in soup.select("a[href*='/bids/lot']"):
            external = self._listing_lot_id(link.get("href"))
            if external is None:
                continue
            href = f"{self.BASE_URL}/bids/lot/?n={external}"
            # A broad class regex used to climb into a wrapper containing many
            # adjacent lots. That mixed title/price fields between identities.
            card = link.find_parent("div", class_="bid-item") or link.parent
            if card is None:
                continue
            linked_ids = {
                found for anchor in card.select("a[href]")
                if (found := self._listing_lot_id(anchor.get("href")))
            }
            if linked_ids and linked_ids != {external}:
                continue
            card_key = (id(card), external)
            if card_key in seen_cards:
                continue
            seen_cards.add(card_key)
            text = card.get_text(" ", strip=True)
            title_node = card.select_one(".title")
            title = title_node.get_text(" ", strip=True) if title_node else text
            # Exclude the transaction itself being a lease, while retaining a
            # sale whose description merely says the underlying land is leased.
            if any(pattern.search(title) for pattern in self.LEASE_LISTING_PATTERNS):
                continue
            numbers = extract_cadastral_numbers(title)
            price_node = card.select_one(".start-price")
            price = parse_money(price_node.get_text(" ", strip=True) if price_node else None)
            price = price if price is not None and price > 0 else None
            # Read the official catalogue field even when its value no
            # longer uses an inner span. A title-only fallback must explicitly
            # name the deadline and its time zone before publishing a clock.
            deadline_nodes = card.select(".application-submit-end")
            deadline_values = {
                value for node in deadline_nodes
                if (value := self._parse_moscow_datetime(node.get_text(" ", strip=True))) is not None
            }
            title_clocks = set()
            for match in re.finditer(
                r"\b(?:подача|при[её]м)\s+заявок\s+до\s*:?\s*"
                r"(\d{1,2}[-.]\d{1,2}[-.]\d{4}\s*,?\s*\d{1,2}:\d{2})"
                r"\s*(?:\(\s*МСК\s*\)|МСК\b)(?!\s*[+-]\s*\d)",
                title, re.I,
            ):
                if (value := self._parse_moscow_datetime(match[1])) is not None:
                    title_clocks.add(value)
            deadline_values.update(title_clocks)
            deadline = next(iter(deadline_values)) if len(deadline_values) == 1 else None
            address = extract_address(title)
            region_code = (
                numbers[0].split(":", 1)[0].zfill(2)
                if numbers
                else region_code_from_text(title)
            )
            region_name = (
                REGIONS_BY_CODE[region_code].name
                if region_code in REGIONS_BY_CODE
                else None
            )
            result.append(NormalizedLot(
                external_id=f"bidexpert:{external}", source="bidexpert", source_system="bidexpert.ru",
                title=title[:500], description=title[:5000], category=classify_category(title, title),
                region_slug=region_code, region_name=region_name,
                address=address,
                cadastral_number=numbers[0] if len(numbers) == 1 else None, vin=None, area=None,
                start_price=price, current_price=None,
                auction_status="active", lot_url=href, source_url=href, detail_level="search",
                raw_data={"cadastral_numbers": numbers, "region_code": region_code, "application_deadline": deadline.isoformat() if deadline else None, "raw_endpoint": endpoint, "source_category": filters.category},
                application_deadline=deadline,
                auction_timezone="Europe/Moscow" if deadline is not None else None,
            ))
        return result

    @staticmethod
    def _total_pages(html: str) -> int:
        match = re.search(r"Страница\s+\d+\s+из\s+(\d+)", BeautifulSoup(html, "lxml").get_text(" ", strip=True), re.I)
        return int(match.group(1)) if match else 1

    @staticmethod
    def _parse_moscow_datetime(value: str) -> datetime | None:
        match = re.search(r"\b(\d{1,2})([-.])(\d{1,2})\2(\d{4})\s*,?\s*(\d{1,2}):(\d{2})\b", value)
        if not match:
            return None
        day, _, month, year, hour, minute = match.groups()
        try:
            return datetime(int(year), int(month), int(day), int(hour), int(minute))
        except ValueError:
            return None
