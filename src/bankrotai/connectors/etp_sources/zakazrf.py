from __future__ import annotations

import asyncio
import re
from bankrotai.connectors.etp_sources.pagination import page_evidence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag

from bankrotai.connectors.base import AuctionConnector, ConnectorHealth, ConnectorPage
from bankrotai.connectors.etp_sources.source_specific import apply_detail
from bankrotai.connectors.transient_http import request_with_retries
from bankrotai.domain import NormalizedLot
from bankrotai.connectors.etp_sources.fogsoft_catalogue import (
    Site, ZAKAZRF, UTENDER, grid_rows, page_state, page_request, search_request,
    acceptance_selected, table_grid, parse_clock,
)


SOURCE_ID = "zakazrf.ru"
PLATFORM_NAME = "ЗаказРФ"
PLATFORM_CODE = "zakazrf"
CATALOGUE_URL = "https://bankrot.zakazrf.ru/public/purchases-all/"
ALLOWED_HOST = "bankrot.zakazrf.ru"
LOT_URL_RE = re.compile(
    r"bankrot\.zakazrf\.ru/public/(auctions|contests|public-offers)/lots/view/(\d+)/",
    re.IGNORECASE,
)
_EXTERNAL_ID_RE = re.compile(
    r"^zakazrf\.ru:(auctions|contests|public-offers)-(\d+)$",
    re.IGNORECASE,
)
_SPACE_RE = re.compile(r"\s+")
_CADASTRAL_RE = re.compile(r"(?<!\d)(\d{2}:\d{2}(?::\d{1,7}){2,4})(?!\d)")
_AREA_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:кв\.?\s*м|м[²2])", re.IGNORECASE)
_VIN_RE = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b", re.IGNORECASE)
_POSTBACK_RE = re.compile(r"__doPostBack\('([^']*)','([^']*)'\)")


class ZakazRfAccessError(RuntimeError):
    """ZakazRF refused or redirected a public read-only request."""


class ZakazRfSchemaError(RuntimeError):
    """ZakazRF public markup no longer matches the verified source contract."""


@dataclass(frozen=True, slots=True)
class CataloguePage:
    items: list[NormalizedLot]
    next_page: int | None
    response_url: str
    pagination: str = "unknown"


def clean(value: str) -> str:
    return _SPACE_RE.sub(" ", value.replace("\xa0", " ")).strip()


def parse_soup(html: str | bytes) -> BeautifulSoup:
    if isinstance(html, bytes):
        try:
            decoded = html.decode("utf-8")
        except UnicodeDecodeError:
            probe = BeautifulSoup(html, "lxml")
            decoded = html.decode(probe.original_encoding or "windows-1251", errors="replace")
        return BeautifulSoup(decoded, "html.parser")
    return BeautifulSoup(html, "html.parser")


def _safe_url(value: str) -> str:
    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or parsed.hostname != ALLOWED_HOST
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 443}
    ):
        raise ZakazRfAccessError("zakazrf.ru: refused unsafe provider URL")
    return value


def verify_catalogue_url(value: str) -> None:
    parsed = urlparse(_safe_url(value))
    if parsed.path.rstrip("/") != "/public/purchases-all":
        raise ZakazRfSchemaError(
            f"zakazrf.ru: unexpected catalogue path {parsed.path!r}"
        )


def external_id_from_detail_url(detail_url: str) -> str:
    safe = _safe_url(detail_url)
    match = LOT_URL_RE.search(safe)
    if not match:
        raise ZakazRfSchemaError("zakazrf.ru: detail URL does not match lot schema")
    return f"{SOURCE_ID}:{match.group(1).lower()}-{match.group(2)}"


def detail_url_for_external_id(external_id: str) -> str:
    match = _EXTERNAL_ID_RE.fullmatch(external_id)
    if not match:
        raise ZakazRfSchemaError("zakazrf.ru: invalid external lot identity")
    sale_type, lot_id = match.groups()
    return (
        f"https://{ALLOWED_HOST}/public/{sale_type.lower()}/lots/view/{lot_id}/"
    )


def verify_identity(external_id: str, detail_url: str) -> None:
    observed = external_id_from_detail_url(detail_url)
    if observed != external_id:
        raise ZakazRfSchemaError(
            f"zakazrf.ru: detail identity mismatch: expected {external_id}, got {observed}"
        )


