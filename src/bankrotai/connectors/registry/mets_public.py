"""Read-only, bounded parser of public M-ETS (МЭТС) real-estate sale cards.

Pilot only: catalogue is NOT an exhaustive trade inventory. No DB writes,
Celery scheduling or archival; callers must inspect the extracted evidence.
"""
from __future__ import annotations

import re
import time
import codecs
from datetime import datetime
from typing import TYPE_CHECKING, Callable
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from bankrotai.connectors.base import AuctionConnector, ConnectorCapabilityError, ConnectorPage
from bankrotai.domain import NormalizedLot
from bankrotai.logic import classify_category
from bankrotai.services.property_address_evidence import extract_asset_property_address

if TYPE_CHECKING:
    from bankrotai.connectors.registry.mets_sync import MetsSourceCrawler

BASE = "https://m-ets.ru"
METS_AUCTION_DATES_CONTRACT_VERSION = 3
# Official public detail mirror: allow a single exact-identity HTTPS hop only.
# The source/system identifier and normalized canonical URL remain m-ets.ru.
DETAIL_MIRROR = "https://meetings.m-ets.ru"
OFFICIAL_DETAIL_HOSTS = frozenset({"m-ets.ru", "meetings.m-ets.ru"})
# Preserve the eight-category operator-captured property scope, including
# standalone land (11). Any change to scope needs a separately accepted
# before/after archive and source identity audit. Statuses remain (0, 1).
# This is a selected-scope catalogue, never a complete platform inventory.
APARTMENTS_URL = (
    BASE + "/search?q=eyJzZWFyY2hfY2F0ZWdvcnkiOiIzNiwzNCwzOSwzNywzOCwyOCw0MSwxMSJ9"
)
DETAIL_PATH = re.compile(r"^/(\d{4,9})-(\d{1,5})/?$")
CADASTRE = re.compile(r"(?<!\d)(\d{2}:\d{1,3}:\d{5,9}:\d{1,9})(?!\d)")
PRICE = re.compile(r"(?<!\w)(\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d{1,12})(?:[,\.](\d{1,2}))?\s*₽")
DATE = re.compile(r"(\d{2}\.\d{2}\.\d{4})\s+(\d{1,2}:\d{2}(?::\d{2})?)(?![\d:])")
RUSSIAN_DATE_TIME = re.compile(
    r"(\d{2}\.\d{2}\.\d{4})\s*г?\.?\s*в\s*(\d{1,2})\s*ч\.?\s*(\d{2})\s*мин\.?",
    re.IGNORECASE,
)
RUSSIAN_DATE_TIME_COLON = re.compile(
    r"(\d{2}\.\d{2}\.\d{4})\s*г?\.?\s*в\s*(\d{1,2}:\d{2}(?::\d{2})?)(?![\d:])",
    re.IGNORECASE,
)
MAX_HTML_BYTES = 2_000_000
# Detail pages can legitimately exceed the catalogue cap because one verified
# M-ETS trade may render many sibling/recommended lot views. Keep a separate
# hard ceiling rather than weakening the catalogue response limit.
MAX_DETAIL_HTML_BYTES = 6_000_000
MAX_DETAIL_SCAN_BYTES = 32_000_000


class MetsEvidenceError(ValueError):
    """Missing or inconsistent public M-ETS evidence; fail closed."""


class _BoundedDetailHtml(str):
    """A detail prefix that records whether the provider response was truncated."""

    _mets_truncated: bool
    _mets_procedure_complete: bool

    def __new__(cls, value: str, *, truncated: bool,
                procedure_complete: bool = False) -> "_BoundedDetailHtml":
        obj = super().__new__(cls, value)
        obj._mets_truncated = truncated
        obj._mets_procedure_complete = procedure_complete
        return obj


