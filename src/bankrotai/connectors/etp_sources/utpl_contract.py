"""Fail-closed UTPL individual-lot extraction.

Only the provider's numbered individual-lot section may supply identity,
prices, status and property fields. Procedure headers, deposits, auction steps
and public-offer schedule rows are never reused as lot values.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from datetime import datetime
from typing import TypedDict
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup


class UtplLotSchemaError(ValueError):
    pass


class UtplDetailFields(TypedDict):
    lot_number: str
    procedure_number: str | None
    auction_type: str | None
    title: str
    category: str
    classifier: str | None
    property_kinds: tuple[str, ...]
    initial_price: float | None
    current_price: float | None
    source_status_text: str | None
    cadastral_number: str | None
    area: float | None
    vin: str | None
    address: str | None
    application_start: datetime | None
    application_deadline: datetime | None
    auction_at: datetime | None


class UtplParsedDetail(UtplDetailFields):
    external_id: str
    status: str
    structured_classifier_verified: bool
    property_classification_verified: bool
    production_enabled: bool
    safe_for_reconciliation: bool


_SPACE = re.compile(r"\s+")
_CADASTRAL = re.compile(r"(?<!\d)\d{2}:\d{1,3}:\d{5,9}:\d{1,9}(?!\d)")
_AREA = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:кв\.?\s*м|м[²2])", re.I)
_VIN = re.compile(r"(?<![A-Z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])", re.I)


def _text(value: str) -> str:
    return _SPACE.sub(" ", value.replace("\xa0", " ")).strip()


def _datetime_after(section: str, label: str) -> datetime | None:
    match = re.search(
        label + r"\s*[:：]\s*(\d{2}\.\d{2}\.\d{4}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)",
        section,
        re.I,
    )
    if match is None:
        return None
    raw = match.group(1)
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    return None


def _amount(section: str, label: str) -> float | None:
    match = re.search(
        r"(?<![\w])" + label
        + r"\s*[:：]\s*(\d[\d\s\u00a0\u202f]*?(?:[.,]\d{1,2})?)"
        + r"(?=\s*(?:Дата|Начальная цена|Текущая цена|Порядок|Тип снижения|"
          r"Шаг|Сведения об имуществе|Классификатор ЕФРСБ|$))",
        section,
        re.I,
    )
    if match is None:
        return None
    raw = re.sub(r"[\s\u00a0\u202f]", "", match.group(1)).replace(",", ".")
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        return None
    if not amount.is_finite() or not Decimal(0) < amount < Decimal("1e15"):
        return None
    return float(amount)


def _structured_property_kinds(classifier: str, lot_text: str) -> tuple[str, ...]:
    source = classifier.lower()
    lot_lower = lot_text.lower()
    kinds: list[str] = []
    if re.search(
        r"прав[ао]\s+требован|уступк\w*\s+требован|дебитор",
        source + " " + lot_lower,
        re.I,
    ):
        kinds.append("receivables")
    if re.search(r"аренд|право пользования", source, re.I) or re.search(
        r"право\s+аренды|право\s+пользования", lot_lower, re.I
    ):
        kinds.append("lease")
    if re.search(r"земельн|земл[ия]|участк", source, re.I) or re.search(
        r"земельн\w*\s+участ", lot_lower, re.I
    ):
        kinds.append("land")
    real_estate_pattern = (
        r"недвижим|жил\w*\s+(?:здани|помещ)|нежил\w*|квартир|помещен|"
        r"здани|сооружен|незавершенн\w*\s+строительств|гараж"
    )
    if re.search(real_estate_pattern, source, re.I) or re.search(
        r"\b(?:здание|сооружение|нежилое помещение|жилой дом|квартира)\b",
        lot_lower,
        re.I,
    ):
        kinds.append("real_estate")
    if re.search(r"автомоб|транспорт|воздушн\w*\s+суд|самолет|прицеп", source, re.I) or re.search(
        r"\b(?:автомобиль|транспортное средство|прицеп)\b|\bVIN\s*[:№]",
        lot_text,
        re.I,
    ):
        kinds.append("vehicle")
    if re.search(
        r"машин|оборудован|специализированн\w*\s+техник|станок|подъемн",
        source,
        re.I,
    ) or re.search(
        r"\b(?:оборудование|станок|подъемник|топливораздаточн\w*\s+колонк|"
        r"резервуар|компрессор)\b",
        lot_lower,
        re.I,
    ):
        kinds.append("equipment")
    if re.search(r"товарн\w*\s+знак|интеллектуальн|патент", source, re.I):
        kinds.append("intellectual_property")
    return tuple(dict.fromkeys(kinds))


def _domain_category(kinds: tuple[str, ...], title: str) -> str:
    if "receivables" in kinds:
        return "receivables"
    if "real_estate" in kinds:
        return "real_estate"
    if "lease" in kinds:
        return "other"
    if "land" in kinds:
        return "land"
    if "vehicle" in kinds:
        return "vehicle"
    lowered = title.lower()
    if re.search(r"прав[оа]\s+требован|дебитор", lowered):
        return "receivables"
    if re.search(r"аренд|право пользования", lowered):
        return "other"
    if re.search(r"земельн|участок|кадастров", lowered):
        return "land"
    if re.search(r"квартир|помещен|здани|сооружен|жилой дом", lowered):
        return "real_estate"
    if re.search(r"автомоб|транспорт|vin", lowered):
        return "vehicle"
    return "other"


def parse_utpl_detail_fields(html: str | bytes) -> UtplDetailFields:
    soup = BeautifulSoup(html, "html.parser")
    full_text = _text(soup.get_text(" ", strip=True))
    sections = list(re.finditer(r"Информация о лоте\s*№\s*(\d+)\b", full_text, re.I))
    if len(sections) != 1:
        raise UtplLotSchemaError("UTPL requires exactly one individual lot section")

    section = full_text[sections[0].end():]
    number = sections[0].group(1)
    explicit_number = re.search(r"\bНомер:\s*(\d+)\b", section)
    if explicit_number and int(explicit_number.group(1)) != int(number):
        raise UtplLotSchemaError("UTPL lot section number mismatch")

    name = re.search(
        r"\bНаименование:\s*(.+?)\s*(?=Дата\s+(?:начала|окончания|проведения|подведения)|"
        r"Статус:|Текущая цена|Начальная цена|Порядок оформления)",
        section,
        re.I,
    )
    if name is None or len(name.group(1).strip()) < 6:
        raise UtplLotSchemaError("UTPL individual lot name unverified")
    title = _text(name.group(1))

    summary = section.split("Порядок оформления участия", 1)[0]
    initial = _amount(summary, r"Начальная цена,?\s*руб\.?")
    current = _amount(summary, r"Текущая цена,?\s*руб\.?")
    status_match = re.search(
        r"\bСтатус:\s*(.+?)\s*(?=Дата\s+(?:начала|окончания|проведения|подведения|"
        r"завершения)|Текущая цена|Начальная цена|Порядок оформления)",
        summary,
        re.I,
    )

    classifier_match = re.search(
        r"Классификатор ЕФРСБ:\s*(.{1,350}?)(?=Интервалы снижения цены|"
        r"Обеспечение заявки|Шаг,\s*%|Документы|$)",
        section,
        re.I,
    )
    classifier = _text(classifier_match.group(1)) if classifier_match else ""

    asset_match = re.search(
        r"Сведения об имуществе должника[^:]*:\s*(.{1,3000}?)(?=Классификатор ЕФРСБ:|"
        r"Интервалы снижения цены|Обеспечение заявки|Документы|$)",
        section,
        re.I,
    )
    asset_text = _text(asset_match.group(1)) if asset_match else title
    lot_text = _text(title + " " + asset_text)

    kinds = _structured_property_kinds(classifier, lot_text)
    category = _domain_category(kinds, title)

    cadastral_match = _CADASTRAL.search(lot_text)
    area_match = _AREA.search(lot_text)
    vin_match = _VIN.search(lot_text)
    address_match = re.search(
        r"\b(?:адрес(?:\s+(?:объекта|расположения))?|местоположение)\s*:\s*"
        r"(.{5,300}?)(?=\s+(?:кадастров|площад|назначение|вид права|"
        r"Классификатор)|$)",
        lot_text,
        re.I,
    )
    procedure_matches = list(re.finditer(
        r"Информация\s+(об\s+аукционе|о\s+конкурсе|о\s+публичном\s+предложении)"
        r"\s*№\s*(\d+)\b", full_text[:sections[0].start()], re.I,
    ))
    procedure_match = procedure_matches[0] if len(procedure_matches) == 1 else None
    from bankrotai.connectors.etp_sources.public_offer_period import application_period
    form = {"об аукционе": "Аукцион", "о конкурсе": "Конкурс",
            "о публичном предложении": "Публичное предложение"}.get(
                _text(procedure_match.group(1)).casefold() if procedure_match else "", None)
    period = application_period(soup) if form == "Публичное предложение" else None

    return {
        "lot_number": number,
        "procedure_number": procedure_match.group(2) if procedure_match else None,
        "auction_type": form,
        "title": title,
        "category": category,
        "classifier": classifier or None,
        "property_kinds": kinds,
        "initial_price": initial,
        "current_price": current,
        "source_status_text": _text(status_match.group(1)) if status_match else None,
        "cadastral_number": cadastral_match.group(0) if cadastral_match else None,
        "area": float(area_match.group(1).replace(",", ".")) if area_match else None,
        "vin": vin_match.group(0).upper() if vin_match else None,
        "address": _text(address_match.group(1)) if address_match else None,
        "application_start": period[0] if period else _datetime_after(
            section, r"Дата начала представления заявок на участие"
        ),
        "application_deadline": period[1] if period else _datetime_after(
            section, r"Дата окончания представления заявок на участие"
        ),
        "auction_at": None if form == "Публичное предложение" else _datetime_after(section, r"Дата проведения"),
    }




def utpl_next_postback(html: str | bytes, current_page: int) -> tuple[str, str] | None:
    """Return only a provider-supplied postback for the next catalogue page.

    UTPL pagers show numeric links in blocks of ten. At a block boundary the
    next page can be exposed only through a forward control. The function never
    synthesizes an ASP.NET target; it accepts a literal postback present in HTML.
    """
    soup = BeautifulSoup(html, "html.parser")
    anchors = list(soup.select("a[href]"))

    def parsed(anchor) -> tuple[str, str] | None:
        href = str(anchor.get("href") or "")
        match = re.search(
            r"__doPostBack\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]*)['\"]\s*\)",
            href,
        )
        if match is None:
            return None
        return match.group(1), match.group(2)

    wanted = str(current_page + 1)
    for anchor in anchors:
        if _text(anchor.get_text(" ", strip=True)) == wanted:
            value = parsed(anchor)
            if value is not None:
                return value

    for anchor in anchors:
        if _text(anchor.get_text(" ", strip=True)).lower() in {
            ">>", "»", "›", "далее", "следующая"
        }:
            value = parsed(anchor)
            if value is not None:
                return value
    return None

def normalize_utpl_status(value: str | None) -> str:
    """Map only explicit official UTPL lot-state labels; never infer from dates."""
    if value is None:
        return "unknown"
    label = _text(value).lower().replace("ё", "е")
    exact = {
        "прием заявок": "active",
        "извещение опубликовано": "scheduled",
        "не состоялся": "closed",
        "не состоялись": "closed",
        "окончен": "closed",
        "торги завершены": "closed",
        "отменен": "closed",
        "отменен организатором": "closed",
        "приостановлен": "paused",
    }
    return exact.get(label, "unknown")


SOURCE_ID = "utpl.ru"
CATALOGUE_URL = "https://bankrupt.utpl.ru/public/purchases-all/"
PRODUCTION_ENABLED = False
SAFE_FOR_RECONCILIATION = False
_DETAIL_PATH = re.compile(
    r"/public/(?P<sale_type>auctions|contests|public-offers)/lots/view/(?P<detail_id>\d+)/?\Z",
    re.I,
)


class UtplCatalogueLot(TypedDict):
    external_id: str
    detail_url: str
    detail_id: str
    sale_type: str
    procedure_number: str | None
    lot_number: str | None
    title: str
    initial_price: float | None
    current_price: float | None
    source_status_text: str | None
    property_classification_verified: bool


def canonical_detail_identity(url: str) -> tuple[str, str, str]:
    """Validate a first-party canonical lot URL and return sale type/id/external_id."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "bankrupt.utpl.ru"
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise UtplLotSchemaError("UTPL detail URL is not canonical first-party HTTPS")
    match = _DETAIL_PATH.fullmatch(parsed.path)
    if match is None:
        raise UtplLotSchemaError("UTPL detail URL is not an individual lot URL")
    sale_type = match.group("sale_type").lower()
    detail_id = match.group("detail_id")
    return sale_type, detail_id, f"{SOURCE_ID}:{sale_type}-{detail_id}"