def _lot_section(value: str) -> str:
    markers = list(
        re.finditer(r"информация\s+о\s+лоте\s*№?\s*\d+", value, re.IGNORECASE)
    )
    return value[markers[-1].start():] if markers else value


def parse_lot_number(value: str) -> str | None:
    match = re.search(r"\bномер\s*:\s*(\d{1,8})\b", _lot_section(value), re.IGNORECASE)
    return match.group(1) if match else None


def parse_title(value: str, *, site: Site = ZAKAZRF) -> str | None:
    if site == UTENDER:
        # Long native lot descriptions can be part of the title; stop at
        # the explicit price/status/date label, not at an arbitrary cutoff.
        match = re.search(
            r"\bнаименование\s*:\s*(.{4,8192}?)"
            r"(?=\s+(?:(?:текущая|начальная)\s+цена(?:\s*,\s*руб\.)?|"
            r"дата\s+(?:начала|окончания|проведения|подведения)[^:]{0,80}|статус)\s*:)",
            _lot_section(value), re.IGNORECASE,
        )
        return clean(match.group(1)) if match else None
    match = re.search(
        r"\bнаименование\s*:\s*(.{4,1200}?)"
        r"(?=\s+(?:(?:дата\s+(?:начала|окончания|проведения|подведения)"
        r"[^:]{0,80})|статус)\s*:)",
        _lot_section(value),
        re.IGNORECASE,
    )
    return clean(match.group(1)) if match else None


def _utender_asset_composition(value: str) -> str | None:
    # Preserve the exact structured lot composition, without procedure prose
    # or the long public site chrome in the truncated description.
    section = _lot_section(value)
    matches = list(re.finditer(
        r"сведения\s+об\s+имуществе\s+должника,\s*его\s+составе,\s*характеристиках,"
        r"\s*описание,\s*порядок\s+ознакомления\s*:\s*(.{1,4096}?)"
        r"(?=\s+(?:категория\s+лота|классификатор\s+ефрсб)\s*:)",
        section, re.I,
    ))
    return clean(matches[0].group(1)) if len(matches) == 1 else None


def _labelled_money(value: str, label: str) -> float | None:
    match = re.search(
        label
        + r"\s*,?\s*(?:руб(?:\.|лей)?)?\s*:\s*"
        + r"(\d[\d\s\u00a0]{0,30}(?:[.,]\d{1,2})?)",
        _lot_section(value),
        re.IGNORECASE,
    )
    if not match:
        return None
    raw = re.sub(r"[\s\u00a0]", "", match.group(1)).replace(",", ".")
    try:
        amount = float(raw)
    except ValueError:
        return None
    return amount if 0 < amount < 1e15 else None


def parse_initial_price(value: str) -> float | None:
    """Only the explicit individual-lot initial-price label is accepted."""
    return _labelled_money(value, r"начальн\w*\s+цен\w*")


def parse_current_price(value: str) -> float | None:
    """Only the explicit current-price label is accepted for public offers."""
    return _labelled_money(value, r"текущ\w*\s+цен\w*")


def parse_status_text(value: str) -> str | None:
    match = re.search(
        r"\bстатус\s*:\s*(.{2,100}?)"
        r"(?=\s+(?:дата|начальн\w*\s+цен\w*|текущ\w*\s+цен\w*|"
        r"шаг|порядок|сведения|обеспечение)\b)",
        _lot_section(value),
        re.IGNORECASE,
    )
    return clean(match.group(1)) if match else None


def parse_status(value: str | None) -> str:
    if not value:
        return "unknown"
    lowered = clean(value).lower()
    if re.search(
        r"(?:при[её]м\s+заявок\s+заверш|заверш[её]н\s+при[её]м\s+заявок)",
        lowered,
    ):
        return "unknown"
    if lowered in {"прием заявок", "приём заявок", "идут торги"}:
        return "active"
    if any(
        token in lowered
        for token in (
            "окончен",
            "завершен",
            "завершён",
            "не состоялся",
            "состоялся",
            "отменен",
            "отменён",
        )
    ):
        return "closed"
    if "приостанов" in lowered:
        return "paused"
    if any(token in lowered for token in ("объявлен", "ожидается")):
        return "scheduled"
    return "unknown"