def _read_bounded_detail_html(
    response: requests.Response, *, limit: int = MAX_DETAIL_HTML_BYTES,
    expected_sku: str | None = None, prefer_procedure: bool = False,
) -> _BoundedDetailHtml:
    """Bound memory by the prefix/view cap and network by an independent scan cap."""
    from bankrotai.connectors.registry.mets_stream import ExactMetsView

    body = bytearray()
    truncated = False
    extractor = ExactMetsView(expected_sku, limit) if expected_sku else None
    # Prefer the complete, uniquely identified procedure when its dates fit.
    # Never enlarge the network or per-scope memory budget for that fallback.
    procedure = (ExactMetsView(expected_sku, limit, capture_class="competitions-block",
                              require_single_sku=True)
                 if expected_sku and prefer_procedure else None)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    scanned = 0
    try:
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            scanned += len(chunk)
            if extractor is not None:
                if scanned > MAX_DETAIL_SCAN_BYTES:
                    if procedure is not None and extractor.result is not None:
                        return _BoundedDetailHtml(extractor.result, truncated=True)
                    raise MetsEvidenceError("M-ETS detail HTML page exceeds safety limit")
                decoded = decoder.decode(chunk)
                extractor.feed(decoded)
                if procedure is not None:
                    procedure.feed(decoded)
            remaining = limit - len(body)
            if extractor is not None and scanned > limit:
                truncated = True
                if remaining > 0:
                    body.extend(chunk[:remaining])
                if extractor.result is not None:
                    if procedure is not None and procedure.result is not None:
                        return _BoundedDetailHtml(procedure.result, truncated=True, procedure_complete=True)
                    if procedure is None or not procedure.pending_exact_scope:
                        return _BoundedDetailHtml(extractor.result, truncated=True)
                continue
            if remaining <= 0:
                truncated = True
                break
            if len(chunk) > remaining:
                body.extend(chunk[:remaining])
                truncated = True
                break
            body.extend(chunk)
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()

    if truncated and extractor is not None and extractor.result is not None and procedure is not None:
        if procedure.result is not None:
            return _BoundedDetailHtml(procedure.result, truncated=True, procedure_complete=True)
        return _BoundedDetailHtml(extractor.result, truncated=True)
    if truncated and extractor is not None and extractor.saw_primary_view:
        raise MetsEvidenceError("M-ETS detail HTML page exceeds safety limit: incomplete exact view")

    encoding = (
        getattr(response, "encoding", None)
        or requests.utils.get_encoding_from_headers(response.headers)
        or "utf-8"
    )
    try:
        text = bytes(body).decode(encoding, errors="replace")
    except LookupError:
        text = bytes(body).decode("utf-8", errors="replace")
    if not truncated and getattr(response, "url", None) and getattr(response, "request", None):
        from bankrotai.services.browser_reserve import response_hook
        response._content = bytes(body)
        response._content_consumed = True
        if response_hook("m-ets.ru", response).content != bytes(body):
            text = response.text
    return _BoundedDetailHtml(text, truncated=truncated)


def _host_lot_url(url: str) -> tuple[str, str, str]:
    parsed = urlsplit(url)
    match = DETAIL_PATH.fullmatch(parsed.path)
    if parsed.scheme != "https" or parsed.netloc not in OFFICIAL_DETAIL_HOSTS or not match:
        raise MetsEvidenceError("Expected an HTTPS M-ETS lot URL with <trade>-<lot> identity")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise MetsEvidenceError("M-ETS lot URL cannot have a query, fragment or credentials")
    trade, lot = match.groups()
    return f"{BASE}/{trade}-{lot}", trade, lot


def detail_request_url(url: str) -> str:
    """Return the preferred public detail origin for a canonical M-ETS lot."""
    canonical, _trade, _lot = _host_lot_url(url)
    return DETAIL_MIRROR + urlsplit(canonical).path


def detail_request_candidates(url: str) -> tuple[str, str]:
    """Return exact-identity detail origins in safe preference order."""
    canonical, _trade, _lot = _host_lot_url(url)
    return DETAIL_MIRROR + urlsplit(canonical).path, canonical


def is_detail_placeholder(html: str) -> bool:
    """Detect the provider's HTTP-200 spinner/interstitial, not a lot page."""
    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one('[itemprop="sku"][content], .lot-container') is not None:
        return False
    return soup.select_one(
        ".gorizontal-vertikal img[src^='data:image/gif;base64,']"
    ) is not None


def discover_lot_urls(html: str, *, limit: int = 10) -> list[str]:
    """Extract only canonical detail links from the official public catalogue."""
    if not 1 <= limit <= 50:
        raise ValueError("pilot limit must be 1..50")
    soup = BeautifulSoup(html, "html.parser")
    identity = soup.select_one('meta[property="og:url"]')
    if identity is not None and identity.get("content") == BASE + "/":
        raise MetsEvidenceError("Homepage is not a verified M-ETS search catalogue")
    result: list[str] = []
    seen: set[str] = set()
    for link in soup.select("a[href]"):
        href = urljoin(BASE, str(link["href"]))
        try:
            canonical, _trade, _lot = _host_lot_url(href)
        except MetsEvidenceError:
            continue
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
            if len(result) >= limit:
                break
    return result


def _price_before_label(text: str, label: str) -> float | None:
    for occurrence in re.finditer(re.escape(label), text, flags=re.IGNORECASE):
        # A labelled price should immediately precede the label, not be a
        # deposit or a number deep inside a document/disclosure paragraph.
        preceding = text[max(0, occurrence.start() - 65): occurrence.start()]
        found = list(PRICE.finditer(preceding))
        if found and not preceding[found[-1].end():].strip():
            number = found[-1].group(1)
            cents = found[-1].group(2) or ""
            value = float(re.sub(r"[\s\u00a0\u202f]", "", number) + ("." + cents if cents else ""))
            if value > 0:
                return value
    return None


