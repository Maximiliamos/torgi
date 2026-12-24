"""Electro-torgi public procedure catalogue evidence (not a lot ingestion adapter).

Based on the historical public DOM capture and the operator's 24 December
2026 status=4 snapshot. Procedure URLs and aggregate prices are not per-lot
detail evidence. Do not enable persistence until the exact lot-detail
contract and live access are established.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup, Tag

from bankrotai.connectors.etp_sources.asset_classification import classify_etp_category
from bankrotai.domain import NormalizedLot

SOURCE = "electro-torgi.ru"
HOST = "bankrotstvo.electro-torgi.ru"
BASE = f"https://{HOST}/lots"
FILTERS = {
    "search": "true", "search_text": "", "competition": "", "status_id": "4",
    "competition_type": "", "debtor": "", "organizer": "", "arbitration_administrator_name": "",
    "applications_start_date": "", "applications_start_date_from": "", "applications_start_date_to": "",
    "applications_end_date": "", "applications_end_date_from": "", "applications_end_date_to": "",
    "unsealing_date": "", "unsealing_date_from": "", "unsealing_date_to": "",
}
LISTING_URL = f"{BASE}?{urlencode(FILTERS)}"
_PROCEDURE = re.compile(r"/(?:oaof|otpp|oacf|ztpp|ocof)/[0-9]+")
_ACTIVE_STATUS = "Идет прием заявок"


class ElectroCatalogueError(ValueError):
    """Unverified catalogue schema; never treat as an empty successful pass."""


@dataclass(frozen=True)
class ProcedureObservation:
    identity: str
    lot_count: int
    application_start: datetime | None
    application_end: datetime | None
    candidate_categories: tuple[str, ...]


@dataclass(frozen=True)
class CataloguePage:
    procedures: tuple[ProcedureObservation, ...]
    page: int
    next_page: int | None
    terminal_proven: bool


def _error(reason: str) -> ElectroCatalogueError:
    return ElectroCatalogueError(f"{SOURCE}: catalogue schema is unverified: {reason}")


def _filtered_page(url: str, page: int) -> bool:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != HOST or parts.path != "/lots" or parts.fragment:
        return False
    query = parse_qs(parts.query, keep_blank_values=True)
    if set(query) - (set(FILTERS) | {"page"}):
        return False
    if query.get("page", ["1"]) != [str(page)]:
        return False
    return all(query.get(key, [""]) == [value] for key, value in FILTERS.items())


def _date(card: Tag, icon: str, label: str) -> datetime | None:
    nodes = card.select(f"nobr i.{icon}")
    if not nodes:
        return None
    if len(nodes) != 1 or nodes[0].get("title") != label:
        raise _error("ambiguous application date label")
    parent = nodes[0].parent
    if not isinstance(parent, Tag):
        raise _error("missing application date container")
    try:
        # Keep the source's Moscow wall clock; this audit does not write UTC dates.
        return datetime.strptime(parent.get_text(" ", strip=True), "%d.%m.%Y %H:%M:%S")
    except ValueError as exc:
        raise _error("invalid application date") from exc


def parse_catalogue_page(html: str | bytes, *, url: str, page: int) -> CataloguePage:
    """Parse only the exact active filter and prove native next/terminal controls."""
    if not _filtered_page(url, page):
        raise _error("wrong response URL/filter or page")
    soup = BeautifulSoup(html, "html.parser")
    forms = soup.select("form#search_form")
    if len(forms) != 1:
        raise _error("active search form missing")
    form = forms[0]
    if str(form.get("method", "")).casefold() != "get" or urljoin(url, str(form.get("action", ""))) != BASE:
        raise _error("search form contract changed")
    selected = form.select('select[name="status_id"] option[selected]')
    if len(selected) != 1 or selected[0].get("value") != "4" or selected[0].get_text(" ", strip=True) != _ACTIVE_STATUS:
        raise _error("status=4 not selected")
    hidden = form.select('input[name="search"][value="true"]')
    if len(hidden) != 1:
        raise _error("search filter not confirmed")

    # The observed layout has one collection for the search form and a
    # separate collection containing only procedure cards. Count every
    # direct row of that collection, including malformed ones.
    collections = [
        group for group in soup.select("ul.collection")
        if group.select_one("a.block-lot") or group.select_one('[class*="competition-status-text-"]')
    ]
    if len(collections) != 1:
        raise _error("procedure collection missing or ambiguous; empty contract not proven")
    rows = collections[0].find_all("li", recursive=False)
    if not rows or any("collection-item" not in row.get("class", []) for row in rows):
        raise _error("malformed procedure row")
    observations: list[ProcedureObservation] = []
    identities: set[str] = set()
    for card in rows:
        links = {urljoin(BASE, str(a.get("href", ""))) for a in card.select("a.block-lot[href]")}
        if len(links) != 1:
            raise _error("missing or ambiguous procedure identity")
        link = urlsplit(next(iter(links)))
        if link.scheme != "https" or link.netloc != HOST or link.query or link.fragment or not _PROCEDURE.fullmatch(link.path):
            raise _error("unknown procedure URL")
        if link.path in identities:
            raise _error("repeated procedure identity")
        identities.add(link.path)
        statuses = card.select('[class*="competition-status-text-"]')
        if len(statuses) != 1 or "competition-status-text-4" not in statuses[0].get("class", []) or statuses[0].get_text(" ", strip=True) != _ACTIVE_STATUS:
            raise _error("procedure status contradicts filter")
        # Catalogue shows procedures, sometimes only previews of their lots.
        counts = card.select("div.right-align > div")
        numbers = [match for node in counts if (match := re.fullmatch(r"(\d+)\s+лот(?:а|ов)?\s+на сумму", node.get_text(" ", strip=True)))]
        if len(numbers) != 1 or int(numbers[0].group(1)) < 1:
            raise _error("procedure lot count missing")
        count = int(numbers[0].group(1))
        previews: dict[int, str] = {}
        for node in card.select("p.light"):
            match = re.match(r"^Лот\s+(\d+)\s*:", node.get_text(" ", strip=True))
            if match:
                span = node.select_one("span.normal")
                number = int(match.group(1))
                if span is None or number in previews:
                    raise _error("ambiguous lot preview")
                previews[number] = span.get_text(" ", strip=True)
        if len(previews) > count:
            raise _error("preview count contradicts aggregate")
        start = _date(card, "ti-applications-start", "Начало приема заявок")
        end = _date(card, "ti-applications-end", "Окончание приема заявок")
        if start is not None and end is not None and end < start:
            raise _error("application dates contradict each other")
        observations.append(ProcedureObservation(
            link.path, count, start, end,
            tuple(classify_etp_category(value) for value in previews.values()),
        ))

    pagers = soup.select("ul.pagination")
    if len(pagers) != 1:
        raise _error("native pager missing or ambiguous")
    pager = pagers[0]
    active = pager.select("li.active")
    if len(active) != 1 or active[0].get_text(" ", strip=True) != str(page):
        raise _error("wrong active pager page")
    next_nodes = [li for li in pager.select("li") if li.get_text(" ", strip=True) == "»"]
    if len(next_nodes) != 1:
        raise _error("next control missing or ambiguous")
    next_node = next_nodes[0]
    following = next_node.select("a[rel~=next][href]")
    numbered: list[int] = []
    for anchor in pager.select("li a"):
        label = anchor.get_text(" ", strip=True)
        if not label.isdigit():
            continue
        number = int(label)
        if number in numbered or number < 1:
            raise _error("duplicate or invalid numbered pager link")
        numbered.append(number)
        if number != page and not _filtered_page(urljoin(url, str(anchor.get("href", ""))), number):
            raise _error("numbered pager link contradicts active filter")
    if following:
        if len(following) != 1 or "disabled" in next_node.get("class", []) or page + 1 not in numbered:
            raise _error("contradictory next control")
        if not _filtered_page(urljoin(url, str(following[0].get("href", ""))), page + 1):
            raise _error("next link loses active filter")
        return CataloguePage(tuple(observations), page, page + 1, False)
    if ("disabled" not in next_node.get("class", []) or next_node.select("a[href]")
            or not numbered or max(numbered) != page):
        raise _error("terminal control not proven")
    return CataloguePage(tuple(observations), page, None, True)


def _procedure_labels(main: Tag) -> dict[str, Tag]:
    fields: dict[str, Tag] = {}
    relevant = {"Номер торгов", "Статус торгов", "Начало приема заявок",
                "Окончание приема заявок", "Дата проведения торгов"}
    for row in main.select(".row.table_row"):
        children = row.find_all("div", recursive=False)
        if len(children) != 2:
            continue
        label = children[0].get_text(" ", strip=True)
        if label not in relevant:
            continue
        if label in fields:
            raise _error("duplicate procedure field")
        fields[label] = children[1]
    return fields


def parse_single_auction_procedure(
    html: str | bytes, *, url: str, expected: ProcedureObservation,
) -> NormalizedLot:
    """Normalize the specifically evidenced single-lot open auction only.

    The procedure tab enumerates an independently identified lot; the separate
    individual lot card has not yet been observed. Never infer prices or dates
    from another procedure, nor use the public offer deadline as an auction.
    """
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != HOST or parts.path != expected.identity
            or parts.query or parts.fragment or expected.lot_count != 1
            or not re.fullmatch(r"/oaof/[0-9]+", parts.path)):
        raise _error("single open auction procedure contract unverified")
    procedure = parts.path.rsplit("/", 1)[-1]
    soup = BeautifulSoup(html, "html.parser")
    main = soup.select("#main-info")
    lots_tab = soup.select("ul.tabs a[href='#lots']")
    lots = soup.select("#lots")
    if len(main) != 1 or len(lots) != 1 or len(lots_tab) != 1:
        raise _error("procedure information or lot tab missing")
    if not re.fullmatch(r"Лоты\s*\(1\)", lots_tab[0].get_text(" ", strip=True)):
        raise _error("single lot tab count not confirmed")
    fields = _procedure_labels(main[0])
    if len(fields) != 5:
        raise _error("exact auction schedule fields missing")
    number = fields["Номер торгов"].get_text(" ", strip=True)
    pattern = rf"{re.escape(procedure)}[–-]ОАОФ\s*\(Открытый аукцион с открытой формой представления предложений о цене\)"
    if not re.fullmatch(pattern, number):
        raise _error("procedure number or auction form differs from URL")
    status = fields["Статус торгов"].select("span.competition-status-text-4")
    if len(status) != 1 or status[0].get_text(" ", strip=True).casefold() != _ACTIVE_STATUS.casefold():
        raise _error("procedure is not in active bid submission")
    try:
        start, deadline, auction = (
            datetime.strptime(fields[label].get_text(" ", strip=True), "%d.%m.%Y %H:%M:%S")
            for label in ("Начало приема заявок", "Окончание приема заявок", "Дата проведения торгов")
        )
    except ValueError as exc:
        raise _error("invalid procedure date") from exc
    if not start <= deadline <= auction:
        raise _error("procedure schedule contradicts itself")
    if expected.application_start != start or expected.application_end != deadline:
        raise _error("procedure schedule differs from catalogue observation")

    cards = lots[0].select("a.block-lot")
    # html.parser retains the native outer anchor, despite the nested link.
    cards = [card for card in cards if card.select_one("div.row")]
    if len(cards) != 1:
        raise _error("one isolated lot row not proven")
    card = cards[0]
    anchors = [a for a in card.select("a[href]") if "/lots/" in str(a.get("href", ""))]
    if len(anchors) != 1:
        raise _error("one exact lot link not proven")
    lot_url = urljoin(url, str(anchors[0].get("href", "")))
    lot_parts = urlsplit(lot_url)
    match = re.fullmatch(re.escape(parts.path) + r"/lots/([0-9]+)", lot_parts.path)
    if (lot_parts.scheme != "https" or lot_parts.netloc != HOST or lot_parts.query
            or lot_parts.fragment or not match):
        raise _error("lot URL belongs to another procedure")
    title = anchors[0].get_text(" ", strip=True)
    if not title or title.endswith(("...", "…")):
        raise _error("lot description missing or truncated")
    lot_info = card.select("div.light.grey-text.p5")
    number_fields = [node for node in lot_info if node.get_text(" ", strip=True).startswith("Номер лота:")]
    status_fields = [node for node in lot_info if node.get_text(" ", strip=True).startswith("Статус лота:")]
    if len(number_fields) != 1 or not re.fullmatch(r"Номер лота:\s*1", number_fields[0].get_text(" ", strip=True)):
        raise _error("single lot number not verified")
    if (len(status_fields) != 1 or not status_fields[0].select_one(".lot-status-3")
            or status_fields[0].get_text(" ", strip=True) != "Статус лота: " + _ACTIVE_STATUS):
        raise _error("lot status differs from active procedure")
    prices = card.select(".fs36.light")
    if len(prices) != 1 or not prices[0].select_one(".mdi-currency-rub"):
        raise _error("individual displayed ruble amount not verified")
    amount = re.sub(r"\s+", "", prices[0].get_text(" ", strip=True))
    if not re.fullmatch(r"[0-9]+\.[0-9]{2}", amount) or not 0 < float(amount) < 1e15:
        raise _error("individual displayed amount invalid")

    from bankrotai.extractors import extract_cadastral_numbers
    from bankrotai.services.lot_location_documents import asset_address

    cadastres = extract_cadastral_numbers(title)
    category = classify_etp_category(title)
    if category == "other":
        raise _error("individual lot category unresolved")
    return NormalizedLot(
        external_id=f"{SOURCE}:oaof-{procedure}-{match.group(1)}",
        source="electro-torgi", source_system=SOURCE, title=title[:500],
        description=title[:5000], category=category, region_slug=None, region_name=None,
        address=asset_address(title), cadastral_number=cadastres[0] if len(cadastres) == 1 else None,
        vin=None, area=None, start_price=None, current_price=float(amount),
        auction_status="active", lot_url=lot_url, source_url=url, detail_level="list",
        raw_data={
            "procedure_number": procedure, "lot_number": "1", "individual_lot_identity_verified": True,
            "individual_lot_page_verified": False, "displayed_ruble_amount": float(amount),
            "complete_source_inventory": False, "safe_for_archival": False, "reconcile_missing": False,
        },
        platform_name="Электро-торги", platform_code="electrotorgi",
        procedure_number=procedure, application_start_at=start, application_deadline=deadline,
        auction_at=auction, auction_timezone="Europe/Moscow",
        auction_type="Открытый аукцион с открытой формой представления предложений о цене",
    )


def probe_public_catalogue(*, timeout_seconds: float = 5.0) -> dict[str, object]:
    """One ordinary public GET; no challenge solving, retries, or persistence."""
    from bankrotai.services.source_resilience import classify_source_error

    try:
        response = requests.get(LISTING_URL, timeout=timeout_seconds, allow_redirects=False,
                                headers={"User-Agent": "BankrotAI-source-health/1.0"})
        if response.status_code != 200:
            raise RuntimeError(f"{SOURCE}: HTTP {response.status_code} from public GET")
        parsed = parse_catalogue_page(response.content, url=response.url, page=1)
        return {
            "success": True, "source_system": SOURCE, "http_status": 200,
            "catalogue_procedures": len(parsed.procedures),
            "reported_lots_on_page": sum(row.lot_count for row in parsed.procedures),
            "next_page": parsed.next_page, "terminal_page_proven": parsed.terminal_proven,
            "verified_details": 0, "ingestion_enabled": False,
            "complete_source_inventory": False, "safe_for_archival": False,
        }
    except Exception as exc:
        failure = classify_source_error(exc)
        return {"success": False, "source_system": SOURCE,
                "error": str(exc), "classification": failure.to_dict()}