def parse_classifier(value: str) -> str | None:
    match = re.search(
        r"классификатор\s+ефрсб\s*:\s*(.{2,300}?)"
        r"(?=(?:\s+(?:интервалы\s+снижения\s+цены|обеспечение\s+заявки|"
        r"порядок\s+внесения|документы|всего\s+подано))|\s*$)",
        _lot_section(value),
        re.IGNORECASE,
    )
    if not match:
        return None
    classifier = clean(match.group(1)).strip(" :-")
    return classifier or None


def classify_property(classifier: str | None) -> str | None:
    """Classify only structured EFRSB evidence; free prose never promotes property."""
    if not classifier:
        return None
    lowered = classifier.lower()
    if "земельн" in lowered or "земли " in lowered:
        return "land"
    if any(
        token in lowered
        for token in (
            "жилые здания",
            "жилые помещения",
            "здания (кроме жилых)",
            "нежил",
            "сооружен",
            "гараж",
            "машино-мест",
            "недвижим",
        )
    ):
        return "real_estate"
    if any(
        token in lowered
        for token in ("автомоб", "транспорт", "прицеп", "снегоход")
    ):
        return "vehicle"
    if any(
        token in lowered
        for token in (
            "право требования",
            "права требования",
            "уступка требован",
            "дебитор",
        )
    ):
        return "receivables"
    if any(
        token in lowered
        for token in ("оборудован", "машины и оборудование", "станк", "специализированная техника",
                      "оружие спортивное, охотничье и военная техника двойного применения")
    ):
        return "equipment"
    if "аренд" in lowered or "право пользования" in lowered:
        return "lease"
    return None


def parse_address(title: str | None) -> str | None:
    if not title:
        return None
    match = re.search(
        r"\b(?:адрес|по\s+адресу)\s*:\s*(.+?)"
        r"(?=,\s*(?:кадастров(?:ый)?\s+номер|кад\.?\s*№)|$)",
        title,
        re.IGNORECASE,
    )
    return clean(match.group(1)).strip(" ,") if match else None


def _datetime_after(value: str, label: str) -> datetime | None:
    match = re.search(
        label
        + r"(?:\s+на участие)?\s*:?\s*"
        + r"(\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}(?::\d{2})?)",
        value,
        re.IGNORECASE,
    )
    if not match:
        return None
    raw = match.group(1)
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    return None


def parse_dates(value: str) -> tuple[datetime | None, datetime | None]:
    if not re.search(r"информация\s+о\s+лоте\s*№?\s*\d+", value, re.I):
        return None, None
    section = _lot_section(value)
    deadline = _datetime_after(
        section,
        r"(?:окончание|дата окончания)\s+(?:приема|приёма|представления)\s+заявок",
    )
    auction_at = _datetime_after(section, r"дата проведения")
    return deadline, auction_at


def parse_property_fields(title: str | None) -> dict[str, Any]:
    title = title or ""
    cadastral = _CADASTRAL_RE.search(title)
    area_match = _AREA_RE.search(title)
    vin = _VIN_RE.search(title)
    return {
        "address": parse_address(title),
        "cadastral_number": cadastral.group(1) if cadastral else None,
        "area": float(area_match.group(1).replace(",", ".")) if area_match else None,
        "vin": vin.group(0).upper() if vin else None,
    }


def parse_public_offer_schedule(html: str | bytes) -> list[dict[str, Any]] | None:
    """Parse interval rows only when a table explicitly names date and price columns."""
    soup = parse_soup(html)
    schedule: list[dict[str, Any]] = []
    for table in soup.select("table"):
        rows = table.select("tr")
        headers: list[str] = []
        for row in rows:
            cells = row.find_all(["th", "td"], recursive=False)
            texts = [clean(cell.get_text(" ", strip=True)).lower() for cell in cells]
            if any("дата начала интервала" in item for item in texts) and any(
                "цена на интервале" in item for item in texts
            ):
                headers = texts
                continue
            if not headers or len(cells) != len(headers):
                continue
            date_index = next(
                (i for i, item in enumerate(headers) if "дата начала интервала" in item),
                None,
            )
            price_index = next(
                (i for i, item in enumerate(headers) if "цена на интервале" in item),
                None,
            )
            if date_index is None or price_index is None:
                continue
            date_text = clean(cells[date_index].get_text(" ", strip=True))
            price_text = clean(cells[price_index].get_text(" ", strip=True))
            start_at = _datetime_after(
                f"Дата начала интервала {date_text}", r"дата начала интервала"
            )
            money_match = re.search(
                r"(?<!\d)(\d[\d\s\u00a0]*(?:[.,]\d{1,2})?)(?!\d)", price_text
            )
            if not start_at or not money_match:
                continue
            amount = float(
                re.sub(r"[\s\u00a0]", "", money_match.group(1)).replace(",", ".")
            )
            if 0 < amount < 1e15:
                schedule.append(
                    {"starts_at": start_at.isoformat(), "price": amount}
                )
    return schedule or None