def _date_after_label(text: str, label: str) -> datetime | None:
    text, label = text.casefold().replace("ё", "е"), label.casefold().replace("ё", "е")
    prefix = r"(?<!\w)" + re.escape(label) + r"\s*:?\s*"
    def clock_date(found):
        clock = found.group(2)
        return datetime.strptime(found.group(1) + " " + clock,
                                 "%d.%m.%Y %H:%M" + (":%S" if clock.count(":") == 2 else ""))

    found = re.search(prefix + DATE.pattern, text, flags=re.IGNORECASE)
    if found is not None:
        try:
            return clock_date(found)
        except ValueError:
            return None
    found = re.search(prefix + RUSSIAN_DATE_TIME.pattern, text, flags=re.IGNORECASE)
    if found is not None:
        try:
            clock = f"{int(found.group(2)):02d}:{found.group(3)}"
            return datetime.strptime(found.group(1) + " " + clock, "%d.%m.%Y %H:%M")
        except ValueError:
            return None
    found = re.search(prefix + RUSSIAN_DATE_TIME_COLON.pattern, text, flags=re.IGNORECASE)
    if found is None:
        return None
    try:
        return clock_date(found)
    except ValueError:
        return None


def _price_periods(procedure):
    panels = procedure.select(".lot-info-item.price-table-item")
    if len(panels) != 1 or panels[0].find_parent(class_="card-item"):
        return []
    title = panels[0].select_one(".title")
    if not title or title.get_text(" ", strip=True) != "График снижения цены":
        return []
    periods: list[dict[str, str]] = []
    for row in panels[0].select("tr.price__tables"):
        cells = row.find_all("td", recursive=False)
        dates = row.select("span.longdate")
        if len(cells) < 4 or len(dates) != 2 or cells[0].get_text(strip=True) != str(len(periods) + 1):
            return []
        try:
            start, end = [datetime.strptime(node.get_text(strip=True), "%d.%m.%Y %H:%M") for node in dates]
        except ValueError:
            return []
        if start >= end or (periods and start.isoformat() < periods[-1]["end"]):
            return []
        periods.append({"start": start.isoformat(), "end": end.isoformat(),
                        "price_text": cells[3].get_text(" ", strip=True)})
    return periods


