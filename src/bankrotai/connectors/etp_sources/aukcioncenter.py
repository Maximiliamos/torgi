"""AukcionCenter source-specific lot isolation and detail parsing.

The public register is procedure-oriented: one row can contain several lots from
unrelated asset classes.  This module therefore never treats purchase/general
id as a lot id and never accepts procedure-level money as a per-lot price.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from typing import Protocol
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, Tag

from bankrotai.connectors.etp_sources.application_timing_columns import catalogue_application_clocks
from bankrotai.domain import NormalizedLot


BASE_URL = "https://aukcioncenter.ru"
LISTING_URL = BASE_URL + "/etp/trade/list.html"
ACTIVE_FILTERS: dict[str, str] = {
    "arbitrationManagerTitle": "",
    "debtorTitle": "",
    "eventSubmit_doList": "",
    "number": "",
    "organizerTitle": "",
    "processStatus": "BID_SUBMISSION",
    "subject": "",
}


class ProfileLike(Protocol):
    source_id: str
    platform_name: str
    platform_code: str


@dataclass(frozen=True, slots=True)
class ProcedureObservation:
    trade_number: str
    provider_id: str | None
    lot_numbers: tuple[int, ...]
    property_lot_numbers: tuple[int, ...]
    source_status: str | None
    application_start_at: datetime | None
    application_deadline: datetime | None
    mixed_property_classes: bool


_TRADE_RE = re.compile(r"\b(?P<trade>\d{3,9}-(?:ОАОФ|ОТПП|ЗТПП|ОКОФ|ОКЗФ|ОАЗФ))\b", re.I)
_LOT_RE = re.compile(r"Лот\s*№\s*(?P<lot>\d{1,5})\s*[:.\-]?\s*", re.I)
_GENERAL_PATH_RE = re.compile(r"/(?:etp/)?trade/view/purchase/general\.html$", re.I)
_INNER_LOTS_PATH = "/etp/trade/inner-view-lots.html"
_INNER_LOTS_PATH_RE = re.compile(r"/etp/trade/inner-view-lots\.html$", re.I)
_CADASTRAL_RE = re.compile(r"(?<!\d)(\d{2}:\d{1,3}(?::\d{1,9}){2,4})(?!\d)")
_AREA_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:кв\.?\s*м|м[²2])", re.I)
_AREA_EXPLICIT_RE = re.compile(
    r"(?:площад(?:ь|ью|и)?|S)\s*[:=]?\s*"
    r"(\d[\d\s\u00a0\u202f]*(?:[.,]\d+)?)"
    r"(?:\s*\+/-\s*\d[\d\s\u00a0\u202f]*(?:[.,]\d+)?)?\s*"
    r"(?:кв\.?\s*м|м[²2])",
    re.I,
)
_PROPERTY_RE = re.compile(
    r"недвижим|земельн|участок|квартир|комнат|помещен|здани|сооружен|"
    r"гараж|машино.?мест|жилой\s+дом|склад|кадастров",
    re.I,
)
_NON_PROPERTY_RE = re.compile(
    r"автомоб|транспортн\w*\s+средств|оборудован|право\s+требован|дебитор|"
    r"дол[яи]\s+в\s+уставн|акци[яи]|ценн\w*\s+бумаг|товарн\w*\s+знак",
    re.I,
)
_PURE_LEASE_RE = re.compile(r"\bправо\s+аренды\b", re.I)
_STATUS_MARKERS = (
    "идёт приём заявок",
    "идет прием заявок",
    "объявлены",
    "торги завершены",
    "торги отменены",
)
_INITIAL_PRICE_RE = re.compile(
    r"(?:начальн\w*\s+(?:продажн\w*\s+)?(?:цен\w*|стоимост\w*)"
    r"(?:\s+продаж\w*(?:\s+имущества)?\b)?|начальной\s+стоимостью)\s*[:\-–—]?\s*"
    r"(\d[\d\s\u00a0\u202f]{0,24}(?:[.,]\d{1,2})?)\s*(?:₽|руб(?:\.|лей)?)?",
    re.I,
)
_CURRENT_PRICE_RE = re.compile(
    r"текущ\w*\s+цен\w*\s*[:\-–—]?\s*"
    r"(\d[\d\s\u00a0\u202f]{0,24}(?:[.,]\d{1,2})?)\s*(?:₽|руб(?:\.|лей)?)?",
    re.I,
)
_ADDRESS_RE = re.compile(
    r"(?:адрес(?:\s*\(местонахождени[ея]\))?|местоположение)\s*[:;]?\s*"
    r"(.{8,350}?)(?=(?:\s+(?:кадастров|площад|право|начальн|текущ)\w*\b)|$)",
    re.I,
)


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def _decode_html(value: str | bytes) -> str:
    if isinstance(value, str):
        return value
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return value.decode("windows-1251", errors="replace")


def _area_values(value: str) -> list[float]:
    matches = _AREA_EXPLICIT_RE.findall(value)
    if not matches:
        matches = _AREA_RE.findall(value)
    output: list[float] = []
    for raw in matches:
        normalized = re.sub(r"[\s\u00a0\u202f]", "", raw).replace(",", ".")
        try:
            area = float(normalized)
        except ValueError:
            continue
        if area > 0:
            output.append(area)
    return output


def _parse_datetime(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%d.%m.%Y %H:%M")
    except ValueError:
        return None


def _money(match: re.Match[str] | None) -> float | None:
    if match is None:
        return None
    raw = re.sub(r"[\s\u00a0\u202f]", "", match.group(1)).replace(",", ".")
    try:
        amount = float(raw)
    except ValueError:
        return None
    return amount if 0 < amount < 1e15 else None


def _row_urls(row: Tag, listing_url: str = LISTING_URL) -> list[str]:
    urls = [urljoin(listing_url, str(node.get("href") or "")) for node in row.select("a[href]")]
    for node in [row, *row.select("[onclick]")]:
        for candidate in re.findall(r"['\"]([^'\"]+)['\"]", str(node.get("onclick") or "")):
            if candidate.startswith(("/", "https://")):
                urls.append(urljoin(listing_url, candidate))
    return urls


def _provider_identity(url: str) -> tuple[str, int | None] | None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "aukcioncenter.ru" or not _GENERAL_PATH_RE.fullmatch(parsed.path):
        return None
    query = parse_qs(parsed.query)
    provider_ids = query.get("id", [])
    if len(provider_ids) != 1 or not re.fullmatch(r"[1-9]\d{5,12}", provider_ids[0]):
        return None
    lot_values = query.get("lotNumber", [])
    lot_number: int | None = None
    if len(lot_values) == 1 and re.fullmatch(r"[1-9]\d{0,4}", lot_values[0]):
        lot_number = int(lot_values[0])
    return provider_ids[0], lot_number


def _asset_class(value: str) -> str:
    property_match = bool(_PROPERTY_RE.search(value))
    non_property_match = bool(_NON_PROPERTY_RE.search(value))
    # A property object can legitimately carry an ancillary land-lease right
    # (e.g. building + lease of the underlying parcel). Pure lease rights are
    # not ownership real estate and remain a separate class.
    pure_lease = bool(_PURE_LEASE_RE.search(value)) and not bool(
        re.search(r"здани|помещен|квартир|жилой\s+дом|гараж|сооружен", value, re.I)
    )
    if pure_lease:
        return "lease_right"
    if property_match and non_property_match:
        return "mixed"
    if property_match:
        if re.search(r"земельн|участок|кадастров", value, re.I) and not re.search(
            r"здани|помещен|квартир|жилой\s+дом|гараж|сооружен", value, re.I
        ):
            return "land"
        return "real_estate"
    if re.search(r"автомоб|транспорт|vin\b|прицеп|тепловоз", value, re.I):
        return "vehicle"
    if re.search(r"право\s+требован|дебитор", value, re.I):
        return "receivables"
    if re.search(r"дол[яи]\s+в\s+уставн|акци[яи]|ценн\w*\s+бумаг", value, re.I):
        return "equity"
    if re.search(r"оборудован|станок|линия\s+для|мебел|техник", value, re.I):
        return "equipment"
    if re.search(r"товарн\w*\s+знак|интеллектуальн", value, re.I):
        return "intangible"
    return "other"


def _source_status(text: str, *, active_filter: bool) -> tuple[str, str | None]:
    """Use only an explicit rendered lifecycle marker as status evidence.

    processStatus=BID_SUBMISSION is a catalogue-selection contract, not a
    trustworthy per-row lifecycle assertion: the provider can render explicit
    finished rows inside that result set.  Application dates are likewise not
    status evidence.
    """
    del active_filter  # retained in the call interface as provenance only
    lowered = text.lower()
    # The portal renders the pause modifier after its ordinary application
    # state. It must be read as one explicit state, not as an active prefix.
    paused = re.search(r"\bид[её]т\s+при[её]м\s+заявок\s*\(\s*приостановлены\s*\)", lowered)
    if paused:
        return "paused", paused.group()
    explicit = next((marker for marker in _STATUS_MARKERS if marker in lowered), None)
    if explicit:
        if explicit == "объявлены":
            return "scheduled", explicit
        if explicit in {"торги завершены", "торги отменены"}:
            return "closed", explicit
        return "active", explicit
    return "unknown", None


def _lifecycle_kind(raw_status: str | None) -> str:
    value = (raw_status or "").lower()
    if "приостановлены" in value:
        return "paused"
    if "отмен" in value:
        return "cancelled"
    if "заверш" in value or "окончен" in value:
        return "finished"
    if "приём заявок" in value or "прием заявок" in value or "bid_submission" in value.lower():
        return "active"
    if "объяв" in value:
        return "scheduled"
    return "unknown"


def _dates_from_row(row: Tag) -> tuple[datetime | None, datetime | None]:
    return catalogue_application_clocks(
        row, start_labels=frozenset({"начало приема заявок"}),
        end_labels=frozenset({"завершение приема заявок", "окончание приема заявок"}),
        parse_clock=lambda value: _parse_datetime(_clean(value)),
    )


def catalogue_params(page: int) -> dict[str, str]:
    """Verified active-register query; never reuse the mixed show=current view."""
    if page < 1:
        raise ValueError("aukcioncenter_invalid_page")
    result = dict(ACTIVE_FILTERS)
    result["page"] = str(page)
    return result


def catalogue_url(page: int) -> str:
    return LISTING_URL + "?" + urlencode(catalogue_params(page))


def status_filter_options(html: str | bytes) -> dict[str, str]:
    """Return provider-declared processStatus option labels and safe values."""
    soup = BeautifulSoup(_decode_html(html), "html.parser")
    result: dict[str, str] = {}
    for option in soup.select("select[name=processStatus] option[value]"):
        label = _clean(option.get_text(" ", strip=True)).lower()
        value = str(option.get("value") or "").strip()
        if (
            label
            and value
            and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value)
        ):
            result[label] = value
    return result


def declared_pages(html: str | bytes) -> tuple[int, ...]:
    soup = BeautifulSoup(_decode_html(html), "html.parser")
    pages: set[int] = set()
    for anchor in soup.select("a[href]"):
        query = parse_qs(urlparse(urljoin(LISTING_URL, str(anchor.get("href") or ""))).query)
        for raw in query.get("page", []):
            if raw.isdigit() and int(raw) >= 1:
                pages.add(int(raw))
    return tuple(sorted(pages))


def has_next_page(html: str | bytes, page: int) -> bool:
    return page + 1 in declared_pages(html)


def _matches_active_catalogue_url(url: str, page: int) -> bool:
    parsed = urlparse(urljoin(LISTING_URL, url))
    return (
        parsed.scheme == "https"
        and parsed.netloc == "aukcioncenter.ru"
        and parsed.path == "/etp/trade/list.html"
        and not parsed.fragment
        and parse_qs(parsed.query, keep_blank_values=True)
        == {key: [value] for key, value in catalogue_params(page).items()}
    )


def has_verified_terminal_pager(html: str | bytes, *, page: int, response_url: str) -> bool:
    """A positive source-specific terminal marker, not a short result page.

    The native active register renders a table cell labelled Страницы:
    with all earlier pages as same-filter links and the last page in strong.
    An observed overflow request retains that marker and explicitly shows
    no trades. This proves only the selected register's navigation boundary.
    """
    if page <= 1 or not _matches_active_catalogue_url(response_url, page):
        return False
    soup = BeautifulSoup(_decode_html(html), "html.parser")
    selectors = soup.select("#page form[action='/etp/trade/list.html'] select[name=processStatus]")
    if len(selectors) != 1:
        return False
    selected = selectors[0].select("option[selected]")
    if len(selected) != 1 or selected[0].get("value") != ACTIVE_FILTERS["processStatus"]:
        return False
    cells = []
    for cell in soup.select("#page table.data tr > td[colspan='5']"):
        table = cell.find_parent("table")
        if (isinstance(table, Tag) and "data" in table.get("class", [])
                and _clean(cell.get_text(" ", strip=True)).startswith("Страницы:")):
            cells.append(cell)
    if len(cells) != 1:
        return False
    cell = cells[0]
    direct = cell.find_all(recursive=False)
    if [node.name for node in direct] != ["a"] * (page - 1) + ["strong"]:
        return False
    expected_text = "Страницы: [ " + " | ".join(str(n) for n in range(1, page + 1)) + " ]"
    if _clean(cell.get_text(" ", strip=True)) != expected_text:
        return False
    for number, anchor in enumerate(direct[:-1], start=1):
        if (anchor.get_text(strip=True) != str(number)
                or not _matches_active_catalogue_url(str(anchor.get("href") or ""), number)):
            return False
    return direct[-1].get_text(strip=True) == str(page) and not any(
        number > page for number in declared_pages(html)
    )


def parse_procedure_observations(
    html: str | bytes, *, active_filter: bool = True,
) -> list[ProcedureObservation]:
    decoded = _decode_html(html)
    soup = BeautifulSoup(decoded, "html.parser")
    result: list[ProcedureObservation] = []
    for row in soup.select("tr"):
        row_text = _clean(row.get_text(" ", strip=True))
        trade = _TRADE_RE.search(row_text)
        if trade is None:
            continue
        urls = _row_urls(row)
        identities = [item for url in urls if (item := _provider_identity(url)) is not None]
        provider_ids = {provider_id for provider_id, _ in identities}
        provider_id = next(iter(provider_ids)) if len(provider_ids) == 1 else None
        markers = list(_LOT_RE.finditer(row_text))
        segments: list[tuple[int, str]] = []
        if markers:
            for index, marker in enumerate(markers):
                end = markers[index + 1].start() if index + 1 < len(markers) else len(row_text)
                segments.append((int(marker.group("lot")), _clean(row_text[marker.end():end])))
        else:
            url_lots = {lot for _, lot in identities if lot is not None}
            if len(url_lots) == 1:
                segments.append((next(iter(url_lots)), row_text))
        classes = {_asset_class(segment) for _, segment in segments}
        _, raw_status = _source_status(row_text, active_filter=active_filter)
        start_at, deadline = _dates_from_row(row)
        result.append(ProcedureObservation(
            trade_number=trade.group("trade").upper(),
            provider_id=provider_id,
            lot_numbers=tuple(lot for lot, _ in segments),
            property_lot_numbers=tuple(
                lot for lot, segment in segments
                if _asset_class(segment) in {"land", "real_estate"}
            ),
            source_status=raw_status,
            application_start_at=start_at,
            application_deadline=deadline,
            mixed_property_classes=(
                any(item in {"land", "real_estate"} for item in classes)
                and any(item not in {"land", "real_estate"} for item in classes)
            ),
        ))
    return result


def observation_digest(observations: list[ProcedureObservation]) -> str:
    stable = [
        {
            "trade": item.trade_number,
            "provider_id": item.provider_id,
            "lots": item.lot_numbers,
            "property_lots": item.property_lot_numbers,
            "status": item.source_status,
            "start": item.application_start_at.isoformat() if item.application_start_at else None,
            "deadline": item.application_deadline.isoformat() if item.application_deadline else None,
        }
        for item in observations
    ]
    return hashlib.sha256(
        json.dumps(stable, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def terminal_page_contract(
    last_html: str | bytes, overflow_html: str | bytes, *, last_page: int,
) -> tuple[bool, str]:
    """Prove terminal boundary without assuming that an out-of-range request is empty."""
    if last_page < 1:
        return False, "invalid_last_page"
    if any(page > last_page for page in declared_pages(last_html)):
        return False, "higher_page_advertised"
    last_rows = parse_procedure_observations(last_html)
    overflow_rows = parse_procedure_observations(overflow_html)
    if not overflow_rows:
        return True, "empty_after_declared_last"
    if last_rows and observation_digest(last_rows) == observation_digest(overflow_rows):
        return True, "overflow_clamped_to_declared_last"
    return False, "new_rows_after_declared_last"


def parse_listing(
    profile: ProfileLike, html: str | bytes, *, page: int = 1, active_filter: bool = True,
) -> list[NormalizedLot]:
    decoded = _decode_html(html)
    soup = BeautifulSoup(decoded, "html.parser")
    output: list[NormalizedLot] = []
    seen: set[str] = set()

    for row in soup.select("tr"):
        row_text = _clean(row.get_text(" ", strip=True))
        trade_match = _TRADE_RE.search(row_text)
        if not trade_match:
            continue
        identities = [
            identity
            for url in _row_urls(row)
            if (identity := _provider_identity(url)) is not None
        ]
        provider_ids = {provider_id for provider_id, _ in identities}
        if len(provider_ids) != 1:
            # No stable provider procedure id (or conflicting ids): fail closed.
            continue
        provider_id = next(iter(provider_ids))
        url_lot_numbers = {lot for _, lot in identities if lot is not None}

        parts = list(_LOT_RE.finditer(row_text))
        segments: list[tuple[int, str]] = []
        if parts:
            for index, marker in enumerate(parts):
                end = parts[index + 1].start() if index + 1 < len(parts) else len(row_text)
                segments.append((int(marker.group("lot")), _clean(row_text[marker.end():end])))
        elif len(url_lot_numbers) == 1:
            segments.append((next(iter(url_lot_numbers)), row_text))
        else:
            # A single-looking procedure is still not proof that its lot number
            # is 1. Do not invent individual identity.
            continue

        auction_status, raw_status = _source_status(row_text, active_filter=active_filter)
        application_start, application_deadline = _dates_from_row(row)
        for lot_number, segment in segments:
            asset_class = _asset_class(segment)
            external_id = f"{profile.source_id}:{provider_id}:{lot_number}"
            if external_id in seen:
                continue
            seen.add(external_id)
            cadastral_numbers = list(dict.fromkeys(_CADASTRAL_RE.findall(segment)))
            cadastral = _CADASTRAL_RE.search(segment)
            area_values = _area_values(segment)
            area = area_values[0] if area_values else None
            address_match = _ADDRESS_RE.search(segment)
            detail_url = browser_url(
                f"{profile.source_id}:{provider_id}:{lot_number}"
            )
            # A catalogue price is accepted only inside an explicit
            # "Лот №N" segment and only behind an initial-price label.  Generic
            # amounts, deposits, auction steps, nominal values and procedure
            # totals remain unusable.  Rows identified only by a lotNumber URL
            # keep price fail-closed because their prose can still describe the
            # whole procedure.
            listing_initial_price = (
                _money(_INITIAL_PRICE_RE.search(segment)) if parts else None
            )
            output.append(NormalizedLot(
                external_id=external_id,
                source="aukcioncenter",
                source_system=profile.source_id,
                title=segment[:500],
                description=segment[:5000],
                category=asset_class,
                region_slug=None,
                region_name=None,
                address=_clean(address_match.group(1)) if address_match else None,
                cadastral_number=cadastral.group(1) if cadastral else None,
                vin=None,
                area=area,
                start_price=listing_initial_price,
                current_price=None,
                auction_status=auction_status,
                lot_url=detail_url,
                source_url=detail_url,
                detail_level="search",
                raw_data={
                    "listing_page": page,
                    "procedure_provider_id": provider_id,
                    "trade_number": trade_match.group("trade").upper(),
                    "lot_number": lot_number,
                    "source_status_text": raw_status,
                    "source_lifecycle": _lifecycle_kind(raw_status),
                    "source_asset_class": asset_class,
                    "cadastral_numbers": cadastral_numbers,
                    "area_values": area_values,
                    "eligible_property": asset_class in {"land", "real_estate"},
                    "active_filter_verified": active_filter,
                    "individual_lot_identity_verified": True,
                    "listing_initial_price_verified": listing_initial_price is not None,
                    "listing_current_price_verified": False,
                    "complete_source_inventory": False,
                    "safe_for_archival": False,
                    "reconcile_missing": False,
                },
                platform_name=profile.platform_name,
                platform_code=profile.platform_code,
                procedure_number=trade_match.group("trade").upper(),
                application_start_at=application_start,
                application_deadline=application_deadline,
            ))
    return output


def _external_parts(external_id: str) -> tuple[str, int]:
    match = re.fullmatch(r"aukcioncenter\.ru:([1-9]\d{5,12}):([1-9]\d{0,4})", external_id)
    if not match:
        raise ValueError("aukcioncenter_invalid_lot_identity")
    return match.group(1), int(match.group(2))


def discover_trade_subroutes(
    html: str | bytes,
    *,
    base_url: str,
) -> list[dict[str, object]]:
    """Return only sanitized first-party trade-route structure.

    Values are deliberately omitted: this helper is for read-only contract
    discovery and cannot leak query ids, prices or participant data.
    """
    decoded = _decode_html(html)
    soup = BeautifulSoup(decoded, "html.parser")
    observed: dict[tuple[str, tuple[str, ...]], dict[str, object]] = {}

    def add(candidate: str, label: str = "") -> None:
        absolute = urljoin(base_url, candidate)
        parsed = urlparse(absolute)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "aukcioncenter.ru"
            or "/trade/" not in parsed.path
        ):
            return
        query_keys = tuple(sorted(parse_qs(parsed.query).keys()))
        key = (parsed.path, query_keys)
        observed.setdefault(key, {
            "path": parsed.path,
            "query_keys": list(query_keys),
            "label": _clean(label)[:80],
        })

    for node in soup.select("a[href], script[src]"):
        attr = "href" if node.has_attr("href") else "src"
        add(str(node.get(attr) or ""), node.get_text(" ", strip=True))

    route_literal = re.compile(
        r"""['\"]((?:https://aukcioncenter\.ru)?/(?:etp/)?trade/[^'\"\s<>]+)['\"]""",
        re.I,
    )
    for match in route_literal.finditer(decoded):
        add(match.group(1))

    return list(observed.values())


