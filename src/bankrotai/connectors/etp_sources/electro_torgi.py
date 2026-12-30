"""Electro-torgi public procedure catalogue evidence (not a lot ingestion adapter).

Based on the historical public DOM capture and the operator's 24 December
2026 status=4 snapshot. Procedure URLs and aggregate prices are not per-lot
detail evidence. Do not enable persistence until the exact lot-detail
contract and live access are established.
"""
from __future__ import annotations

import re
from html import unescape
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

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


@dataclass(frozen=True)
class ProcedureLot:
    url: str
    number: str
    native_id: str
    title: str
    displayed_price: float


@dataclass(frozen=True)
class ProcedureDetail:
    url: str
    procedure: str
    route: str
    form: str
    application_start: datetime
    application_end: datetime
    auction: datetime | None
    lots: tuple[ProcedureLot, ...]


_FORMS = {
    "oaof": ("ОАОФ", "Открытый аукцион с открытой формой представления предложений о цене", "auction"),
    "otpp": ("ОТПП", "Открытые торги посредством публичного предложения", "public_offer"),
    "ztpp": ("ЗТПП", "Закрытые торги посредством публичного предложения", "public_offer"),
    # Route/number and exact form labels observed in the selected catalogue.
    # Detail must independently repeat them and prove a named auction date.
    "oacf": ("ОАЗФ", "Открытый аукцион с закрытой формой представления предложений о цене", "sealed_bids"),
    "ocof": ("ОКОФ", "Открытый конкурс с открытой формой представления предложений о цене", "competition"),
}
_DATE_LABELS = {"Начало приема заявок", "Окончание приема заявок", "Дата проведения торгов"}


def _labels(main: Tag, relevant: set[str]) -> dict[str, Tag]:
    fields: dict[str, Tag] = {}
    for row in main.select(".row.table_row"):
        children = row.find_all("div", recursive=False)
        if len(children) != 2:
            continue
        label = children[0].get_text(" ", strip=True)
        if label not in relevant:
            continue
        if label in fields:
            raise _error("duplicate labelled field")
        fields[label] = children[1]
    return fields


def _schedule(fields: dict[str, Tag], form: str) -> tuple[datetime, datetime, datetime | None]:
    try:
        start = datetime.strptime(fields["Начало приема заявок"].get_text(" ", strip=True), "%d.%m.%Y %H:%M:%S")
        end = datetime.strptime(fields["Окончание приема заявок"].get_text(" ", strip=True), "%d.%m.%Y %H:%M:%S")
        auction_node = fields.get("Дата проведения торгов")
        if form == "public_offer":
            if auction_node is not None:
                raise _error("public offer has unexpected auction date")
            auction = None
        else:
            if auction_node is None:
                raise _error("auction date missing")
            auction = datetime.strptime(auction_node.get_text(" ", strip=True), "%d.%m.%Y %H:%M:%S")
    except (ValueError, KeyError) as exc:
        raise _error("exact labelled schedule missing or invalid") from exc
    if start > end or (auction is not None and end > auction):
        raise _error("schedule contradicts itself")
    return start, end, auction


def _amount(value: str) -> float:
    compact = re.sub(r"\s+", "", value).removesuffix("руб.")
    if not re.fullmatch(r"[0-9]+\.[0-9]{2}", compact) or not 0 < float(compact) < 1e15:
        raise _error("labelled ruble amount invalid")
    return float(compact)