def parse_mets_lot(html: str, url: str) -> NormalizedLot:
    """Build one evidence-backed source lot; never infer terminal status."""
    canonical, trade, lot_number = _host_lot_url(url)
    truncated_detail = bool(getattr(html, "_mets_truncated", False))
    if is_detail_placeholder(html):
        raise MetsEvidenceError("M-ETS detail placeholder/interstitial")
    soup = BeautifulSoup(html, "html.parser")
    for element in soup(["script", "style", "noscript"]):
        element.decompose()
    expected_sku = f"{trade}-МЭТС-{lot_number}"
    sku_nodes = soup.select('[itemprop="sku"][content]')
    matching_skus = [node for node in sku_nodes if node.get("content") == expected_sku]
    if sku_nodes and len(matching_skus) != 1:
        raise MetsEvidenceError("Page SKU contradicts URL or is ambiguous")
    if (
        truncated_detail
        and (
            len(matching_skus) != 1
            or matching_skus[0].find_parent(class_="lot-container") is None
        )
    ):
        raise MetsEvidenceError(
            "Truncated M-ETS detail lacks exact scoped SKU evidence"
        )
    scope = (
        matching_skus[0].find_parent(class_="lot-container")
        if matching_skus else None
    ) or soup
    text = scope.get_text(" ", strip=True)
    if len(text) < 80:
        raise MetsEvidenceError("M-ETS lot page is empty or script-only")
    # A single exact SKU inside its lot container is independent identity evidence:
    # the provider sometimes renders the human-readable identifier outside it.
    # For legacy/unscoped pages, continue requiring the ID in visible text.
    if expected_sku not in text and (not matching_skus or scope is soup):
        raise MetsEvidenceError("Page has no matching M-ETS trade/lot identifier")

    # Real M-ETS h2.lot-title includes collapsed UI text "еще".
    for collapsed in scope.select("h2.lot-title [ellipse]"):
        collapsed.decompose()
    headings = [
        heading.get_text(" ", strip=True)
        for heading in scope.find_all(["h1", "h2"])
    ]
    title = next(
        (heading for heading in headings if heading and "МЭТС" not in heading
         and not heading.lower().startswith("лот ")), None
    )
    if not title:
        raise MetsEvidenceError("No trustworthy M-ETS lot title in HTML")

    # The first 4k characters of saved HTML are login/crypto dialogs.
    # Read only the primary lot panel so recommended cards cannot overwrite it.
    primary_description = scope.select_one('[itemprop="description"]')
    if (
        not truncated_detail
        and primary_description is None
        and scope is not soup
        and len(sku_nodes) == 1
    ):
        # Official November 2026 HTML puts the primary detail description
        # OUTSIDE .lot-container, although the verified SKU/title/price/status
        # remain inside. Never borrow a description from another lot or a
        # recommended-card subtree; only one independently identified SKU
        # and exactly one official unscoped description make this safe.
        all_descriptions = soup.select('[itemprop="description"]')
        if len(all_descriptions) == 1:
            candidate = all_descriptions[0]
            if (
                candidate.find_parent(class_="lot-container") is None
                and candidate.find_parent(class_="card-item") is None
            ):
                primary_description = candidate
    description = primary_description.get_text(" ", strip=True) if primary_description else ""
    # Legacy compact HTML may lack schema.org description. Fall back to
    # text only when there are no recommendation cards to misattribute.
    cadastral_scope = title + " " + description
    if (
        not truncated_detail
        and not primary_description
        and not scope.select("a.card-item")
        and (scope is not soup or not soup.select(".generalview-container"))
    ):
        # A legacy unscoped page may use text-only evidence, but it must not
        # borrow cadastres from separately rendered property recommendation views.
        cadastral_scope = text[:4000]
    # A single M-ETS lot can contain both land and buildings, each with a
    # distinct cadastre. Retain all *uniquely observed* numbers from the verified
    # main description; cadastral_number remains a legacy representative,
    # never proof that a multi-object lot has only one property.
    cadastral_numbers = list(dict.fromkeys(CADASTRE.findall(cadastral_scope)))

    # Modern M-ETS detail pages place cadastral evidence outside .lot-container,
    # in a sibling .lot-info-block within the SAME .generalview-container.
    # Recommendations have their own views (often under <noindex>) and must
    # never supply fields for the verified primary lot.
    if matching_skus and scope is not soup:
        primary_view = matching_skus[0].find_parent(class_="generalview-container")
        if primary_view is not None and primary_view.find_parent("noindex") is None:
            view_skus = primary_view.select('[itemprop="sku"][content]')
            view_lots = primary_view.select(".lot-container")
            if (
                len(view_skus) == 1
                and view_skus[0] is matching_skus[0]
                and len(view_lots) == 1
                and view_lots[0] is scope
            ):
                for marker in primary_view.select(
                    ".lot-info-block.info-type_1 .kad_num .kn_span"
                ):
                    if (
                        marker.find_parent(class_="generalview-container") is not primary_view
                        or marker.find_parent("noindex") is not None
                        or marker.find_parent(class_="card-item") is not None
                    ):
                        continue
                    for number in CADASTRE.findall(marker.get_text(" ", strip=True)):
                        if number not in cadastral_numbers:
                            cadastral_numbers.append(number)

    cadastral = cadastral_numbers[0] if cadastral_numbers else None
    summary_nodes = scope.select(".lot-cost-item")
    initial = None
    current = None
    minimum = None
    for item in summary_nodes:
        classes = item.get("class", [])
        label = item.select_one(".title")
        value = item.select_one(".value")
        if label is None or value is None:
            continue
        label_text = label.get_text(" ", strip=True)
        parsed_price = _price_before_label(
            value.get_text(" ", strip=True) + " " + label_text, label_text
        )
        if label_text == "Начальная цена":
            initial = parsed_price
        elif label_text == "Текущая цена":
            current = parsed_price
        elif label_text == "Минимальная цена":
            minimum = parsed_price
    deposit_node = scope.select_one(".lot-cost-item.zadat")
    deposit = None
    if deposit_node is not None:
        deposit_value = deposit_node.select_one(".value")
        if deposit_value is not None:
            deposit = _price_before_label(
                deposit_value.get_text(" ", strip=True) + " Размер задатка",
                "Размер задатка",
            )
    # Some current provider templates omit the historical CSS class on price
    # blocks. Labels are the contract; never substitute deposit/minimum price.
    if initial is None:
        initial = _price_before_label(text[:5000], "Начальная цена")
    if current is None:
        current = _price_before_label(text[:5000], "Текущая цена")
    if minimum is None:
        minimum = _price_before_label(text[:5000], "Минимальная цена")
    status_node = scope.select_one(".lot-cost-item.status .lot-status-name")
    source_status = (
        status_node.get_text(" ", strip=True) if status_node
        else text[:4000]
    )
    explicit_status = source_status.strip().casefold().replace("ё", "е")
    if status_node is not None and explicit_status in {
        "торги завершены", "торги состоялись", "торги не состоялись",
        "торги отменены", "лот снят с торгов",
    }:
        status = "closed"
    elif status_node is not None and explicit_status == "торги приостановлены":
        status = "paused"
    elif "Торги в стадии приема заявок" in source_status:
        status = "active"
    elif "Объявленные торги" in source_status:
        status = "scheduled"
    else:
        status = "unknown"
    # Some exact lot timing blocks omit the CSS "date" class, while
    # another (usually the current period deadline) still has it.
    summary_labels = (
        "Начало приема заявок", "Окончание приема заявок",
        "Окончание приема заявок на периоде", "Дата торгов",
        "Дата проведения торгов", "Дата и время проведения торгов",
    )
    summary_parts = []
    for item in scope.select(".lot-cost-item"):
        label = item.select_one(".title")
        if "date" not in item.get("class", ()) and (
            label is None or label.get_text(" ", strip=True).casefold().replace("ё", "е").rstrip(":")
            not in {value.casefold() for value in summary_labels}
        ):
            continue
        summary_parts.append(item.get_text(" ", strip=True))
    summary_parts = summary_parts or [text[:5000]]

    def summary_clock(*labels):
        observed = {value for snippet in summary_parts for label in labels
                    if (value := _date_after_label(snippet, label)) is not None}
        return next(iter(observed)) if len(observed) == 1 else None

    deadline = summary_clock("Окончание приема заявок")
    period_deadline = summary_clock("Окончание приема заявок на периоде")
    auction_at = summary_clock("Дата торгов", "Дата проведения торгов", "Дата и время проведения торгов")
    application_start = summary_clock("Начало приема заявок")
    auction_type = None
    price_periods = []
    sealed_result = None
    # Current HTML places the procedure timeline beside the primary lot,
    # outside .lot-container and inside a noindex disclosure block. Bind that
    # block to the exact SKU; recommendations and another procedure must never
    # supply a date. A truncated view needs independently complete procedure
    # scope from the bounded stream extractor.
    complete_procedure = bool(getattr(html, "_mets_procedure_complete", False))
    if matching_skus and (not truncated_detail or complete_procedure):
        procedure = matching_skus[0].find_parent(class_="competitions-block")
        if procedure is not None and procedure.select('[itemprop="sku"][content]') == matching_skus:
            fields: dict[str, set[str]] = {}
            for item in procedure.select(".lot-info-block.info-type_3 .lot-info-item"):
                if (item.find_parent(class_="competitions-block") is not procedure
                        or item.find_parent(class_="card-item") is not None):
                    continue
                label, value = item.select_one(".title"), item.select_one(".value")
                if label is not None and value is not None:
                    key = " ".join(label.get_text(" ", strip=True).casefold().replace("ё", "е").split()).rstrip(":")
                    observed = value.get_text(" ", strip=True)
                    if observed:
                        fields.setdefault(key, set()).add(observed)

            def clocks(*labels):
                return {date for label in labels for value in fields.get(label, ())
                        if (date := _date_after_label(label + " " + value, label)) is not None}

            def procedure_clock(summary, *labels):
                dates = clocks(*labels)
                return next(iter(dates)) if len(dates) == 1 else (summary if not dates else None)

            application_start = procedure_clock(
                application_start, "начало предоставления заявок на участие", "начало приема заявок",
                "дата и время начала приема заявок", "начало подачи заявок", "дата и время начала подачи заявок",
            )
            deadline = procedure_clock(
                deadline, "окончание предоставления заявок на участие", "окончание приема заявок",
                "дата и время окончания приема заявок", "окончание подачи заявок", "дата и время окончания подачи заявок",
            )
            forms = fields.get("форма проведения торгов и подачи предложений", set())
            auction_type = next(iter(forms)) if len(forms) == 1 else None
            if auction_type == "Аукцион «Своя цена»":
                price_periods = _price_periods(procedure)
            auction_candidates = [
                auction_at,
                *clocks("дата торгов", "дата проведения торгов",
                        "дата и время проведения торгов", "дата и время начала торгов"),
            ]
            auction_form = " ".join(str(auction_type or "").casefold().replace("ё", "е").split())
            is_public_offer = bool(re.search(r"публичн\w*\s+предлож", auction_form))
            is_open_auction = "аукцион" in auction_form and not is_public_offer
            if auction_form == "открытый конкурс с открытой формой представления предложений о цене":
                auction_candidates.extend(clocks("начало подачи предложений о цене имущества"))
            if is_open_auction:
                # M-ETS open-auction cards publish the actual bidding start as
                # "Начало подачи предложений о цене имущества". The later
                # "Дата и время подведения результатов торгов" is not auction_at.
                auction_candidates.extend(clocks("начало подачи предложений о цене имущества"))
                # Some primary cards repeat the same start in the official
                # procedure's long application/price-offer instructions.
                procedure_values = " ".join(value for group in fields.values() for value in sorted(group))
                auction_candidates.extend((
                    _date_after_label(procedure_values, "Торги будут проводиться"),
                    _date_after_label(procedure_values, "Торги состоятся"),
                ))
            observed_auction_dates = {
                value for value in auction_candidates if value is not None
            }
            if (not observed_auction_dates and application_start and deadline and application_start <= deadline
                    and auction_type == "Открытый аукцион с закрытой формой представления предложений о цене"):
                result_clock = procedure_clock(None, "дата и время подведения результатов торгов")
                if result_clock and result_clock >= deadline:
                    sealed_result = result_clock.strftime("%d.%m.%Y %H:%M:%S")
            # Conflicting exact-primary date labels remain unresolved.
            auction_at = (
                next(iter(observed_auction_dates))
                if len(observed_auction_dates) == 1 else None
            )
    if (matching_skus and not truncated_detail and len(sku_nodes) == 1
            and auction_type in {"Аукцион на повышение «Своя цена»", "Аукцион «Своя цена»"}
            and (deadline or (period_deadline and price_periods)) and application_start is None):
        # The start is displayed in a popup. Read only the fixed literal, never run scripts.
        popups = re.findall(r"function\s+timeBid\s*\(\s*\)\s*\{([^{}]{1,1200})\}", html)
        if len(popups) == 1:
            match = re.search(
                r"""<div class='title'>Начало приема заявок:</div>"\s*\+\s*"""
                r""""<div class='value'>(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2})</div>""", popups[0],
            )
            if match:
                value = _date_after_label("Начало приема заявок " + match[1], "Начало приема заявок")
                # A price table alone is insufficient. Verify the explicit
                # popup and the active period against the same ordered grid.
                if (value and not deadline and period_deadline and price_periods
                        and value.isoformat() == price_periods[0]["start"]
                        and any(p["end"] == period_deadline.isoformat() for p in price_periods)):
                    application_start = value
                elif value and deadline and value <= deadline:
                    application_start = value
    if application_start and deadline and application_start > deadline:
        application_start = deadline = None
    category = classify_category(title, (title + " " + description)[:3000] or text[:3000])
    # Retain the source-local safeguard for transport disclosure text. Property
    # inventory acceptance still requires independently scoped cadastral evidence;
    # a property category alone never proves admission.
    # Override ONLY a car result when the specific lot's trusted title names
    # property AND the same verified lot has cadastral evidence. A car title
    # and vague/mixed titles remain fail-closed.
    title_category = classify_category(title, "")
    if (
        category == "car"
        and cadastral_numbers
        and title_category in {
            "apartment", "living", "house", "land", "parking", "commercial_room",
            "commercial_building", "commercial_building_with_land",
            "unfinished", "complex", "real_estate",
        }
    ):
        category = title_category
    address = extract_asset_property_address(
        title=title,
        description=description,
        cadastral_number=cadastral,
    )

    image_urls: list[str] = []
    image_scope = scope
    for node in image_scope.select("img, a[href], [style*='background-image']"):
        candidates = [
            str(node.get("data-src") or ""),
            str(node.get("data-original") or ""),
            str(node.get("src") or ""),
            str(node.get("href") or ""),
        ]
        candidates.extend(re.findall(
            r"url\(['\"]?([^)'\"]+)", str(node.get("style") or ""), re.I
        ))
        for raw_image in candidates:
            raw_image = raw_image.strip()
            if not raw_image or raw_image.startswith(("data:", "javascript:")):
                continue
            lowered = raw_image.casefold()
            if any(token in lowered for token in ("logo", "icon", "avatar", "captcha", "spinner")):
                continue
            path = urlsplit(raw_image).path.casefold()
            if not (
                re.search(r"\.(?:jpe?g|png|webp)(?:$|\?)", lowered)
                or any(token in path for token in ("/upload", "/photo", "/image", "/file"))
            ):
                continue
            image_url = urljoin(DETAIL_MIRROR + "/", raw_image)
            if image_url not in image_urls:
                image_urls.append(image_url)
    if (
        not truncated_detail
        and not image_urls
        and scope is not soup
        and len(sku_nodes) == 1
    ):
        # The official page may render its gallery outside .lot-container,
        # just like its primary description.  With one independently verified
        # SKU it is safe to inspect only gallery/photo-shaped nodes outside
        # recommendation cards.
        for node in soup.select(
            ".gallery img, [class*='gallery'] img, [class*='photo'] img, "
            "a[href$='.jpg'], a[href$='.jpeg'], a[href$='.png'], a[href$='.webp']"
        ):
            if node.find_parent(class_="card-item") is not None:
                continue
            raw_image = str(
                node.get("data-src") or node.get("data-original")
                or node.get("src") or node.get("href") or ""
            ).strip()
            if not raw_image:
                continue
            image_url = urljoin(DETAIL_MIRROR + "/", raw_image)
            if image_url not in image_urls:
                image_urls.append(image_url)

    # Keep the canonical provider URL in stored/public evidence. Runtime fetch
    # may use the mirror first, but the mirror is not a trustworthy user-facing
    # detail URL when it serves a generic spinner placeholder.
    public_detail_url = canonical
    return NormalizedLot(
        external_id=f"{trade}-{lot_number}",
        source="m-ets.ru",
        source_system="m-ets.ru",
        title=title[:500],
        description=(description or text[:3000])[:3000],
        category=category,
        region_slug=None,
        region_name=None,
        address=address,
        cadastral_number=cadastral,
        vin=None,
        area=None,
        start_price=initial,
        current_price=current,
        auction_status=status,
        lot_url=public_detail_url,
        source_url=public_detail_url,
        detail_level="public_detail",
        raw_data={
            "source": "official_public_etp",
            "evidence_scope": "pilot_non_exhaustive",
            "cadastral_numbers": cadastral_numbers,
            "cadastral_multi_object": len(cadastral_numbers) > 1,
            "trade_number": f"{trade}-МЭТС",
            "lot_number": int(lot_number),
            "status_evidence": status,
            **({"price_periods": price_periods} if price_periods else {}),
            **({"sealed_result_at": sealed_result} if sealed_result else {}),
            "period_deadline": period_deadline.isoformat() if period_deadline else None,
            "source_current_price_observed": current is not None,
            "source_initial_price_observed": initial is not None,
            "source_status_text": source_status[:160] if status_node else None,
            "deposit_rub": deposit,
            "minimum_price": minimum,
            "image_url": image_urls[0] if image_urls else None,
            "image_urls": image_urls,
            "mentions_pledge": ("залоге" in description.lower() or "залог" in description.lower()),
            "complete_search_pagination": False,
            "detail_html_truncated": truncated_detail,
            "detail_procedure_scope_complete": complete_procedure,
            "auction_dates_contract_version": METS_AUCTION_DATES_CONTRACT_VERSION,
        },
        application_start_at=application_start,
        application_deadline=deadline,
        auction_at=auction_at,
        auction_type=auction_type,
        auction_timezone="Europe/Moscow",
        next_price_reduction_at=period_deadline,
        procedure_number=f"{trade}-МЭТС",
        platform_name="МЭТС",
    )