def browser_url(external_id: str) -> str:
    """Human-readable procedure page; never a source of per-lot price."""
    provider_id, lot_number = _external_parts(external_id)
    return (
        "https://aukcioncenter.ru/trade/view/purchase/general.html?"
        + urlencode({"id": provider_id, "lotNumber": lot_number})
    )




def lot_index_url(provider_id: str, *, page: int = 1) -> str:
    """Public first-party lot loader without selecting one lot."""
    if not re.fullmatch(r"[1-9]\d{5,12}", provider_id) or page < 1:
        raise ValueError("aukcioncenter_invalid_lot_index_identity")
    return (
        BASE_URL + _INNER_LOTS_PATH + "?"
        + urlencode({
            "perspective": "inline",
            "id": provider_id,
            "page": str(page),
            "lotNumber": "",
        })
    )


def discover_lot_numbers(html: str | bytes) -> tuple[int, ...]:
    decoded = _decode_html(html)
    soup = BeautifulSoup(decoded, "html.parser")
    text = _clean(soup.get_text(" ", strip=True))
    numbers = {int(match.group("lot")) for match in _LOT_RE.finditer(text)}
    for node in soup.select("[name*=lot i][value]"):
        raw = str(node.get("value") or "")
        if re.fullmatch(r"[1-9]\d{0,4}", raw):
            numbers.add(int(raw))
    for node in soup.select("a[href]"):
        query = parse_qs(urlparse(urljoin(BASE_URL, str(node.get("href") or ""))).query)
        for raw in query.get("lotNumber", []):
            if re.fullmatch(r"[1-9]\d{0,4}", raw):
                numbers.add(int(raw))
    return tuple(sorted(numbers))


