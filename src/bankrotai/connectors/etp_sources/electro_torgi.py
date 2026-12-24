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
_PROCEDURE = re.compile(r"/(?:oaof|otpp)/[0-9]+")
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