def parse_procedure(
    html: str | bytes, *, url: str, expected: ProcedureObservation | None = None,
    active_only: bool = False,
) -> ProcedureDetail:
    """Prove the procedure form, exact schedule, declared count and each lot URL."""
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != HOST or (expected is not None and parts.path != expected.identity)
            or parts.query or parts.fragment or not _PROCEDURE.fullmatch(parts.path)):
        raise _error("procedure URL not confirmed")
    route, procedure = parts.path.strip("/").split("/")
    form_info = _FORMS.get(route)
    if form_info is None:
        raise _error("procedure form detail contract unverified")
    abbreviation, description, form = form_info
    soup = BeautifulSoup(html, "html.parser")
    canonical = soup.select("link[rel~=canonical][href]")
    if len(canonical) != 1 or urljoin(url, str(canonical[0].get("href", ""))) != url:
        raise _error("procedure canonical URL not confirmed")
    main = soup.select("#main-info")
    lots_tab = [a for a in soup.select("ul.tabs a[href]") if a.get("href") in ("#lots", url + "#lots")]
    lots = soup.select("#lots")
    if len(main) != 1 or len(lots) != 1 or len(lots_tab) != 1:
        raise _error("procedure information or lot tab missing")
    declared = re.fullmatch(r"Лоты\s*\(([1-9][0-9]*)\)", lots_tab[0].get_text(" ", strip=True))
    if declared is None:
        raise _error("declared lot count missing")
    lot_count = int(declared.group(1))
    if expected is not None and lot_count != expected.lot_count:
        raise _error("declared lot count differs from catalogue")
    fields = _labels(main[0], _DATE_LABELS | {"Номер торгов", "Статус торгов"})
    number_node = fields.get("Номер торгов")
    status_node = fields.get("Статус торгов")
    if number_node is None or status_node is None:
        raise _error("procedure identity or status missing")
    pattern = rf"{re.escape(procedure)}[–-]{abbreviation}\s*\({re.escape(description)}\)"
    if not re.fullmatch(pattern, number_node.get_text(" ", strip=True)):
        raise _error("procedure number or auction form differs from URL")
    status = status_node.select("span.competition-status-text-4")
    if len(status) != 1 or status[0].get_text(" ", strip=True).casefold() != _ACTIVE_STATUS.casefold():
        raise _error("procedure is not in active bid submission")
    start, deadline, auction = _schedule(fields, form)
    if expected is not None and (expected.application_start != start or expected.application_end != deadline):
        raise _error("procedure schedule differs from catalogue observation")
    cards = [card for card in lots[0].select("a.block-lot") if card.select_one("div.row")]
    # Chrome repairs nested links by splitting the outer anchor around the row.
    cards.extend(lots[0].select(":scope > a.block-lot + div.row"))
    if len(cards) != lot_count:
        raise _error("individual lot row count differs from procedure")
    result: list[ProcedureLot] = []
    identities: set[str] = set()
    numbers: set[str] = set()
    for card in cards:
        anchors = [a for a in card.select("a[href]") if "/lots/" in str(a.get("href", ""))]
        if len(anchors) != 1:
            raise _error("one exact lot link not proven")
        lot_url = urljoin(url, str(anchors[0].get("href", "")))
        lot_parts = urlsplit(lot_url)
        match = re.fullmatch(re.escape(parts.path) + r"/lots/([0-9]+)", lot_parts.path)
        if (lot_parts.scheme != "https" or lot_parts.netloc != HOST or lot_parts.query
                or lot_parts.fragment or not match):
            raise _error("lot URL belongs to another procedure")
        title = unescape(anchors[0].get_text(" ", strip=True))
        if not title:
            raise _error("lot description missing")
        lot_info = card.select("div.light.grey-text.p5")
        number_fields = [node for node in lot_info if node.get_text(" ", strip=True).startswith("Номер лота:")]
        status_fields = [node for node in lot_info if node.get_text(" ", strip=True).startswith("Статус лота:")]
        number = re.fullmatch(r"Номер лота:\s*([1-9][0-9]*)", number_fields[0].get_text(" ", strip=True)) if len(number_fields) == 1 else None
        if number is None or number.group(1) in numbers or match.group(1) in identities:
            raise _error("lot identity or number not unique")
        if (active_only and len(status_fields) == 1
                and status_fields[0].select_one(".lot-status-4")
                and status_fields[0].get_text(" ", strip=True) == "Статус лота: Торги завершены"):
            identities.add(match.group(1))
            numbers.add(number.group(1))
            continue
        if (len(status_fields) != 1 or not status_fields[0].select_one(".lot-status-3")
                or status_fields[0].get_text(" ", strip=True) != "Статус лота: " + _ACTIVE_STATUS):
            raise _error("lot status differs from active procedure")
        prices = card.select(".fs36.light")
        if len(prices) != 1 or not prices[0].select_one(".mdi-currency-rub"):
            raise _error("individual displayed ruble amount not verified")
        result.append(ProcedureLot(
            lot_url, number.group(1), match.group(1), title, _amount(prices[0].get_text(" ", strip=True)),
        ))
        identities.add(match.group(1))
        numbers.add(number.group(1))
    return ProcedureDetail(url, procedure, route, form, start, deadline, auction, tuple(result))