def detail_request_url(external_id: str, *, page: int = 1) -> str:
    """First-party AJAX lot-loader contract from /etp/scripts/viewLots.js."""
    provider_id, lot_number = _external_parts(external_id)
    return (
        "https://aukcioncenter.ru" + _INNER_LOTS_PATH + "?"
        + urlencode({
            "perspective": "inline",
            "id": provider_id,
            "page": str(page),
            "lotNumber": str(lot_number),
        })
    )


def _lot_segment(text: str, lot_number: int, *, require_right_boundary: bool = False) -> str | None:
    matches = list(_LOT_RE.finditer(text))
    for index, marker in enumerate(matches):
        if int(marker.group("lot")) != lot_number:
            continue
        if require_right_boundary and index + 1 >= len(matches):
            return None
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        return _clean(text[marker.end():end])
    return None


def _isolated_lot_text(soup: BeautifulSoup, whole: str, lot_number: int) -> str | None:
    """Return only evidence structurally attributable to one explicit lot.

    The AJAX endpoint can render a page containing multiple lot blocks even
    when lotNumber is supplied.  Prefer a DOM container that contains exactly
    the requested lot marker and no sibling marker.  If the source provides
    one flat text stream, a segment is safe only when its right boundary is the
    next explicit lot marker; the final unbounded sibling fails closed.
    """
    wanted = re.compile(rf"Лот\s*№\s*{lot_number}\b", re.I)
    for node in soup.find_all(string=wanted):
        parent = node.parent if isinstance(node.parent, Tag) else None
        depth = 0
        while isinstance(parent, Tag) and depth < 7:
            if parent.name in {"tr", "li", "article", "section", "div", "tbody", "table"}:
                text = _clean(parent.get_text(" ", strip=True))
                numbers = {int(item.group("lot")) for item in _LOT_RE.finditer(text)}
                if numbers == {lot_number} and len(text) >= 40:
                    return _lot_segment(text, lot_number) or text
            parent = parent.parent if isinstance(parent.parent, Tag) else None
            depth += 1

    all_numbers = [int(item.group("lot")) for item in _LOT_RE.finditer(whole)]
    if all_numbers == [lot_number]:
        return _lot_segment(whole, lot_number)
    if lot_number in all_numbers:
        return _lot_segment(whole, lot_number, require_right_boundary=True)
    return None


