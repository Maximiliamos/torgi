from __future__ import annotations

from hashlib import sha256
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from bankrotai.bidexpert_dates import AUCTION_LABEL, detail_clock
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_address, extract_cadastral_numbers
from bankrotai.logic import classify_category
from bankrotai.regions import REGIONS_BY_CODE, region_code_from_text
from bankrotai.scraper_contracts import BidExpertSearchFilters, parse_money
from bankrotai.services.catalogue_pagination import CataloguePageSignatures
from bankrotai.services.bidexpert_gis_evidence import KEY as GIS_PUBLICATION_RECEIPT, make_bidexpert_gis_receipt
from bankrotai.services.property_address_evidence import extract_asset_property_address, property_address_precision
from bankrotai.services.linked_timing import form_kind


def _positive_amount(text: str | None) -> float | None:
    normalized = " ".join((text or "").split())
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:[,.][0-9]{1,2})?(?: *(?:₽|руб[.]?))?", normalized, re.I):
        return None
    price = parse_money(normalized)
    return price if price is not None and 0 < price < 10_000_000_000_000 else None


def _catalogue_prices(nodes):
    # The same card can show two roles in one block or separate blocks.
    # An unlabelled amount remains display-only, even for an auction.
    amounts: dict[str, set[float | None]] = {"начальная": set(), "текущая": set(), "display": set()}
    for node in nodes:
        text = " ".join(node.get_text(" ", strip=True).casefold().split())
        parts = re.split(r"(?<!\S)(начальная|текущая) цена *: *", text)
        if parts[0].strip():
            amounts["display"].add(_positive_amount(parts[0]))
        for role, value in zip(parts[1::2], parts[2::2]):
            amount = _positive_amount(value)
            amounts[role].add(amount)
            amounts["display"].add(amount)
    def unique(role: str) -> float | None:
        values = amounts[role]
        return next(iter(values)) if len(values) == 1 else None

    return unique("начальная"), unique("текущая"), unique("display")


