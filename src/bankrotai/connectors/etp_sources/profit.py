"""Read one canonically identified Profit lot and its explicit Moscow timeline."""
from datetime import datetime, timezone
import hashlib
import re

from bankrotai.business_time import MOSCOW
from bankrotai.connectors.etp_sources.common import (
    SourceSchemaError, _category, _clean, _parse_soup, _status,
)
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_address
from bankrotai.services.price_schedule import active_schedule_period


def _clock(text):
    try:
        return datetime.strptime(text, "%d.%m.%Y %H:%M:%S")
    except ValueError as exc:
        raise SourceSchemaError("Profit clock missing or invalid") from exc


def _amount(text):
    value = text.removesuffix("руб.").replace(" ", "").replace(",", ".")
    if not re.fullmatch(r"\d{1,15}(?:\.\d{1,2})?", value) or float(value) <= 0:
        raise SourceSchemaError("Invalid Profit price")
    return float(value)


def _periods(soup, start, deadline):
    periods: list[dict[str, str | float]] = []
    previous = start
    overlap = False
    gap = False
    for table in soup.select("table"):
        labels = [_clean(x.get_text(" ", strip=True)) for x in table.select("th")]
        if labels[:4] != ["№", "Начало периода", "Окончание периода", "Цена на периоде, руб."]:
            continue
        if periods:
            raise SourceSchemaError("Multiple Profit schedules")
        for row in table.select("tr"):
            cells = [_clean(x.get_text(" ", strip=True)) for x in row.find_all("td", recursive=False)]
            if not cells:
                continue
            if len(cells) != len(labels) or cells[0] != str(len(periods)+1):
                raise SourceSchemaError("Invalid Profit schedule row")
            begin, end = _clock(cells[1]), _clock(cells[2])
            if begin >= end or begin < start or end > deadline:
                raise SourceSchemaError("Invalid Profit period boundaries")
            overlap |= begin < previous
            gap |= begin > previous
            previous = end
            periods.append({"starts_at": begin.replace(tzinfo=MOSCOW).isoformat(),
                            "ends_at": end.replace(tzinfo=MOSCOW).isoformat(),
                            "price": _amount(cells[3]), "source_currency": "RUB",
                            "source_timezone": "Europe/Moscow"})
    if not periods or previous != deadline:
        raise SourceSchemaError("Missing or incomplete Profit schedule")
    # Keep independently labelled dates. A table with overlaps or missing
    # coverage cannot authorize live pricing, next transitions, or expiry.
    return (None if overlap or gap else periods), overlap, gap


def parse_profit(profile, content, url, external_id):
    soup = _parse_soup(content)
    match = profile.lot_url_re.search(url)
    canonical = [x.get("href") for x in soup.select('link[rel="canonical"]')]
    if (canonical != [url] or not match or external_id != "etp-profit.ru:" + "-".join(match.groups())
            or "(МСК)" not in soup.get_text(" ", strip=True)):
        raise SourceSchemaError("Profit lot identity or time zone mismatch")
    fields: dict[str, str] = {}
    for row in soup.select(".table_row"):
        cells = row.find_all("div", recursive=False)
        if len(cells) == 2:
            key, value = [_clean(c.get_text(" ", strip=True)) for c in cells]
            if key in fields and fields[key] != value:
                raise SourceSchemaError("Conflicting Profit labels")
            fields[key] = value
    start = _clock(fields.get("Начало приема заявок", ""))
    deadline = _clock(fields.get("Окончание приема заявок", ""))
    offer = match.group(1) == "otpp"
    auction = None if offer else _clock(fields.get("Прием ценовых предложений", ""))
    title = fields.get("Наименование лота", "")
    kind = fields.get("Тип имущества", "")
    status = _status("Статус торгов по лоту " + fields.get("Статус торгов по лоту", ""))
    native_status = fields.get("Статус торгов по лоту", "").casefold().replace("ё", "е")
    if native_status == "торги по лоту отменены":
        status = "closed"
    elif status == "unknown":
        now = datetime.now(MOSCOW).replace(tzinfo=None)
        if ((offer and native_status == "ожидание начала следующего шага" and deadline > now)
                or (not offer and native_status == "прием заявок окончен" and auction and auction > now)):
            status = "scheduled"
    if not title or status == "unknown":
        raise SourceSchemaError("Unverified Profit subject or status")
    conflict = bool(auction and auction < deadline)
    if start >= deadline or (conflict and status != "closed"):
        raise SourceSchemaError("Invalid Profit application period")
    if conflict:
        # The closed card proves the application window, not a valid bidding time.
        auction = None
    price = _amount(fields.get("Начальная цена продажи имущества", ""))
    schedule_issue = None
    try:
        periods, overlap, gap = _periods(soup, start, deadline) if offer else (None, False, False)
    except SourceSchemaError as exc:
        # A partial timetable cannot drive a price, transition or expiry.
        if str(exc) not in {"Invalid Profit period boundaries", "Missing or incomplete Profit schedule"}:
            raise
        schedule_issue = str(exc)
        periods, overlap, gap = None, False, True
    active = active_schedule_period(periods, now=datetime.now(timezone.utc).replace(tzinfo=None)) if periods else None
    numbers = list(dict.fromkeys(re.findall(r"(?<![\d:])\d{2}:\d{2}:\d{6,7}:\d{1,10}\b", title)))
    return NormalizedLot(
        external_id=external_id, source="etp-profit", source_system=profile.source_id,
        title=title[:500], description=title, category=_category(kind + " " + title),
        address=extract_address(title) if len(numbers) <= 1 else None,
        cadastral_number=numbers[0] if len(numbers) == 1 else None, region_slug=None, region_name=None,
        area=None, vin=None, start_price=price, current_price=float(active[0]) if active else None,
        auction_status=status, application_start_at=start, application_deadline=deadline, auction_at=auction,
        auction_type="public_offer" if offer else "auction", auction_timezone="Europe/Moscow",
        public_offer_schedule=periods, next_price_reduction_at=active[1] if active else None,
        next_interval_price=float(active[2]) if active and active[2] is not None else None,
        source_url=url, lot_url=url, detail_level="detail", platform_name=profile.platform_name,
        platform_code=profile.platform_code, procedure_number=match.group(2),
        raw_data={"detail_identity_verified": True, "detail_external_id": external_id,
                  "detail_evidence_sha256": hashlib.sha256(content).hexdigest(),
                  "cadastral_numbers": numbers, "source_status": fields["Статус торгов по лоту"],
                  "schedule_overlap": overlap, "schedule_gap": gap,
                  "schedule_issue": schedule_issue, "auction_time_conflict": conflict,
                  "detail_enrichment_status": "success", "detail_enrichment_version": 2,
                  "complete_source_inventory": False, "safe_for_archival": False, "reconcile_missing": False})