def _lot_table(soup: BeautifulSoup, number: int) -> Tag | None:
    matches = []
    for table in soup.find_all("table"):
        head = table.find("thead", recursive=False)
        if not head:
            continue
        heading = _clean(head.get_text(" ", strip=True))
        marker = _LOT_RE.match(heading)
        if marker and int(marker.group("lot")) == number:
            text = _clean(table.get_text(" ", strip=True))
            if len(list(_LOT_RE.finditer(text))) != 1:
                raise ValueError("aukcioncenter_individual_lot_section_not_proven")
            matches.append(table)
    if len(matches) > 1:
        raise ValueError("aukcioncenter_individual_lot_section_not_proven")
    return matches[0] if matches else None


def _period_bounds(table: Tag) -> tuple[datetime | None, datetime | None] | None:
    """Only trust a complete ordered schedule inside the requested lot."""
    periods: list[tuple[datetime, datetime]] = []
    for grid in table.find_all("table"):
        rows = grid.find_all("tr")
        if not rows:
            continue
        labels = [_clean(cell.get_text(" ", strip=True)).lower().replace("ё", "е")
                  for cell in rows[0].find_all(["th", "td"])]
        if labels[:2] != ["дата начала приема заявок", "дата окончания приема заявок"]:
            continue
        if periods or len(rows) < 2:
            return None, None
        for row in rows[1:]:
            cells = row.find_all("td")
            if len(cells) < 2:
                return None, None
            start, end = (_parse_datetime(_clean(cell.get_text(" ", strip=True))) for cell in cells[:2])
            if not start or not end or start >= end or (periods and start < periods[-1][1]):
                return None, None
            periods.append((start, end))
    return (periods[0][0], periods[-1][1]) if periods else None


