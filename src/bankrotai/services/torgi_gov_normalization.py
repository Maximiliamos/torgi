"""Lot-scoped cadastral evidence and Moscow timestamps from official JSON."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from bankrotai.extractors import extract_cadastral_numbers
import re


def apply_export_transaction_scope(lots, scope):
    """A mixed ZK auction family is not proof of a rental transaction.

The explicit contract in the row takes precedence over the request filter.
Keep the original family label separately for provenance.
"""
    for lot in lots:
        raw = dict(lot.raw_data or {})
        original_value = raw.get("raw")
        original = original_value if isinstance(original_value, dict) else {}
        for field, header in (
            ("application_start_at", "Дата и время начала подачи заявок"),
            ("application_deadline", "Дата и время окончания подачи заявок"),
            ("auction_at", "Дата и время начала аукциона"),
        ):
            value = str(original.get(header) or "")
            if re.search(r"\(МСК(?:[+-]\d+)?\)", value, re.I):
                setattr(lot, field, parse_torgi_gov_clock(value))
        if any((lot.application_start_at, lot.application_deadline, lot.auction_at)):
            lot.auction_timezone = "Europe/Moscow"
        # Preserve literal text, without letting generic persistence guess a
        # timezone for a cell whose zone was not established above.
        for alias in ("bidd_end_time", "auction_start_date"):
            if alias in raw:
                raw["export_" + alias] = raw.pop(alias)
        lot.deposit_amount = raw.get("deposit")
        lot.auction_step_amount = raw.get("auction_step")
        lot.notice_number = raw.get("notice_number") or None
        attributes = str(raw.get("additional_attributes") or "")
        contract = re.search(r"вид\s+договора\s*[:–—-]?\s*договор(?:а)?\s+(аренды|купли[-–—\s]+продажи)", attributes, re.I)
        transaction = ("RENT" if contract[1].casefold() == "аренды" else "SALE") if contract else str(scope or "").upper()
        if transaction in {"SALE", "RENT", "RENTAL", "LEASE"}:
            raw["bidding_type"] = raw.get("bidding_type") or raw.get("trade_type")
            raw["trade_type"] = raw["typeTransaction"] = transaction
        lot.raw_data = raw


def collect_torgi_gov_cadastres(payload: dict[str, Any], text: str) -> list[str]:
    wanted = {"cadastralnumbers", "cadastralnumber", "cadnumber", "cadnumbers"}
    found: list[str] = []

    def append(value: Any) -> None:
        if isinstance(value, dict):
            for child in value.values():
                append(child)
        elif isinstance(value, list):
            for child in value:
                append(child)
        elif value is not None:
            found.extend(extract_cadastral_numbers(str(value)))

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if str(key).casefold() in wanted:
                    append(child)
                else:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    found.extend(extract_cadastral_numbers(text))
    return list(dict.fromkeys(found))


def parse_torgi_gov_clock(value: Any) -> datetime | None:
    """A civil date alone does not prove that an event takes place at midnight."""
    if not isinstance(value, datetime) and not re.fullmatch(
        r"(?:\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:[.,]\d+)?)?(?:Z|[+-]\d\d:?\d\d)?"
        r"|\d\d\.\d\d\.\d{4}\s+\d{1,2}:\d\d(?::\d\d)?)(?:\s*\(МСК(?:[+-]\d{1,2})?\))?",
        str(value or "").strip(), re.I,
    ):
        return None
    return parse_torgi_gov_date(value)


GIS_SOURCE = "torgi.gov.ru"
GIS_TIMING_KEY = "gis_exact_timing_v1"
GIS_CLOCK_FIELDS = ("application_start_at", "application_deadline", "auction_at")
GIS_NO_AUCTION_KINDS = frozenset({"notice", "minimum_price", "public_offer"})


def torgi_gov_root_identity(payload: dict) -> str | None:
    """Do not let an ID nested in recommendations authenticate a detail."""
    scalars = {str(value) for key in ("id", "lotCardId", "lotId", "lotIdentifier")
               if isinstance(value := payload.get(key), (str, int)) and not isinstance(value, bool)
               and re.fullmatch(r"[0-9]+_[0-9]+", str(value))}
    notice, number = str(payload.get("noticeNumber", "")), str(payload.get("lotNumber", ""))
    if re.fullmatch(r"[0-9]{20}", notice) and re.fullmatch(r"[1-9][0-9]*", number):
        scalars.add(f"{notice}_{number}")
    return next(iter(scalars)) if len(scalars) == 1 else None


def _schedule_scopes(payload: dict, external_id: str) -> list[dict]:
    notice = payload.get("notice")
    match = re.fullmatch(r"torgi_gov:(\d{20})_\d+", external_id)
    if isinstance(notice, dict) and match and str(notice.get("noticeNumber", "")) == match[1]:
        return [payload, notice]
    return [payload]


def torgi_gov_form(payload: dict, external_id: str):
    return next((scope["biddForm"] for scope in _schedule_scopes(payload, external_id)
                 if scope.get("biddForm")), None)


def gis_form_kind(form) -> str | None:
    from bankrotai.services.linked_timing import form_kind

    if isinstance(form, dict) and form.get("code") in ("EA", "EK"):
        return "auction"
    return form_kind(form)


def torgi_gov_form_label(payload: dict, external_id: str) -> str | None:
    value = torgi_gov_form(payload, external_id)
    if isinstance(value, dict):
        value = value.get("name") or value.get("code")
    return value if isinstance(value, str) else None


def torgi_gov_exact_timing(lot) -> dict:
    raw = lot.raw_data
    payload = raw.get("raw")
    if not isinstance(payload, dict):
        return {}
    kind = gis_form_kind(torgi_gov_form(payload, lot.external_id))
    return {
        "source_system": GIS_SOURCE, "external_id": lot.external_id, "kind": kind,
        "fields": {field: value.isoformat() for field in GIS_CLOCK_FIELDS
                   if (value := getattr(lot, field)) is not None},
        "conflicts": raw.get("date_conflicts", []),
    }


def gis_timing_receipt(source_system: str, external_id: str | None, raw: dict) -> dict:
    value = raw.get(GIS_TIMING_KEY)
    if (source_system == GIS_SOURCE and isinstance(external_id, str) and external_id
            and isinstance(value, dict)
            and value.get("source_system") == source_system and value.get("external_id") == external_id
            and isinstance(value.get("fields"), dict) and isinstance(value.get("conflicts"), list)):
        return value
    return {}


def torgi_gov_root_status(payload: dict):
    for key in ("lotStatus", "status", "statusCode", "lotStatusName", "statusName", "state"):
        value = payload.get(key)
        if isinstance(value, dict):
            value = value.get("code") or value.get("name") or value.get("label")
        if isinstance(value, str) and value.strip():
            return value
    return ""


def torgi_gov_schedule(payload: dict, *, external_id: str) -> tuple[dict, dict, set[str]]:
    """Read lot-level clocks and only an explicitly bound nested notice."""
    fields = {
        "application_start_at": ("biddStartTime", "applicationStartDate"),
        "application_deadline": ("biddEndTime", "biddEndDate", "applicationEndDate", "applicationsEndDate"),
        "auction_at": ("auctionStartDate", "biddingDate", "tradeDate"),
    }
    values: dict = {}
    literal: dict = {}
    conflicts: set[str] = set()
    scopes = _schedule_scopes(payload, external_id)
    form = torgi_gov_form(payload, external_id)
    if (isinstance(form, dict) and form.get("code") == "EK"
            and torgi_gov_root_identity(payload) == external_id.removeprefix("torgi_gov:")):
        # The competition clock is a named notice attribute, not the result date.
        for scope in list(scopes):
            attributes = scope.get("noticeAttributes")
            for entry in attributes if isinstance(attributes, list) else ():
                if (isinstance(entry, dict) and entry.get("code") == "DA_auctionStartDate_EK(178)"
                        and entry.get("fullName") == "Дата и время проведения конкурса"):
                    scopes.append({"auctionStartDate": entry.get("value")})
    for field, aliases in fields.items():
        clocks: set[datetime] = set()
        for scope in scopes:
            for alias in aliases:
                value = scope.get(alias)
                if value not in (None, ""):
                    literal.setdefault(field, value)
                parsed = parse_torgi_gov_clock(value)
                if parsed is not None:
                    clocks.add(parsed)
        values[field] = next(iter(clocks)) if len(clocks) == 1 else None
        if len(clocks) > 1:
            conflicts.add(field)
    kind = gis_form_kind(torgi_gov_form(payload, external_id))
    start, end, auction = values.values()
    if start and end and start > end:
        conflicts.update(("application_start_at", "application_deadline"))
    if kind == "auction" and auction and end and auction < end:
        conflicts.add("auction_at")
    for field in conflicts:
        values[field] = None
    if kind in GIS_NO_AUCTION_KINDS:
        values["auction_at"] = None
    return values, literal, conflicts


def parse_torgi_gov_date(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        labelled = re.fullmatch(r"(.+?)\s*\(МСК([+-]\d{1,2})?\)", text, re.I)
        if labelled:
            shift = int(labelled[2] or 0)
            if abs(shift) > 12:
                return None
            parsed_labelled = parse_torgi_gov_date(labelled[1].strip())
            return parsed_labelled - timedelta(hours=shift) if parsed_labelled is not None else None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            for pattern in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
                try:
                    parsed = datetime.strptime(text[:19], pattern)
                    break
                except ValueError:
                    continue
            else:
                return None
    return parsed.astimezone(ZoneInfo("Europe/Moscow")).replace(tzinfo=None) if parsed.tzinfo is not None else parsed


# GIS publishes large asset descriptions in place of its structured address
# field. Restrict these fallbacks to an explicitly identified single asset.
_GIS_ASSET_LOCATION = re.compile(
    r"(?<!\w)(?:местонахождение|с\s+описанием\s+местоположения)"
    r"\s*[:–—]\s*",
    re.I,
)
_GIS_NON_ADDRESS_TAIL = re.compile(
    r"(?:[.,;]\s*|\s+)(?=(?:"
    r"собственник(?:и)?\s+имущества\b|ссылка\s+на\s+(?:объект|инвестиционный)\b|"
    r"в\s+составе\s*:|кадастров(?:ый|ые)\s+номер(?:а)?\s*[:–—])|"
    r"\(?https?://)",
    re.I,
)
_GIS_RELATIVE_HOUSE = re.compile(r"\b(?:за\s+домом|в\s+районе\s+дома)\s+\d+[а-яё]?(?!\w)", re.I)


def gis_location_from_single_asset(
    *, title: str, description: str, cadastral_number: str | None,
) -> str | None:
    """Recover a missing GIS address from a single asset's location label.

    Do not turn links, town names, or seller/venue text into a property
    address. A relative land landmark stays a relative landmark.
    """
    from bankrotai.regions import region_code_from_cadastral_number, region_code_from_text
    from bankrotai.services.geo_feature_precision import expected_locality_name, property_number, property_street

    cad_region = region_code_from_cadastral_number(cadastral_number)
    if not cad_region:
        return None
    candidates: set[str] = set()
    for text in (title, description):
        labels = list(_GIS_ASSET_LOCATION.finditer(text))
        if not labels:
            continue
        if len(labels) != 1:
            return None
        address = normalize_torgi_gov_property_address(
            text[labels[0].end():], cadastral_number=cadastral_number,
        )
        if (not address or len(address) > 350 or region_code_from_text(address) != cad_region
                or not expected_locality_name(address) or not property_street(address)
                or not (property_number(address) or _GIS_RELATIVE_HOUSE.search(address))):
            continue
        candidates.add(address)
    return next(iter(candidates)) if len(candidates) == 1 else None


def normalize_torgi_gov_property_address(address: str | None, *, cadastral_number: str | None) -> str | None:
    """Keep the specific property tail of a duplicated administrative address."""
    from bankrotai.extractors import strip_property_address_nonlocation_tail
    from bankrotai.regions import region_code_from_cadastral_number, region_code_from_text
    from bankrotai.services.geo_feature_precision import expected_locality_name, property_number, property_street

    address = strip_property_address_nonlocation_tail(address)
    if address:
        address = _GIS_NON_ADDRESS_TAIL.split(address, maxsplit=1)[0].strip(" ,.;:-–—(") or None
    if not address or not cadastral_number:
        return address
    parts = re.split(r"\bРоссийская\s+Федерация\b", address, maxsplit=1, flags=re.I)
    if not cadastral_number or len(parts) != 2 or not parts[0].strip():
        return address
    prefix, suffix = parts
    tail = "Российская Федерация" + suffix
    # A numbered property or street in the prefix may denote a second asset.
    if property_number(prefix) or property_street(prefix) or not expected_locality_name(tail):
        return address
    region = region_code_from_text(tail)
    if not region or region != region_code_from_cadastral_number(cadastral_number):
        return address
    return tail.strip()