def _property_category(title: str, structured: str, category: str, cadastres: list[str]) -> str:
    # Parent and individual titles have already been matched by parse_individual_lot.
    if structured == "land" and category == "real_estate" and re.match(r"земельный участок\b", title, re.I):
        return category
    if (structured == "real_estate" and category == "land"
            and re.search(r"(?im)^(?:дом|здание)\b", title) and len(cadastres) >= 2):
        return category
    if (structured == "vehicle" and category in {"land", "real_estate"} and cadastres
            and re.match(r"(?:земельный участок|гараж)\b", title, re.I)
            and re.search(r"площад\w*:?\s*[0-9.,]+\s*кв\.?\s*м", title, re.I)
            and not re.search(r"\bVIN\b|транспортное средство|автомобил", title, re.I)):
        return category
    return structured


def _normalize(
    procedure: ProcedureDetail, lot: ProcedureLot, title: str,
    *, initial_price: float | None = None, property_type: str | None = None,
    individual_verified: bool = False,
) -> NormalizedLot:
    from bankrotai.connectors.etp_sources.electro_address import electro_address
    from bankrotai.extractors import extract_cadastral_numbers
    from bankrotai.services.lot_location_documents import asset_address

    # This paired registry label is present even for full ownership.
    original_title = title
    title = re.sub(r"(?i)вид права,\s*доля в праве:\s*собственность(?=,|\.?$)",
                   "вид права: собственность", title)
    address_text = re.sub(
        r"(?i)(?:^|(?<=[.,;]))\s*(?:место\s+нахождения|адрес(?:\s*\(место(?:нахождение|положение)\))?)\s*:",
        " Адрес объекта:", title,
    )
    address_text = re.sub(r"(?i),\s*по\s+адресу:", ", Адрес объекта:", address_text)
    address_text = re.sub(r"(?i),\s*местоположение:(?!\s*местоположение установлено)",
                          ", Адрес объекта:", address_text)
    fallback_title = title
    if re.match(r"(?:нежилое|жилое)\s+помещение\b", title, re.I):
        fallback_title = re.split(
            r"\s+и\s+\d+\s*/\s*\d+\s+доли\s+на\s+земельный\s+участок\b",
            title, maxsplit=1, flags=re.I,
        )[0]
        if fallback_title != title:
            fallback_title = re.sub(r"\bпроезд\.\s+", "проезд ", fallback_title, flags=re.I)
            address_text = fallback_title
    cadastres = extract_cadastral_numbers(title)
    category = classify_etp_category(title)
    if property_type is not None:
        structured = _property_category(title, classify_etp_category(property_type), category, list(cadastres))
        if (structured == "real_estate" and category in {"land", "other"}
                and re.search(r"(?i)\b(?:садовый дом|жилой дом|здание|строение)\b", title)):
            category = structured
        if structured != "other" and category != structured:
            raise _error("individual structured type contradicts asset description")
    if category == "other":
        raise _error("individual lot category unresolved")
    area_match = re.search(r"площад(?:ь|ью)\s*:?\s*(\d+(?:[,.]\d+)?)\s*(?:кв\.?\s*м|м[²2])", title, re.I)
    area = float(area_match.group(1).replace(",", ".")) if area_match else None
    return NormalizedLot(
        external_id=f"{SOURCE}:{procedure.route}-{procedure.procedure}-{lot.native_id}",
        source="electro-torgi", source_system=SOURCE, title=title[:500],
        description=title[:5000], category=category, region_slug=None, region_name=None,
        address=asset_address(address_text) or (electro_address(fallback_title) if category in {"land", "real_estate"} else None),
        cadastral_number=cadastres[0] if len(cadastres) == 1 else None,
        vin=None, area=area, start_price=initial_price, current_price=lot.displayed_price,
        auction_status="active", lot_url=lot.url, source_url=lot.url if individual_verified else procedure.url,
        detail_level="detail" if individual_verified else "list",
        raw_data={
            "cadastral_numbers": list(cadastres),
            **({"source_title": original_title} if original_title != title else {}),
            "procedure_number": procedure.procedure, "lot_number": lot.number,
            "individual_lot_identity_verified": True,
            "individual_lot_page_verified": individual_verified,
            "displayed_ruble_amount": lot.displayed_price, "source_property_type": property_type,
            "complete_source_inventory": False, "safe_for_archival": False, "reconcile_missing": False,
        },
        platform_name="Электро-торги", platform_code="electrotorgi",
        procedure_number=procedure.procedure, application_start_at=procedure.application_start,
        application_deadline=procedure.application_end, auction_at=procedure.auction,
        auction_timezone="Europe/Moscow", auction_type=procedure.form,
    )