def parse_detail(
    profile: ProfileLike,
    html: str | bytes,
    *,
    detail_url_value: str,
    external_id: str,
) -> NormalizedLot:
    provider_id, lot_number = _external_parts(external_id)
    parsed = urlparse(detail_url_value)
    query = parse_qs(parsed.query, keep_blank_values=True)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "aukcioncenter.ru"
        or not _INNER_LOTS_PATH_RE.fullmatch(parsed.path)
        or query.get("perspective") != ["inline"]
        or query.get("id") != [provider_id]
        or query.get("page") != ["1"]
        or query.get("lotNumber") != [str(lot_number)]
    ):
        raise ValueError("aukcioncenter_detail_identity_mismatch")

    decoded = _decode_html(html)
    soup = BeautifulSoup(decoded, "html.parser")
    whole = _clean(soup.get_text(" ", strip=True))
    if len(whole) < 80:
        raise ValueError("aukcioncenter_detail_too_short")

    explicit_lot_numbers = [
        int(match.group("lot")) for match in _LOT_RE.finditer(whole)
    ]
    table = _lot_table(soup, lot_number)
    if explicit_lot_numbers and lot_number not in explicit_lot_numbers:
        raise ValueError("aukcioncenter_inner_lot_identity_mismatch")

    if explicit_lot_numbers:
        selected = (_lot_segment(_clean(table.get_text(" ", strip=True)), lot_number)
                    if table else _isolated_lot_text(soup, whole, lot_number))
        if selected is None:
            raise ValueError("aukcioncenter_individual_lot_section_not_proven")
    else:
        # A response with no lot marker is accepted only because the first-party
        # endpoint request itself is bound to the exact provider id + lotNumber.
        selected = whole
    if not selected or len(selected) < 40:
        raise ValueError("aukcioncenter_inner_lot_payload_too_short")

    asset_class = _asset_class(selected)
    if asset_class == "mixed":
        raise ValueError("aukcioncenter_detail_mixed_asset_class")

    start_price = _money(_INITIAL_PRICE_RE.search(selected))
    current_price = _money(_CURRENT_PRICE_RE.search(selected))
    cadastral_numbers = list(dict.fromkeys(_CADASTRAL_RE.findall(selected)))
    cadastral = _CADASTRAL_RE.search(selected)
    area_values = _area_values(selected)
    address_match = _ADDRESS_RE.search(selected)

    # Status is only accepted from an explicit lifecycle marker. Application
    # end timestamps and "прием заявок завершен" do not mean the auction ended.
    timing = selected if table or len(explicit_lot_numbers) > 1 else whole
    bounds = _period_bounds(table) if table else None
    normalized_status, raw_status = _source_status(timing, active_filter=False)

    start_at = None
    deadline = None
    for label, target in (
        (r"(?:начало|дата начала)\s+(?:приема|приёма)\s+заявок", "start"),
        (r"(?:окончание|завершение|дата окончания)\s+(?:приема|приёма)\s+заявок", "end"),
    ):
        match = re.search(label + r"[^\d]{0,60}(\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2})", timing, re.I)
        if match:
            parsed_date = _parse_datetime(match.group(1))
            if target == "start":
                start_at = parsed_date
            else:
                deadline = parsed_date

    if bounds is not None:
        start_at, deadline = bounds

    auction_at = None
    auction_match = re.search(
        r"(?:аукцион\s+состоится|дата(?:\s+и\s+время)?\s+проведения(?:\s+(?:торгов|аукциона))?)"
        r"\s*[:–—-]?\s*(\d{2}\.\d{2}\.\d{4})[ ,]+(?:в\s+)?(\d{2}:\d{2})(?!\d)",
        timing,
        re.I,
    )
    if auction_match:
        auction_at = _parse_datetime(f"{auction_match.group(1)} {auction_match.group(2)}")

    title = re.split(
        r"\s+(?:начальн\w*\s+(?:продажн\w*\s+)?(?:цен\w*|стоимост\w*)|"
        r"текущ\w*\s+цен\w*|размер\s+задатка)\b",
        selected,
        maxsplit=1,
        flags=re.I,
    )[0]
    if table is not None:
        heading = _clean(table.find("thead").get_text(" ", strip=True))
        title = _lot_segment(heading, lot_number) or title
    title = _clean(title) or f"Лот №{lot_number}"

    return NormalizedLot(
        external_id=external_id,
        source="aukcioncenter",
        source_system=profile.source_id,
        title=title[:500],
        description=selected[:5000],
        category=asset_class,
        region_slug=None,
        region_name=None,
        address=_clean(address_match.group(1)) if address_match else None,
        cadastral_number=cadastral.group(1) if cadastral else None,
        vin=None,
        area=area_values[0] if area_values else None,
        start_price=start_price,
        current_price=current_price,
        auction_status=normalized_status,
        lot_url=detail_url_value,
        source_url=detail_url_value,
        detail_level="detail",
        raw_data={
            "procedure_provider_id": provider_id,
            "lot_number": lot_number,
            "source_status_text": raw_status,
            "source_lifecycle": _lifecycle_kind(raw_status),
            "source_asset_class": asset_class,
            "cadastral_numbers": cadastral_numbers,
            "area_values": area_values,
            "eligible_property": asset_class in {"land", "real_estate"},
            "individual_lot_identity_verified": True,
            "individual_lot_section_verified": True,
            "detail_endpoint": _INNER_LOTS_PATH,
            "lot_schedule_bounds_state": (
                "unobserved" if bounds is None else "verified" if all(bounds) else "invalid"
            ),
            "detail_start_price_verified": start_price is not None,
            "detail_current_price_verified": current_price is not None,
            "complete_source_inventory": False,
            "safe_for_archival": False,
            "reconcile_missing": False,
        },
        platform_name=profile.platform_name,
        platform_code=profile.platform_code,
        application_start_at=start_at,
        application_deadline=deadline,
        auction_at=auction_at,
    )