class BidExpertClient:
    BASE_URL = "https://bidexpert.ru"
    SEARCH_ENDPOINT = f"{BASE_URL}/bids/"
    RETRY_DELAYS_SECONDS = (1.0, 2.0, 4.0, 8.0)
    RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
    @staticmethod
    def _lease_subject(text: str) -> bool:
        """Only the offered right, never the provider's mixed trade category."""
        text = " ".join(text.split()).casefold()
        if re.search(
            r"^(?:лот\s*№?\s*\d+\s*[-.:–]?\s*)?(?:аренда|субаренда|право аренды|"
            r"(?:продажа|выкуп|предоставление) права аренды|заключение договора аренды|объект аренды|в аренду|к аренде предлага\w*)\b"
            r"|\bправо (?:на )?заключения договора (?:суб)?аренды\b"
            r"|\bвыставля\w* на право аренды\b", text,
        ):
            return True
        if re.search(r"\b(?:продаж[аиу]|прода[её]тся|в собственность|передан\w* в аренду|сдан\w* в аренду)\b", text):
            return False
        return bool(re.search(
            r"\b(?:предоставить|предоставляется|предлагается) в аренду\b"
            r"|\bпредоставлени\w*[^;]{0,120}\bв аренду\b"
            r"|(?:^|[,;:–—-])\s*в аренду сроком на\b"
            r"|\bобъектом аренды является\b"
            r"|\b(?:ежегодная|годовая|ежемесячная) арендная плата за\b"
            r"|\bначальная (?:цена|сумма) арендной платы\b"
            r"|\bвид права\s*[:–—-]\s*аренда сроком на\b"
            r"|\b(?:размер|предмет аукциона)[^.]{0,160}\bарендн\w* плат"
            r"|\bаукцион\w*[^.]{0,160}\bпо \(аренде\)", text,
        ))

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
        from bankrotai.connectors.exact_publication_unavailable import ExactPublicationUnavailable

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
            if response.status_code in {404, 410}:
                raise ExactPublicationUnavailable("bidexpert.ru", f"http_{response.status_code}")
            if response.status_code == 429:
                # The outer source worker owns cooldown and Retry-After.
                response.raise_for_status()
            if response.status_code in self.RETRY_STATUS_CODES:
                if attempt == attempts - 1:
                    response.raise_for_status()
                    return response
                time.sleep(self.RETRY_DELAYS_SECONDS[attempt])
                continue
            response.raise_for_status()
            if 300 <= response.status_code < 400:
                location = str(getattr(response, "headers", {}).get("Location") or "")
                try:
                    destination = urlsplit(urljoin(url, location))
                    known_catalogue = (destination.scheme, destination.netloc, destination.path) in {
                        ("https", "bidexpert.ru", "/bids/"), ("https", "bidexpert.ru", "/bids"),
                    } and not destination.query and not destination.fragment
                except ValueError:
                    known_catalogue = False
                if response.status_code in {301, 302, 303, 307, 308} and known_catalogue:
                    raise ExactPublicationUnavailable("bidexpert.ru", "exact_card_redirects_to_catalogue")
                raise RuntimeError("BidExpert detail redirected; exact lot identity is unverified")
            return response
        raise RuntimeError("BidExpert detail request retry loop exhausted")

    @staticmethod
    def _detail_field(card, label: str) -> str | None:
        expected = label.casefold().rstrip(":")
        values = set()
        for item in card.select(".bid-card-content-item"):
            if item.find_parent(class_="bid-card") is not card or any(
                {"recommendations", "related-lots", "bid-item"} & set(parent.get("class", []))
                for parent in item.parents if parent is not card
            ):
                continue
            title_node = item.select_one(":scope > .title")
            title = " ".join(title_node.get_text(" ", strip=True).split()) if title_node else ""
            if title.casefold().rstrip(":") != expected:
                continue
            value_node = item.select_one(":scope > .content")
            if value_node is not None:
                value = " ".join(value_node.get_text(" ", strip=True).split())
            else:
                full = " ".join(item.get_text(" ", strip=True).split())
                value = full[len(title):].strip(" :") if full.startswith(title) else ""
            if value:
                values.add(value)
        return next(iter(values)) if len(values) == 1 else None

    @staticmethod
    def _property_text(value: str | None) -> str:
        # Exact source prose sometimes runs the external links and the
        # cadastre label directly into the house number. Neither is address.
        return re.split(
            r"[\s,;.]*(?=(?:ссылка\s+на\s+объект\s+торгов\b|"
            r"с\s+кадастровым\s+номером\b|https?://))",
            value or "", maxsplit=1, flags=re.I,
        )[0].rstrip(" ,.;:-")

    @staticmethod
    def _qualified_address(address: str | None) -> str | None:
        if not address or property_address_precision(address) > 1:
            return address or None
        def region_component(part: str) -> str | None:
            value = re.sub(r"^обл(?:асть)?[.]?\s+(.+)$", r"\1 область", part.strip(), flags=re.I)
            return region_code_from_text(value)
        # Repeated region labels are catalogue context, not a postal address.
        if all(region_component(part) for part in address.split(",")
               if part.strip().casefold() not in {"россия", "российская федерация"}):
            return None
        return address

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
        numbers = re.findall(r"\bлот\s*№\s*(\d{1,20})\b", page_title, re.I)
        if set(numbers) != {lot_id}:
            # A local lot number in the subject can precede the site's card ID.
            # Require both an independently embedded URL and the fetched URL.
            pages = soup.select('input[name="page"]')
            if (len(numbers) != 2 or not re.fullmatch(r"[1-9]\d{0,3}", numbers[0])
                    or not re.search(rf",\s*лот\s*№\s*{lot_id}\s*$", page_title, re.I)
                    or len(pages) != 1 or pages[0].get("type") != "hidden"
                    or pages[0].get("value") != endpoint
                    or self._listing_lot_id(endpoint) != lot_id):
                raise ValueError("BidExpert detail identity mismatch")

        cards = soup.select(".bid-info > .bid-card") or soup.select("body > .bid-card")
        if len(cards) != 1:
            raise ValueError("BidExpert detail lot card is missing or ambiguous")
        card = cards[0]

        section = card.find_previous_sibling(class_="section-title")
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
        address: str | None = extract_asset_property_address(
            title=self._property_text(title), description=self._property_text(description),
            cadastral_number=numbers[0] if len(numbers) == 1 else None,
        ) or self._property_text(location)
        address = self._qualified_address(address)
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
        price_text = self._detail_field(card, "Начальная цена")
        price = _positive_amount(price_text)
        source_status = self._detail_field(card, "Статус") or ""
        schedules = (
            card.parent.select(":scope > .bids-stages > .stages-list")
            if card.parent and "bid-info" in card.parent.get("class", []) else []
        )
        if not schedules and card.parent is soup.body:
            # The older exact layout placed the main card next to its
            # one direct timeline block, not inside it.
            schedules = soup.select("body > .stages-list, body > .bid-info > .bids-stages > .stages-list")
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
            and AUCTION_LABEL.fullmatch(label.get_text(" ", strip=True).casefold().rstrip(":").strip())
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
        timing_zones: set[str | None] = set()
        for stage in stages:
            label = stage.select_one(":scope > .title")
            if label is None:
                continue
            name = " ".join(label.get_text(" ", strip=True).casefold().replace("ё", "е").rstrip(":").split())
            nodes = stage.select(".date")
            # Keep slots even when an individual value is missing. Filtering
            # them out first makes a one-sided application interval ambiguous.
            parsed_clocks = [detail_clock(node.get_text(" ", strip=True)) for node in nodes]
            dates = [value for value, _ in parsed_clocks]
            dates_by_field: list[tuple[str, datetime | None]] = []
            if AUCTION_LABEL.fullmatch(name):
                if len(set(dates)) == 1:
                    dates_by_field.append(("auction_at", dates[0]))
            elif re.search(r"\b(?:прием\w*|подач\w*)\s+(?:заявок|заявлений)\b", name):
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
            if dates_by_field:
                timing_zones.update(zone for value, zone in parsed_clocks if value is not None)
            for field, value in dates_by_field:
                if value is not None:
                    timeline[field].add(value)
        # Exact detail cards may repeat or split the timetable in named
        # fields. Bind each field independently; conflicting repeated clocks
        # leave that field unverified rather than choosing an arbitrary one.
        for item in card.select(".bid-card-content-item"):
            if item.find_parent(class_="bid-card") is not card:
                continue
            label = item.select_one(":scope > .title")
            value = item.select_one(":scope > .content")
            if label is None or value is None:
                continue
            name = " ".join(label.get_text(" ", strip=True).casefold().replace("ё", "е").rstrip(":").split())
            if AUCTION_LABEL.fullmatch(name):
                field = "auction_at"
            elif re.fullmatch(r"(?:дата(?: и время)? )?(?:начала|начало) (?:приема|подачи) (?:заявок|заявлений)", name):
                field = "application_start_at"
            elif re.fullmatch(r"(?:дата(?: и время)? )?(?:окончания|окончание|конец) (?:приема|подачи) (?:заявок|заявлений)", name):
                field = "application_deadline"
            else:
                continue
            item_clock, zone = detail_clock(value.get_text(" ", strip=True))
            if item_clock is not None:
                timeline[field].add(item_clock)
                timing_zones.add(zone)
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
        # These exactly identified procedure types have application clocks,
        # not a separate bidding start. The live notice also displays an
        # incompatible placeholder bidding date before the deadline.
        known_kind = (
            "notice" if " ".join((kind or "").casefold().split()) == "сообщение о предоставлении (реализации)"
            else form_kind({"name": kind})
        )
        if known_kind in {"notice", "public_offer", "minimum_price", "sealed_bids"}:
            auction_at = None
        elif known_kind == "auction" and deadline and auction_at and auction_at < deadline:
            auction_at = None
            conflicts.add("auction_at")
        # If any clock was explicitly zoned and then normalized, only
        # accept an all-fields Moscow comparison to GIS. We must not try
        # treating an already normalized field as an unlabelled UTC clock.
        declared_zone = "moscow" if "moscow" in timing_zones else None

        # The provider's wide "Вид торгов" may list both rental and sale.
        # A primary lease heading or an explicitly concluded notice clause
        # can distinguish one lot; a mention of an existing lease cannot.
        rental = self._lease_subject(title) or self._lease_subject(description) or (
            known_kind == "notice" and bool(re.search(
                r"^(?:предварительное\s+согласование\s+)?предоставлени\w*\s+земельного\s+участка\s+в\s+аренду\b"
                r"|(?:^|[.!;])\s*Право\s+аренды[.\s]*$", description, re.I,
            ))
        )
        gis_publication = make_bidexpert_gis_receipt(
            f"bidexpert:{lot_id}", gis_id, numbers,
            {"application_start_at": application_start, "application_deadline": deadline, "auction_at": auction_at},
            conflicts=conflicts, auction_type=kind, declared_zone=declared_zone,
        ) if not rental and len(cards) == 1 and len(soup.select(".stages-list")) == 1 else None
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
                "detail_identity_verified": True,
                "detail_external_id": f"bidexpert:{lot_id}",
                **({"typeTransaction": "LEASE"} if rental else {}),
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

    def _rendered_catalogue_cards(self, soup):
        """Exact server-rendered list; exclude menus, recommendations and ads."""
        roots = soup.select(".bids-full-list")
        if not roots:
            return None
        if len(roots) != 1:
            raise RuntimeError("BidExpert rendered catalogue scope is ambiguous")
        cards = []
        for card in roots[0].select(":scope > article.bids-card"):
            links = card.select(":scope > a.bids-card-link[href]")
            heading = card.select_one(".bids-card-heading > h2")
            external = self._listing_lot_id(links[0].get("href")) if len(links) == 1 else None
            match = re.match(r"Лот\s*№\s*([0-9]{1,20})(?![0-9])(?:\s|$)",
                             heading.get_text(" ", strip=True) if heading else "", re.I)
            if not external or not match or match[1] != external:
                raise RuntimeError("BidExpert rendered catalogue card identity is unverified")
            if any((other := self._listing_lot_id(anchor.get("href"))) and other != external
                   for anchor in card.select("a[href]")):
                raise RuntimeError("BidExpert catalogue card identity is contradictory")
            cards.append((external, card))
        if len({external for external, _card in cards}) != len(cards):
            raise RuntimeError("BidExpert rendered catalogue repeats an exact lot")
        return cards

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
        rendered = self._rendered_catalogue_cards(soup)
        if rendered is None:
            card_id_sets = [
                {ident for anchor in card.select("a[href]") if (ident := self._listing_lot_id(anchor.get("href")))}
                for card in soup.select(".bid-item")
            ]
            if any(len(identifiers) > 1 for identifiers in card_id_sets):
                raise RuntimeError("BidExpert catalogue card identity is contradictory")
            ids = frozenset().union(*card_id_sets)
        else:
            ids = frozenset(external for external, _ in rendered)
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
        page_signature = sha256(",".join(sorted(ids)).encode()).hexdigest() if ids else None
        overlap = self._catalogue_signatures.observe(scope, page, page_signature, ids)
        more = total is not None and page < total
        lots = (self._parse_rendered_catalogue(rendered, filters=filters, endpoint=response.url)
                if rendered is not None else self.parse_listing_html(response.text, filters=filters, endpoint=response.url))
        return lots, {
            "raw_ids": sorted("bidexpert:" + key for key in ids),
            "raw_page_signature": page_signature,
            "source": "bidexpert.ru", "page": page, "total_pages": total, "has_more": more,
            "raw_endpoint": response.url,
            "catalogue_pagination": "unknown" if overlap else (
                "more" if more else "terminal" if explicit_empty or total is not None else "unknown"
            ),
        }

    def _parse_rendered_catalogue(self, cards, *, filters: BidExpertSearchFilters, endpoint: str) -> list[NormalizedLot]:
        from bankrotai.connectors.etp_sources.status_normalization import _status

        result = []
        for external, card in cards:
            heading = card.select_one(".bids-card-heading > h2").get_text(" ", strip=True)
            paragraphs = [
                node.get_text(" ", strip=True) for node in card.select(".bids-card-description > p")
            ]
            body = " ".join(line for line in paragraphs
                            if line.casefold() not in {"недвижимость", "земельные участки", "транспорт"}).strip()
            title = body or heading
            if self._lease_subject(title):
                continue
            numbers = extract_cadastral_numbers(body)
            cadastral_regions = {number.split(":", 1)[0].zfill(2) for number in numbers}
            heading_region = region_code_from_text(heading)
            region_conflict = len(cadastral_regions) > 1 or bool(
                cadastral_regions and heading_region and heading_region not in cadastral_regions
            )
            region = None if region_conflict else next(iter(cadastral_regions), heading_region)
            address = None if region_conflict else self._qualified_address(extract_asset_property_address(
                title=self._property_text(body), cadastral_number=numbers[0] if len(numbers) == 1 else None,
            ))
            status_node = card.select_one(".bids-card-status")
            source_status = status_node.get_text(" ", strip=True) if status_node else ""
            status = "scheduled" if source_status.casefold() in {"опубликован", "опубликована"} else _status(source_status)
            start_price, current_price, price = _catalogue_prices(card.select(".bids-card-price"))
            deadline_text = card.select_one(".bids-card-deadline")
            raw_deadline = deadline_text.get_text(" ", strip=True) if deadline_text else ""
            # The newly observed list doesn't declare a timezone. Retain the
            # wall clock as source evidence; publish only a labelled MSK time.
            deadline = self._parse_moscow_datetime(raw_deadline) if re.search(
                r"(?:\(\s*МСК\s*\)|\bМСК\b)(?!\s*[+-]\s*\d)", raw_deadline, re.I,
            ) else None
            url = f"{self.BASE_URL}/bids/lot/?n={external}"
            result.append(NormalizedLot(
                external_id=f"bidexpert:{external}", source="bidexpert", source_system="bidexpert.ru",
                title=title[:500], description=body[:5000], category=classify_category(title, body),
                region_slug=region, region_name=REGIONS_BY_CODE[region].name if region in REGIONS_BY_CODE else None,
                address=address, cadastral_number=numbers[0] if len(numbers) == 1 else None,
                vin=None, area=None, start_price=start_price, current_price=current_price, auction_status=status,
                lot_url=url, source_url=url, detail_level="search", application_deadline=deadline,
                auction_timezone="Europe/Moscow" if deadline is not None else None,
                raw_data={"cadastral_numbers": numbers, "region_code": region, "raw_endpoint": endpoint,
                          "source_category": filters.category, "source_status": source_status,
                          "catalogue_display_price": price,
                          "catalogue_deadline_text": raw_deadline or None,
                          "catalogue_template": "rendered-card-v1"},
            ))
        return result

    def parse_listing_html(self, html: str, *, filters: BidExpertSearchFilters, endpoint: str = "fixture") -> list[NormalizedLot]:
        soup = BeautifulSoup(html, "lxml")
        rendered = self._rendered_catalogue_cards(soup)
        if rendered is not None:
            return self._parse_rendered_catalogue(rendered, filters=filters, endpoint=endpoint)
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
            if self._lease_subject(title):
                continue
            numbers = extract_cadastral_numbers(title)
            amounts = {
                _positive_amount(re.sub(r"^начальная\s+цена\s*:\s*", "", node.get_text(" ", strip=True), flags=re.I))
                for node in card.select(".start-price")
            }
            price = next(iter(amounts)) if len(amounts) == 1 else None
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
            address = self._qualified_address(extract_address(self._property_text(title)))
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