def parse_single_auction_procedure(
    html: str | bytes, *, url: str, expected: ProcedureObservation,
) -> NormalizedLot:
    """Compatibility audit: procedure observation only, never individual proof."""
    if expected.lot_count != 1 or not expected.identity.startswith("/oaof/"):
        raise _error("single open auction procedure contract unverified")
    procedure = parse_procedure(html, url=url, expected=expected)
    lot = procedure.lots[0]
    return _normalize(procedure, lot, lot.title)


def _period_prices(soup: BeautifulSoup, lot: NormalizedLot, now: datetime) -> None:
    lot.next_price_reduction_at = lot.next_interval_price = None
    lot.raw_data.pop("price_period", None)
    tables = soup.select("#steps table")
    if not tables:
        lot.current_price = None
        return
    rows = tables[0].select("tr")
    if len(tables) != 1 or len(rows) < 2 or [
        x.get_text(" ", strip=True) for x in rows[0].select("th,td")
    ][:4] != ["№", "Начало периода", "Окончание периода", "Цена на периоде, руб."]:
        raise _error("unexpected price schedule")
    periods = []
    previous_end = None
    for index, row in enumerate(rows[1:], 1):
        values = [x.get_text(" ", strip=True) for x in row.select("td")]
        if len(values) < 4 or values[0] != str(index):
            raise _error("invalid price period row")
        try:
            start, end = [datetime.strptime(x, "%d.%m.%Y %H:%M:%S") for x in values[1:3]]
        except ValueError as exc:
            raise _error("invalid price period date") from exc
        price = _amount(values[3])
        if start >= end or (previous_end and start < previous_end) or not 0 < price <= (lot.start_price or 0):
            raise _error("contradictory price period")
        previous_end = end
        periods.append((start, end, price))
    lot.public_offer_schedule = [
        {"starts_at": start.isoformat(), "ends_at": end.isoformat(), "price": price,
         "source_currency": "RUB", "source_timezone": "Europe/Moscow"}
        for start, end, price in periods
    ]
    lot.current_price = None
    for i, (start, end, price) in enumerate(periods):
        if start <= now < end:
            lot.current_price = price
            lot.raw_data["price_period"] = i + 1
            if i + 1 < len(periods):
                lot.next_price_reduction_at, _, lot.next_interval_price = periods[i + 1]
            break