def _utender_procedure_schedule(value: str, external_id: str) -> dict[str, str] | None:
    """Capture a single native procedure header, not a neighbouring lot clock.

    The candidate is never applied by a standalone detail fetch. It needs the
    independently verified lot's catalogue deadline (and auction clock).
    """
    lots = list(re.finditer(r"информация\s+о\s+лоте\s*№?\s*(\d+)", value, re.I))
    headers = list(re.finditer(
        r"информация\s+(об\s+аукционе|о\s+конкурсе|о\s+публичном\s+предложении)\s*№\s*(\d+)",
        value, re.I,
    ))
    if len(lots) != 1 or len(headers) != 1 or headers[0].end() >= lots[0].start():
        return None
    lot_number = parse_lot_number(value)
    if lot_number is None or int(lot_number) != int(lots[0].group(1)):
        return None
    heading, number = headers[0].groups()
    kind = {"об аукционе": "auctions", "о конкурсе": "contests",
            "о публичном предложении": "public-offers"}[clean(heading).casefold()]
    if f":{kind}-" not in external_id:
        return None
    header = value[headers[0].end():lots[0].start()]

    def unique_date(label: str) -> datetime | None:
        if len(re.findall(label, header, re.I)) != 1:
            return None
        return _datetime_after(header, label)

    if kind == "public-offers":
        start = unique_date(r"дата\s+начала\s+первого\s+интервала\s*:")
        end = unique_date(r"дата\s+окончания\s+последнего\s+интервала\s*:")
        auction = None
    else:
        start = unique_date(r"дата\s+начала\s+представления\s+заявок\s+на\s+участие\s*:")
        end = unique_date(r"дата\s+окончания\s+представления\s+заявок\s+на\s+участие\s*:")
        auction = unique_date(r"дата\s+проведения\s*:")
        if auction is None or end is None or auction < end:
            return None
    if start is None or end is None or start > end:
        return None
    result = {"procedure_number": number, "kind": kind, "start": start.isoformat(), "end": end.isoformat()}
    if auction is not None:
        result["auction"] = auction.isoformat()
    return result



def _utender_offer_application_period(html: str | bytes, first: datetime, last: datetime) -> tuple[datetime, datetime] | None:
    """Verify actual application interval cells, not merely period boundaries."""
    expected = ("дата начала интервала", "дата начала приема заявок на интервале",
                "дата окончания приема заявок на интервале", "дата окончания интервала")
    matched: list[tuple[datetime, datetime]] = []
    for table in parse_soup(html).select("table"):
        rows = [row for row in table.find_all("tr") if row.find_parent("table") is table]
        for index, row in enumerate(rows):
            headers = [clean(cell.get_text(" ", strip=True)).casefold().replace("ё", "е")
                       for cell in row.find_all(["th", "td"], recursive=False)]
            if any(headers.count(label) != 1 for label in expected):
                continue
            column = [headers.index(label) for label in expected]
            dates: list[tuple[datetime, datetime, datetime, datetime]] = []
            for item in rows[index + 1:]:
                cells = item.find_all(["td", "th"], recursive=False)
                if len(cells) != len(headers):
                    break
                values = [parse_clock(clean(cells[position].get_text(" ", strip=True))) for position in column]
                a, b, c, d = values
                if a is None or b is None or c is None or d is None or not a <= b <= c <= d:
                    break
                if dates and a < dates[-1][3]:
                    break
                dates.append((a, b, c, d))
            else:
                if dates and dates[0][0] == first and dates[-1][3] == last:
                    matched.append((dates[0][1], dates[-1][2]))
    return matched[0] if len(matched) == 1 else None