def verify_detail_identity(detail_url: str, external_id: str | None = None) -> str:
    """Return canonical external ID and fail closed on a requested-ID mismatch."""
    _sale_type, _detail_id, canonical = canonical_detail_identity(detail_url)
    if external_id is not None and external_id != canonical:
        raise UtplLotSchemaError("UTPL requested lot ID does not match individual detail URL")
    return canonical


def validate_sequential_page_state(*, requested_page: int, last_page: int | None) -> None:
    """UTPL ASP.NET state after page 2 must come from the immediately prior page."""
    if requested_page < 1:
        raise UtplLotSchemaError("UTPL page must be positive")
    if requested_page > 2 and last_page != requested_page - 1:
        raise UtplLotSchemaError("UTPL pagination requires sequential provider state")


def is_terminal_page(html: str | bytes, current_page: int) -> bool:
    return utpl_next_postback(html, current_page) is None


def _numeric_cell(value: str) -> float | None:
    cleaned = _text(value)
    cleaned = re.sub(r"(?:₽|руб(?:\.|лей)?)$", "", cleaned, flags=re.I).strip()
    cleaned = re.sub(r"[\s\u00a0\u202f]", "", cleaned)
    if not re.fullmatch(r"\d{1,14}(?:[.,]\d{1,2})?", cleaned):
        return None
    try:
        amount = Decimal(cleaned.replace(",", "."))
    except InvalidOperation:
        return None
    if not amount.is_finite() or not Decimal(0) < amount < Decimal("1e15"):
        return None
    return float(amount)