class MetsPublicPilot:
    """Never imply all listings were crawled. No S3/PostgreSQL access."""

    def __init__(self, *, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()
        self._last_request_at: float | None = None

    def _get(
        self, url: str, *, before_request: Callable[[str], None] | None = None,
        prefer_procedure_dates: bool = True,
    ) -> str:
        detail = url != APARTMENTS_URL
        candidates: tuple[str, ...] = detail_request_candidates(url) if detail else (url,)
        if detail and time.monotonic() < getattr(self, "_mirror_placeholder_until", 0.0):
            candidates = tuple(value for value in candidates if urlsplit(value).netloc != "meetings.m-ets.ru")
        placeholder_seen = False
        attempts = iter((0.5, 1.0, 2.0, None))
        for request_url in candidates:
            extended_read = False
            extended_used = False
            for delay in attempts:
                response = None
                stream_detail = detail and isinstance(self.session, requests.Session)
                try:
                    if self._last_request_at is not None:
                        remaining = 0.5 - (time.monotonic() - self._last_request_at)
                        if remaining > 0:
                            time.sleep(remaining)
                    self._last_request_at = time.monotonic()
                    if before_request is not None:
                        before_request(request_url)
                    kwargs = {
                        "timeout": (5, 75 if extended_read else 20), "allow_redirects": False,
                        "headers": {"User-Agent": "TORGI-source-quality-pilot/0.1", "Accept": "text/html"},
                    }
                    if stream_detail:
                        kwargs["stream"] = True
                    extended_used = extended_used or extended_read
                    extended_read = False
                    response = self.session.get(request_url, **kwargs)
                    if response.status_code in {401, 403, 429}:
                        response.raise_for_status()
                        raise MetsEvidenceError("M-ETS provider access explicitly refused")
                    if 500 <= response.status_code <= 504:
                        if delay is None:
                            response.raise_for_status()
                            raise MetsEvidenceError("M-ETS transient HTTP failure persisted")
                        time.sleep(delay)
                        continue
                    response.raise_for_status()
                    # The retired mirror sends every SKU to the meetings index.
                    # Only retry the independently validated canonical SKU URL.
                    if (detail and urlsplit(request_url).netloc == "meetings.m-ets.ru"
                            and response.status_code == 308
                            and response.headers.get("Location") == "https://m-ets.ru/meets"):
                        self._mirror_placeholder_until = time.monotonic() + 60.0
                        placeholder_seen = True
                        break
                    if 300 <= response.status_code < 400:
                        raise MetsEvidenceError("Redirect from public M-ETS page; do not follow")
                    if "text/html" not in response.headers.get("Content-Type", "text/html").lower():
                        raise MetsEvidenceError("Expected HTML from M-ETS, not API or binary data")
                    if stream_detail:
                        _canonical, trade, number = _host_lot_url(url)
                        html = _read_bounded_detail_html(
                            response, expected_sku=f"{trade}-МЭТС-{number}",
                            prefer_procedure=prefer_procedure_dates,
                        )
                        if html._mets_truncated:
                            try:
                                parse_mets_lot(html, url)
                            except MetsEvidenceError as exc:
                                raise MetsEvidenceError("M-ETS detail HTML page exceeds safety limit") from exc
                    else:
                        limit = MAX_DETAIL_HTML_BYTES if detail else MAX_HTML_BYTES
                        if len(response.content) > limit:
                            kind = "detail" if detail else "catalogue"
                            raise MetsEvidenceError(f"M-ETS {kind} HTML page exceeds safety limit")
                        html = response.text
                    if detail and is_detail_placeholder(html):
                        placeholder_seen = True
                        if urlsplit(request_url).netloc == "meetings.m-ets.ru":
                            # A fresh, short-lived observation avoids repeatedly downloading
                            # the same HTTP-200 spinner for every exact lot in this worker.
                            self._mirror_placeholder_until = time.monotonic() + 60.0
                        break
                    return html
                except requests.exceptions.SSLError:
                    raise
                except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
                    # iter_content wraps urllib3 read timeouts as ConnectionError.
                    # Allow one longer read only after a successful HTML response on this origin.
                    from urllib3.exceptions import ReadTimeoutError
                    extended_read = bool(
                        stream_detail and not extended_used and response is not None and response.status_code == 200
                        and (isinstance(exc, requests.ReadTimeout)
                             or (exc.args and isinstance(exc.args[0], ReadTimeoutError)))
                    )
                    if delay is None:
                        raise
                    time.sleep(delay)
                    # Preserve the four-request budget across both validated origins.
                    if detail and request_url != candidates[-1] and delay >= 1.0:
                        self._mirror_placeholder_until = time.monotonic() + 60.0
                        break
                finally:
                    if response is not None and stream_detail:
                        response.close()
        if placeholder_seen:
            raise MetsEvidenceError("M-ETS detail placeholder/interstitial")
        raise MetsEvidenceError("M-ETS detail page unavailable")

    def preview(self, *, max_lots: int = 5) -> dict:
        if not 1 <= max_lots <= 10:
            raise ValueError("bounded M-ETS pilot supports up to 10 sale cards")
        urls = discover_lot_urls(self._get(APARTMENTS_URL), limit=max_lots)
        if not urls:
            raise MetsEvidenceError("No lot hyperlinks in M-ETS catalogue: possible frontend change")
        rows = []
        failures = []
        for url in urls:
            try:
                lot = parse_mets_lot(self._get(url), url)
                rows.append({
                    "external_id": lot.external_id,
                    "title": lot.title,
                    "category": lot.category,
                    "cadastral_number": lot.cadastral_number,
                    "start_price": lot.start_price,
                    "current_price": lot.current_price,
                    "status": lot.auction_status,
                    "application_deadline": (
                        lot.application_deadline.isoformat() if lot.application_deadline else None
                    ),
                    "url": lot.lot_url,
                })
            except (MetsEvidenceError, requests.RequestException, ValueError) as exc:
                # Do not claim successes if the card has an unverified schema.
                failures.append({"url": url, "error_type": type(exc).__name__})
        return {
            "source": "m-ets.ru",
            "category": "selected_real_estate_categories",
            "catalogue_url": APARTMENTS_URL,
            "complete_source_inventory": False,
            "safe_for_archival": False,
            "written_to_database": False,
            "discovered": len(urls),
            "parsed": len(rows),
            "failed": len(failures),
            "lots": rows,
            "failures": failures,
        }


class MetsConnector(AuctionConnector):
    """Explicit connector registry entry; ingestion search is locked until full crawl."""

    source_id = "m-ets.ru"
    capabilities = frozenset({"fetch_lot", "read_only_pilot"})

    def __init__(self, *, session: requests.Session | None = None) -> None:
        self.pilot = MetsPublicPilot(session=session)
        self._source_crawler: MetsSourceCrawler | None = None
        self._incremental_detail_cache: dict[str, dict] = {}

    def configure_incremental_detail_cache(self, snapshots: dict[str, dict]) -> None:
        self._incremental_detail_cache = dict(snapshots)
        if self._source_crawler is not None:
            self._source_crawler.set_detail_cache(self._incremental_detail_cache)

    async def prepare_catalogue(self, filters) -> dict | None:
        from bankrotai.connectors.registry.mets_sync import MetsSourceCrawler, MetsSyncFilters
        import asyncio

        if not isinstance(filters, MetsSyncFilters):
            return None
        if self._source_crawler is None:
            self._source_crawler = MetsSourceCrawler(self.pilot)
        return await asyncio.to_thread(self._source_crawler.prepare_catalogue, filters)

    def restore_resume_checkpoint(self, checkpoint: dict) -> str | None:
        from bankrotai.connectors.registry.mets_sync import MetsSourceCrawler
        if self._source_crawler is None:
            self._source_crawler = MetsSourceCrawler(self.pilot)
            self._source_crawler.set_detail_cache(self._incremental_detail_cache)
        return self._source_crawler.restore_checkpoint(checkpoint)

    async def search(self, filters=None, cursor=None) -> ConnectorPage:
        from bankrotai.connectors.registry.mets_sync import (
            MetsSourceCrawler, MetsSyncFilters,
        )
        from bankrotai.connectors.registry.etp_incremental import (
            EtpIncrementalFilters, incremental_mets_search,
        )
        import asyncio

        if isinstance(filters, MetsSyncFilters):
            if self._source_crawler is None:
                self._source_crawler = MetsSourceCrawler(self.pilot)
                self._source_crawler.set_detail_cache(self._incremental_detail_cache)
            return await self._source_crawler.search(filters, cursor)
        if not isinstance(filters, EtpIncrementalFilters) or filters.source_id != self.source_id:
            raise ConnectorCapabilityError(
                "M-ETS only supports explicitly scoped non-archival incremental filters"
            )
        return await asyncio.to_thread(incremental_mets_search, self.pilot, filters, cursor)

    async def fetch_lot(self, external_id: str) -> NormalizedLot:
        import asyncio

        if not re.fullmatch(r"\d{4,9}-\d{1,5}", external_id):
            raise MetsEvidenceError("M-ETS external_id must be <trade>-<lot>")
        url = f"{BASE}/{external_id}"
        html = await asyncio.to_thread(self.pilot._get, url)
        return parse_mets_lot(html, url)

    async def fetch_auction_dates(self, external_id: str) -> NormalizedLot:
        import asyncio

        if not re.fullmatch(r"\d{4,9}-\d{1,5}", external_id):
            raise MetsEvidenceError("M-ETS external_id must be <trade>-<lot>")
        url = f"{BASE}/{external_id}"
        html = await asyncio.to_thread(self.pilot._get, url, prefer_procedure_dates=True)
        return parse_mets_lot(html, url)

    async def preview(self, *, max_lots: int = 5) -> dict:
        import asyncio

        return await asyncio.to_thread(self.pilot.preview, max_lots=max_lots)