def _corroborate_utender_start(lot: NormalizedLot, detail: NormalizedLot) -> bool:
    """Return whether a public-offer list deadline was verified/corrected."""
    if (lot.source_system != UTENDER.source or detail.source_system != UTENDER.source
            or lot.external_id != detail.external_id or lot.application_deadline is None
            or not lot.raw_data.get("individual_lot_identity_verified")
            or not detail.raw_data.get("detail_identity_verified")
            or not detail.raw_data.get("detail_status_verified") or detail.auction_status != "active"):
        return False
    candidate = detail.raw_data.get("utender_procedure_schedule")
    if not isinstance(candidate, dict):
        return False
    try:
        start = datetime.fromisoformat(candidate["start"])
    except (KeyError, TypeError, ValueError):
        return False
    if candidate.get("kind") == "public-offers":
        if ":public-offers-" not in lot.external_id or lot.auction_at is not None:
            return False
        if lot.application_deadline.isoformat() not in (candidate.get("end"), candidate.get("application_end")):
            return False
        try:
            application_end = datetime.fromisoformat(candidate["application_end"])
        except (KeyError, TypeError, ValueError):
            return False
        if start > application_end:
            return False
        if ((detail.application_start_at is not None and detail.application_start_at != start)
                or (detail.application_deadline is not None and detail.application_deadline != application_end)):
            raise ZakazRfSchemaError("utender.ru: conflicting exact individual and interval application dates")
        detail.application_start_at = start
        detail.application_deadline = application_end
        detail.raw_data["utender_procedure_schedule_verified"] = True
        return True
    if (detail.application_start_at is not None
            or candidate.get("end") != lot.application_deadline.isoformat()
            or lot.auction_at is None or candidate.get("auction") != lot.auction_at.isoformat()
            or start > lot.application_deadline):
        return False
    detail.application_start_at = start
    detail.raw_data["utender_procedure_schedule_verified"] = True
    return False


def parse_detail(
    html: str | bytes,
    *,
    detail_url: str,
    external_id: str | None = None,
    complete_source_inventory: bool = False,
    safe_for_archival: bool = False,
    site: Site = ZAKAZRF,
) -> NormalizedLot:
    text_value = clean(parse_soup(html).get_text(" ", strip=True))
    if len(text_value) < 80:
        raise ZakazRfSchemaError("zakazrf.ru: detail page has insufficient content")
    observed_id = external_id_from_detail_url(detail_url) if site == ZAKAZRF else site.identity(detail_url)
    if external_id is None:
        external_id = observed_id
    elif observed_id != external_id:
        raise ZakazRfSchemaError(
            f"zakazrf.ru: detail identity mismatch: expected {external_id}, got {observed_id}"
        )

    title = parse_title(text_value, site=site) or "Лот"
    classifier = parse_classifier(text_value)
    fields = parse_property_fields(title)
    start_price = parse_initial_price(text_value)
    current_price = parse_current_price(text_value)
    status_text = parse_status_text(text_value)
    deadline, auction_at = parse_dates(text_value)
    if (site == UTENDER and ":public-offers-" in external_id) or (deadline and auction_at and auction_at < deadline):
        auction_at = None
    start = _datetime_after(
        _lot_section(text_value),
        r"(?:начало|дата начала)\s+(?:приема|приёма|представления)\s+заявок(?:\s+на участие)?\s*:",
    ) if re.search(r"информация\s+о\s+лоте\s*№?\s*\d+", text_value, re.I) else None
    if start and deadline and start > deadline:
        start = None
    procedure_schedule = _utender_procedure_schedule(text_value, external_id) if site == UTENDER else None
    if procedure_schedule and procedure_schedule["kind"] == "public-offers":
        application_period = _utender_offer_application_period(
            html, datetime.fromisoformat(procedure_schedule["start"]), datetime.fromisoformat(procedure_schedule["end"]),
        )
        if application_period is None:
            procedure_schedule = None
        else:
            procedure_schedule["first_interval"] = procedure_schedule["start"]
            procedure_schedule["start"] = application_period[0].isoformat()
            procedure_schedule["application_end"] = application_period[1].isoformat()
    composition = _utender_asset_composition(text_value) if site == UTENDER else None

    return NormalizedLot(
        external_id=external_id,
        source=site.code,
        source_system=site.source,
        title=title[:500],
        description=text_value[:5000],
        category=classify_property(classifier) or "other",
        region_slug=None,
        region_name=None,
        address=fields["address"],
        cadastral_number=fields["cadastral_number"],
        vin=fields["vin"],
        area=fields["area"],
        start_price=start_price,
        current_price=current_price,
        auction_status=parse_status(status_text),
        lot_url=detail_url,
        source_url=detail_url,
        detail_level="detail",
        raw_data={
            "complete_source_inventory": complete_source_inventory,
            "safe_for_archival": safe_for_archival,
            "reconcile_missing": False,
            "structured_property_classifier": classifier,
            "structured_property_classifier_verified": bool(classifier),
            "lot_number": parse_lot_number(text_value),
            "detail_identity_verified": True,
            "detail_start_price_verified": start_price is not None,
            "detail_current_price_verified": current_price is not None,
            "detail_status_verified": status_text is not None,
            **({"utender_procedure_schedule": procedure_schedule} if procedure_schedule else {}),
            **({"utender_asset_composition": composition} if composition else {}),
        },
        platform_name=site.name,
        platform_code=site.code,
        auction_type="Публичное предложение" if ":public-offers-" in external_id else "Аукцион" if ":auctions-" in external_id else "Конкурс",
        application_start_at=start,
        application_deadline=deadline,
        auction_at=auction_at,
        public_offer_schedule=parse_public_offer_schedule(html),
    )