def _table_headings(row) -> list[str]:
    table = row.find_parent("table")
    if table is None:
        return []
    for candidate in table.select("tr"):
        headers = candidate.find_all("th", recursive=False)
        if headers:
            return [_text(h.get_text(" ", strip=True)).lower() for h in headers]
    return []


def parse_utpl_catalogue_page(html: str | bytes, *, page: int = 1) -> list[UtplCatalogueLot]:
    """Parse only canonical individual-lot rows from a UTPL catalogue document.

    Catalogue text is deliberately not used to claim property classification:
    structured EFРСБ classification belongs to individual detail.
    """
    if page < 1:
        raise UtplLotSchemaError("UTPL page must be positive")
    soup = BeautifulSoup(html, "html.parser")
    rows: dict[str, UtplCatalogueLot] = {}
    for anchor in soup.select("a[href]"):
        absolute = urljoin(CATALOGUE_URL, str(anchor.get("href") or "").strip())
        try:
            sale_type, detail_id, external_id = canonical_detail_identity(absolute)
        except UtplLotSchemaError:
            continue
        row = anchor.find_parent("tr")
        if row is None:
            continue
        cells = row.find_all("td", recursive=False)
        headings = _table_headings(row)
        values = [_text(cell.get_text(" ", strip=True)) for cell in cells]
        by_heading = {
            headings[i]: values[i]
            for i in range(min(len(headings), len(values)))
        }

        title = _text(anchor.get_text(" ", strip=True))
        if len(title) < 4:
            title = max(values, key=len, default="")
        initial = None
        current = None
        status = None
        procedure = None
        lot_number = None
        for heading, value in by_heading.items():
            if re.search(r"начальн\w*\s+цен|цена\s+лот", heading, re.I):
                initial = _numeric_cell(value)
            elif re.search(r"текущ\w*\s+цен", heading, re.I):
                current = _numeric_cell(value)
            elif "статус" in heading:
                status = value or None
            elif re.search(r"(?:номер|№).*?(?:процедур|торг|извещ)", heading, re.I):
                m = re.search(r"\b([0-9]{4,12})\b", value)
                procedure = m.group(1) if m else value or None
            elif re.search(r"(?:номер|№).*?лот|лот.*?(?:номер|№)", heading, re.I):
                m = re.search(r"\b(\d{1,5})\b", value)
                lot_number = m.group(1) if m else None

        if external_id in rows:
            previous = rows[external_id]
            if previous["detail_url"] != absolute:
                raise UtplLotSchemaError("UTPL conflicting catalogue identity")
            continue
        rows[external_id] = {
            "external_id": external_id,
            "detail_url": absolute,
            "detail_id": detail_id,
            "sale_type": sale_type,
            "procedure_number": procedure,
            "lot_number": lot_number,
            "title": title,
            "initial_price": initial,
            "current_price": current,
            "source_status_text": status,
            "property_classification_verified": False,
        }
    return list(rows.values())


def parse_utpl_detail(
    detail_url: str,
    html: str | bytes,
    *,
    external_id: str | None = None,
) -> UtplParsedDetail:
    """Complete source-specific detail contract with verified per-lot identity."""
    canonical = verify_detail_identity(detail_url, external_id)
    sale_type, _, _ = canonical_detail_identity(detail_url)
    fields = parse_utpl_detail_fields(html)
    expected_form = {"auctions": "Аукцион", "contests": "Конкурс", "public-offers": "Публичное предложение"}[sale_type]
    if fields["auction_type"] is not None and fields["auction_type"] != expected_form:
        raise UtplLotSchemaError("UTPL procedure form contradicts individual lot route")
    return {
        "external_id": canonical,
        **fields,
        "status": normalize_utpl_status(fields["source_status_text"]),
        "structured_classifier_verified": fields["classifier"] is not None,
        "property_classification_verified": bool(fields["property_kinds"]),
        "production_enabled": PRODUCTION_ENABLED,
        "safe_for_reconciliation": SAFE_FOR_RECONCILIATION,
    }