def parse_individual_lot(
    html: str | bytes, *, url: str, procedure: ProcedureDetail,
) -> NormalizedLot:
    """Prove the exact individual detail card with explicit identity and labels.

    OAOF individual layout is observed. Public offer procedures are observed;
    an individual public-offer card must independently match this contract.
    """
    matches = [lot for lot in procedure.lots if lot.url == url]
    form_info = _FORMS.get(procedure.route)
    if len(matches) != 1 or form_info is None or procedure.form != form_info[2]:
        raise _error("individual URL or auction detail form unverified")
    lot = matches[0]
    abbreviation = form_info[0]
    soup = BeautifulSoup(html, "html.parser")
    canonical = soup.select("link[rel~=canonical][href]")
    if len(canonical) != 1 or urljoin(url, str(canonical[0].get("href", ""))) != url:
        raise _error("individual canonical URL not confirmed")
    headers = [span for span in soup.select("span.black-text")
               if re.fullmatch(rf"Лот №\s*{lot.number}\s*\(торги №\s*{procedure.procedure}[–-]{abbreviation}\)",
                               span.get_text(" ", strip=True))]
    if len(headers) != 1:
        raise _error("individual breadcrumb does not confirm lot and procedure number")
    backlinks = headers[0].select("a.backlink[href]")
    if len(backlinks) != 1 or urljoin(url, str(backlinks[0].get("href", ""))) != procedure.url:
        raise _error("individual breadcrumb links another procedure")
    content = soup.select(".tab-cnt.white.p20")
    if len(content) != 1:
        raise _error("individual detail container missing")
    root = content[0]
    asset_label = "Сведения об имуществе и порядок ознакомления с имуществом"
    fields = _labels(root, _DATE_LABELS | {
        asset_label,
        "Статус торгов по лоту", "Наименование лота", "Тип имущества",
        "Начальная цена продажи имущества",
    })
    status = fields.get("Статус торгов по лоту")
    if status is None or not status.select_one(".lot-status-text-3") or status.get_text(" ", strip=True).casefold() != _ACTIVE_STATUS.casefold():
        raise _error("individual active lot status not proven")
    dates = _schedule(fields, procedure.form)
    if dates != (procedure.application_start, procedure.application_end, procedure.auction):
        raise _error("individual schedule differs from exact procedure")
    title_field = fields.get("Наименование лота")
    type_field = fields.get("Тип имущества")
    initial_field = fields.get("Начальная цена продажи имущества")
    if title_field is None or type_field is None or initial_field is None:
        raise _error("individual name, type or initial price missing")
    title = unescape(title_field.get_text(" ", strip=True))
    property_type = type_field.get_text(" ", strip=True)
    if not title or not property_type or (lot.title != title and
            not (lot.title.endswith(("...", "…")) and title.startswith(lot.title.rstrip(".…")))):
        raise _error("individual name differs from procedure lot")
    if not initial_field.get_text(" ", strip=True).endswith("руб."):
        raise _error("individual initial price currency missing")
    initial = _amount(initial_field.get_text(" ", strip=True))
    displayed = root.select("div.right-align > .fs36.light")
    if len(displayed) != 1 or not displayed[0].select_one(".mdi-currency-rub"):
        raise _error("individual ruble price display not proven")
    parent = displayed[0].parent
    if not isinstance(parent, Tag):
        raise _error("individual price label missing")
    label = parent.select_one("small.grey-text")
    if label is None or label.get_text(" ", strip=True) != "Начальная цена продажи":
        raise _error("individual price display not labelled as initial price")
    if initial != _amount(displayed[0].get_text(" ", strip=True)) or initial != lot.displayed_price:
        raise _error("individual price sources contradict each other")
    original_type = property_type
    details = fields.get(asset_label)
    if details and re.fullmatch(r"(?:Лот\s*№\s*\d+\s*)?[«\"]?Сооружение[»\"]?\.?", title, re.I):
        from bankrotai.extractors import extract_cadastral_numbers

        description = details.get_text(" ", strip=True)
        if (re.match(r"Сооружение\b", description, re.I)
                and re.search(r"протяженностью\s+\d+\s*м\b", description, re.I)
                and re.search(r"адрес\s*\(местоположение\):", description, re.I)
                and len(extract_cadastral_numbers(description)) == 1):
            title = description
            property_type = "Недвижимое имущество"
    result = _normalize(procedure, lot, title, initial_price=initial,
                        property_type=property_type, individual_verified=True)
    if original_type != property_type:
        result.raw_data.update(source_title=lot.title, source_property_type=original_type)
    if procedure.form == "public_offer":
        from zoneinfo import ZoneInfo
        _period_prices(soup, result, datetime.now(ZoneInfo("Europe/Moscow")).replace(tzinfo=None))
    return result


def probe_public_catalogue(*, timeout_seconds: float = 5.0) -> dict[str, object]:
    """One authorized browser catalogue document after counted robots; no retries."""
    from bankrotai.services.source_resilience import classify_source_error

    try:
        from bankrotai.services.electro_torgi_access import require_probe_access
        from bankrotai.connectors.etp_sources.electro_torgi_browser import ElectroBrowserTransport

        require_probe_access()
        with ElectroBrowserTransport(timeout=timeout_seconds) as transport:
            response = transport.read(LISTING_URL)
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
        classification = classify_source_error(exc)
        return {"success": False, "source_system": SOURCE,
                "error": str(exc), "classification": classification.to_dict()}