def parse_catalogue_page(html: str | bytes, *, page: int = 1, site: Site = ZAKAZRF,
                         acceptance_only: bool = False) -> list[NormalizedLot]:
    """The two date cells belong to the exact lot, not the whole procedure."""
    soup = parse_soup(html)
    rows = grid_rows(soup, site)
    candidates: list[tuple[str, str, str, datetime | None, datetime | None, str | None, str]]
    if acceptance_only and (rows is None or not acceptance_selected(soup)):
        raise ZakazRfSchemaError(f"{site.source}: unproven acceptance catalogue grid")
    if rows is not None:
        candidates = [(r.identity, r.href, r.title, r.deadline, r.clock, r.kind, "active") for r in rows]
    else:
        candidates = []
        seen: set[str] = set()
        for anchor in soup.select("a[href]"):
            try:
                href = site.url(str(anchor.get("href") or "").strip())
                identity = site.identity(href)
            except ValueError:
                continue
            title = clean(anchor.get_text(" ", strip=True)) or clean(str(anchor.get("title") or ""))
            if len(title) < 4 or identity in seen:
                continue
            seen.add(identity)
            candidates.append((identity, href, title, None, None, None, "unknown"))
    return [
        NormalizedLot(
            external_id=identity, source=site.code, source_system=site.source,
            title=title[:500], description=title[:5000], category="other",
            region_slug=None, region_name=None, address=None, cadastral_number=None,
            vin=None, area=None, start_price=None, current_price=None,
            auction_status=status, application_deadline=deadline, auction_at=clock,
            auction_type=kind, lot_url=href, source_url=href, detail_level="list",
            raw_data={
                "listing_page": page, "individual_lot_identity_verified": True,
                "classification_requires_detail": True, "complete_source_inventory": False,
                "safe_for_archival": False, "reconcile_missing": False,
            },
            platform_name=site.name, platform_code=site.code,
        )
        for identity, href, title, deadline, clock, kind, status in candidates
    ]


def _is_postback_link(node: Tag) -> bool:
    return "__doPostBack" in str(node.get("href") or "")


def find_postback_page_link(
    soup: BeautifulSoup | Tag, target_page: int
) -> Tag | None:
    exact = next(
        (
            node
            for node in soup.select("a[href]")
            if clean(node.get_text(" ", strip=True)) == str(target_page)
            and _is_postback_link(node)
        ),
        None,
    )
    if isinstance(exact, Tag):
        return exact
    if target_page > 1 and (target_page - 1) % 10 == 0:
        grouped = next(
            (
                node
                for node in soup.select("a[href]")
                if clean(node.get_text(" ", strip=True)) in {">>", "»"}
                and _is_postback_link(node)
            ),
            None,
        )
        return grouped if isinstance(grouped, Tag) else None
    return None


def has_next_page(html: str | bytes, page: int) -> bool:
    return find_postback_page_link(parse_soup(html), page + 1) is not None


def build_next_request(
    html: str | bytes, *, current_url: str, target_page: int
) -> tuple[str, dict[str, str]]:
    soup = parse_soup(html)
    link = find_postback_page_link(soup, target_page)
    if not isinstance(link, Tag):
        raise ZakazRfSchemaError(
            f"zakazrf.ru: page {target_page} postback target disappeared"
        )
    postback = _POSTBACK_RE.search(str(link.get("href") or ""))
    if not postback:
        raise ZakazRfSchemaError(
            f"zakazrf.ru: invalid page {target_page} postback"
        )
    data = {
        str(node.get("name")): str(node.get("value") or "")
        for node in soup.select("input[type=hidden][name]")
    }
    data["__EVENTTARGET"], data["__EVENTARGUMENT"] = postback.groups()
    form = link.find_parent("form") or soup.find("form")
    action = str(form.get("action") or "") if isinstance(form, Tag) else ""
    request_url = _safe_url(urljoin(current_url or CATALOGUE_URL, action))
    verify_catalogue_url(request_url)
    return request_url, data


class ZakazRfReadonlyClient:
    """Read-only ZakazRF client used by source-specific audits and future wiring."""

    RETRY_DELAYS_SECONDS = (1.0, 2.0, 4.0)
    site = ZAKAZRF
    acceptance_only = False

    def __init__(
        self, *, session: requests.Session | None = None, timeout: float = 25.0
    ) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout
        self._last_response: requests.Response | None = None
        self._last_page = 0
        self.session.headers.setdefault(
            "User-Agent",
            "TORGI/1.0 (+https://github.com/Maximiliamos/torgi; public read-only connector)",
        )

    def _check_response(self, response: requests.Response) -> requests.Response:
        if 300 <= response.status_code < 400:
            raise ZakazRfAccessError("zakazrf.ru: provider redirect was refused")
        if response.status_code in {401, 403, 429}:
            raise ZakazRfAccessError(
                f"zakazrf.ru: provider returned HTTP {response.status_code}"
            )
        response.raise_for_status()
        return response

    def _read(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        return self._plain_read(method, url, **kwargs)

    def _plain_read(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        response = request_with_retries(
            self.session,
            method,
            self.site.url(url),
            delays=self.RETRY_DELAYS_SECONDS,
            **kwargs,
        )
        return self._check_response(response)

    def request_page(self, page: int) -> requests.Response:
        if page < 1:
            raise ValueError("page must be >= 1")
        catalogue = self.site.catalogue
        if page == 1:
            response = self._read("get", catalogue, timeout=self.timeout, allow_redirects=False)
            self.site.catalogue_url(response.url or catalogue)
            if self.acceptance_only:
                soup = parse_soup(response.content)
                action, data = search_request(soup, self.site, response.url or catalogue)
                response = self._read("post", action, data=data, timeout=self.timeout, allow_redirects=False)
                self.site.catalogue_url(response.url or action)
                if not acceptance_selected(parse_soup(response.content)):
                    raise ZakazRfSchemaError("Catalogue did not retain acceptance filter")
            self._last_response, self._last_page = response, 1
            return response

        previous = self._last_response if self._last_page == page - 1 else None
        if previous is None and self.acceptance_only:
            previous = self.request_page(1)
            for earlier in range(2, page):
                previous = self.request_page(earlier)
        previous = previous or self._read("get", catalogue, timeout=self.timeout, allow_redirects=False)
        old_url = self.site.catalogue_url(previous.url or catalogue)
        if self.acceptance_only:
            soup = parse_soup(previous.content)
            grid = table_grid(soup, self.site)
            link = find_postback_page_link(grid, page) if grid else None
            if link is None:
                raise ZakazRfSchemaError("Catalogue page postback target missing")
            action, data = page_request(soup, self.site, old_url, link)
        else:
            action, data = build_next_request(previous.content, current_url=old_url, target_page=page)
        response = self._read("post", action, data=data, timeout=self.timeout, allow_redirects=False)
        self.site.catalogue_url(response.url or action)
        if self.acceptance_only and not acceptance_selected(parse_soup(response.content)):
            raise ZakazRfSchemaError("Catalogue did not retain acceptance filter")
        self._last_response, self._last_page = response, page
        return response

    def search_page(self, page: int) -> CataloguePage:
        response = self.request_page(page)
        items = parse_catalogue_page(response.content, page=page, site=self.site, acceptance_only=self.acceptance_only)
        soup = parse_soup(response.content)
        if self.acceptance_only:
            pagination = page_state(soup, self.site, page, len(items))
            next_page = page + 1 if pagination == "more" else None
        else:
            next_page = page + 1 if has_next_page(response.content, page) else None
            pagination = page_evidence(self.site.source, response.content, page, str(next_page) if next_page else None, None, len(items))
        return CataloguePage(items, next_page, response.url or self.site.catalogue, pagination)

    def fetch_lot(self, external_id: str) -> NormalizedLot:
        detail_url = self.site.detail(external_id)
        response = self._read("get", detail_url, timeout=self.timeout, allow_redirects=False)
        observed = response.url or detail_url
        if self.site.identity(observed) != external_id:
            raise ZakazRfSchemaError("Detail response identity mismatch")
        if self.site != ZAKAZRF:
            text = clean(parse_soup(response.content).get_text(" ", strip=True))
            if not re.search(r"информация\s+о\s+лоте\s*№?\s*\d+", text, re.I) or not parse_lot_number(text) or not parse_title(text, site=self.site):
                raise ZakazRfSchemaError("Unverified detail card")
        return parse_detail(response.content, detail_url=detail_url, external_id=external_id, site=self.site)



class ZakazRfConnector(AuctionConnector):
    """Drop-in connector whose source behaviour is fully owned by this module."""

    source_id = SOURCE_ID
    detail_enrichment_version = 3
    client_type = ZakazRfReadonlyClient
    capabilities = frozenset(
        {"search", "fetch_lot", "healthcheck", "detail_enrichment"}
    )
    safe_for_reconciliation = False

    def __init__(
        self, *, session: requests.Session | None = None, timeout: float = 25.0
    ) -> None:
        self.client = self.client_type(session=session, timeout=timeout)

    async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
        page = max(1, int(cursor or 1))
        result = await asyncio.to_thread(self.client.search_page, page)
        return ConnectorPage(
            items=result.items,
            next_cursor=str(result.next_page) if result.next_page is not None else None,
            metadata={
                "source": self.source_id,
                "page": page,
                "items_on_page": len(result.items),
                "catalogue_lots": len(result.items),
                "complete_source_inventory": False,
                "safe_for_archival": False,
                "reconcile_missing": False,
                "maturity": "pilot",
                "response_url": result.response_url,
                "catalogue_pagination": getattr(result, "pagination", "unknown"),
                "source_scope": "fogsoft_acceptance_v1" if self.client.acceptance_only and result.pagination in {"more", "terminal"} else None,
            },
        )

    async def fetch_lot(self, external_id: str) -> NormalizedLot:
        return await asyncio.to_thread(self.client.fetch_lot, external_id)

    async def enrich_lot(self, lot: NormalizedLot) -> NormalizedLot:
        detail = await self.fetch_lot(lot.external_id)
        corrected_public_deadline = (self.source_id == UTENDER.source and _corroborate_utender_start(lot, detail))
        for field in ("application_deadline", "auction_at"):
            if field == "application_deadline" and corrected_public_deadline:
                continue
            listed, confirmed = getattr(lot, field), getattr(detail, field)
            if listed is not None and confirmed is not None and listed != confirmed:
                raise ZakazRfSchemaError(f"{self.source_id}: conflicting exact catalogue and detail dates: {field}")
        end = detail.application_deadline or lot.application_deadline
        if detail.application_start_at and end and detail.application_start_at > end:
            raise ZakazRfSchemaError(f"{self.source_id}: contradictory application interval")
        merged = apply_detail(lot, detail, version=self.detail_enrichment_version)
        for key in ("structured_property_classifier", "structured_property_classifier_verified", "lot_number",
                    "utender_procedure_schedule", "utender_procedure_schedule_verified", "utender_asset_composition"):
            if key in detail.raw_data:
                merged.raw_data[key] = detail.raw_data[key]
        return merged

    async def healthcheck(self) -> ConnectorHealth:
        try:
            result = await asyncio.to_thread(self.client.search_page, 1)
        except Exception as exc:
            return ConnectorHealth(
                "degraded", str(exc), {"source": SOURCE_ID}
            )
        status = "ok" if result.items else "degraded"
        return ConnectorHealth(
            status,
            f"matched {len(result.items)} public lot links",
            {
                "source": self.source_id,
                "complete_source_inventory": False,
                "safe_for_archival": False,
                "reconcile_missing": False,
            },
        )


class UtenderReadonlyClient(ZakazRfReadonlyClient):
    site = UTENDER
    acceptance_only = True


class UtenderConnector(ZakazRfConnector):
    """Native public uTender connector; pilot until trusted live proof."""
    source_id = UTENDER.source
    client_type = UtenderReadonlyClient
    detail_enrichment_version = 4
