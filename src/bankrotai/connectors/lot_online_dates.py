"""Dates from an explicitly linked RAD primary lot, never similar products."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from bankrotai.business_time import to_moscow_datetime

PRIMARY_HOSTS = frozenset({"rad.lot-online.ru", "lease.lot-online.ru", "land.lot-online.ru", "arrested.lot-online.ru", "privatization.lot-online.ru", "bankruptcy.lot-online.ru", "sales.lot-online.ru"})


def rad_minimum_price_form(value: object) -> bool:
    return isinstance(value, str) and " ".join(value.casefold().split()) == "продажа по минимально допустимой цене"


def rad_no_separate_auction(value: object) -> bool:
    if rad_minimum_price_form(value):
        return True
    return isinstance(value, str) and bool(re.search(r"\bпубличн\w*\s+предложен\w*\b", value, re.I))


_CATALOGUE_CLOCK = re.compile(
    r"(?<!\d)(?P<day>\d{1,2})(?P<sep>[./-])(?P<month>\d{1,2})(?P=sep)(?P<year>\d{4})"
    r"\.?\s*(?:г\.)?(?:[\s,]+(?:в\s+)?|\s*в\s+)(?P<hour>\d{1,2})"
    r"(?::(?P<min>\d{2})(?::(?P<sec>\d{2}))?(?![\d:])"
    r"|\s*ч(?:ас(?:а|ов)?)?\.?\s*[:.]?\s*(?P<word_min>\d{2})\s*мин\b\.?)",
    re.I,
)
_CATALOGUE_ZONE = re.compile(
    r"\s*\(?\s*(?:(МСК|MCK|MSK|UTC|GMT)(?![А-ЯA-Z])\s*(?:([+-])\s*(\d{1,2})(?::(\d{2}))?)?"
    r"|([+-])(\d{2}):?(\d{2})(?!\d)|(Z)(?![A-Z])|московское\s+время)\s*\)?",
    re.I,
)

_UNBOUND_ZONE = re.compile(
    r"\s*\(?\s*(?:по\s+)?(?:местн\w*\s+врем\w*|"
    r"врем\w*\s+(?:местн\w*|площадк\w*|организатор\w*|региона)|"
    r"(?:CET|CEST|EET|EEST|EST|EDT|PST|PDT|YEKT|NOVT|OMST|VLAT|MAGT|YAKT|SAKT|KAMT|SAMT)\b)",
    re.I,
)


def catalogue_clocks(value: str | None) -> list[datetime]:
    """Read explicit RAD catalogue clocks in provider order, never sort a range."""
    if not value:
        return []
    found: list[datetime] = []
    for match in _CATALOGUE_CLOCK.finditer(value):
        try:
            date = datetime(int(match["year"]), int(match["month"]), int(match["day"]), int(match["hour"]),
                            int(match["min"] or match["word_min"]), int(match["sec"] or 0))
            tail = value[match.end():]
            zone = _CATALOGUE_ZONE.match(tail)
            if zone:
                name, sign, hour, minute, numeric_sign, numeric_hours, numeric_minutes, zulu = zone.groups()
                if re.match(r"\s*[+-]\s*\d{1,2}:?\d{2}(?![.\d])|\d|:", tail[zone.end():]):
                    return []  # malformed declared zone
                offset = 0 if numeric_sign or zulu or (name and name.upper() in {"UTC", "GMT"}) else 180
                if sign or numeric_sign:
                    h, m = int(hour or numeric_hours or 0), int(minute or numeric_minutes or 0)
                    if h > 14 or m >= 60 or (h == 14 and m):
                        return []
                    offset += (60 * h + m) * (-1 if (sign or numeric_sign) == "-" else 1)
                if abs(offset) > 840:
                    return []
                exact = to_moscow_datetime(date.replace(tzinfo=timezone(timedelta(minutes=offset))))
                assert exact is not None
                date = exact
            elif _UNBOUND_ZONE.match(tail):
                return []
            elif re.match(r"\s*\(?\s*(?:[+-]\s*\d{1,2}:?\d{2}(?![.\d])|МСК|MCK|MSK|UTC|GMT|Z\b)", tail, re.I):
                return []
        except ValueError:
            return []
        found.append(date)
    return found


def catalogue_interval_clocks(value: str) -> list[datetime]:
    """A documented start–end range, not simply two clocks in adjacent prose."""
    matches = list(_CATALOGUE_CLOCK.finditer(value))
    if len(matches) != 2:
        return []
    boundary = value[matches[0].end():matches[1].start()]
    if zone := _CATALOGUE_ZONE.match(boundary):
        boundary = boundary[zone.end():]
    if not re.fullmatch(r"\s*(?:[-–—]|до|по)\s*", boundary, re.I):
        return []
    values = catalogue_clocks(value)
    return values if len(values) == 2 and values[0] <= values[1] else []


def catalogue_publication_id(url: object) -> str | None:
    """Extract the exact catalogue ID; never qualify another route's HTTP error."""
    if not isinstance(url, str) or len(url) > 1024:
        return None
    try:
        split = urlsplit(url)
        query = parse_qs(split.query, keep_blank_values=True, max_num_fields=16)
    except ValueError:
        return None
    if split.scheme != "https" or split.netloc != "catalog.lot-online.ru" or split.fragment:
        return None
    values = query.get("product_id", [])
    if match := re.fullmatch(r"/lot/([1-9][0-9]{0,19})/?", split.path):
        return match[1] if values in ([], [match[1]]) else None
    if (split.path == "/index.php" and query.get("dispatch") == ["products.view"]
            and len(values) == 1 and re.fullmatch(r"[1-9][0-9]{0,19}", values[0])):
        return values[0]
    return None


def checked_primary_url(url: str) -> tuple[str, str] | None:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme != "https" or parsed.hostname not in PRIMARY_HOSTS or parsed.username or parsed.password
            or parsed.path != "/lot/details.html" or port not in (None, 443)):
        return None
    ids = parse_qs(parsed.query).get("lotId", [])
    if len(ids) != 1 or re.fullmatch(r"[0-9]{1,20}", ids[0]) is None:
        return None
    return f"https://{parsed.hostname}/lot/details.html?lotId={ids[0]}", ids[0]


def primary_lot_url(own_product_form) -> str | None:
    links = {checked[0] for anchor in own_product_form.select("a[href]")
             if (checked := checked_primary_url(str(anchor.get("href") or ""))) is not None}
    return next(iter(links)) if len(links) == 1 else None


def embedded_timeline(document):
    """The rendered catalogue embeds another portal outside the product form."""
    roots = document.select("#lotAjax")
    if len(roots) != 1:
        return None
    root = roots[0]
    ids = {identity for script in root.select("script:not([src])")
           for identity in re.findall(r"(?m)^\s*options\.lot_id\s*=\s*(\d+)\s*;", script.get_text())}
    blocks = root.select("#lot_activity_block")
    if len(ids) != 1 or len(blocks) != 1:
        return None
    result = {}
    for group in blocks[0].select(".auction_request.dates"):
        label = group.select_one(".ty-control-group__label")
        item = group.select_one(".ty-control-group__item")
        if not label or not item:
            continue
        key = label.get_text(" ", strip=True).casefold().replace("ё", "е")
        if key not in {"прием заявок", "время проведения"}:
            continue
        text = item.get_text(" ", strip=True)
        if key in result or not re.search(r"\((?:MCK|МСК|MSK)\)\s*-?\s*$", text, re.I):
            return None
        dates = catalogue_interval_clocks(text)
        if not dates or dates[0] >= dates[1]:
            return None
        result[key] = dates
    return next(iter(ids)), result


def parse_primary_dates(content: bytes, url: str) -> dict:
    checked = checked_primary_url(url)
    if checked is None:
        raise ValueError("Unverified primary RAD lot URL")
    if len(content) > 2_000_000:
        raise ValueError("Primary RAD lot HTML exceeds safety limit")
    document = BeautifulSoup(content, "lxml")
    identity = document.select("input#l_id[value]")
    if len(identity) != 1 or identity[0].get("value") != checked[1]:
        raise ValueError("Primary RAD lot identity differs from owned catalogue link")

    def clock(*markers):
        dates = set()
        for marker in markers:
            nodes = document.select("#" + marker)
            if len(nodes) > 1:
                raise ValueError("Repeated primary RAD timeline marker")
            row = nodes[0].find_parent("tr") if nodes else None
            if row is None:
                continue
            cells = row.find_all("td", recursive=False)
            value = cells[-1].get_text(" ", strip=True) if cells else ""
            # The primary portal labels these wall clocks explicitly as MSK.
            zone = re.search(r"\((?:МСК|MCK|MSK)([+-]\d{1,2})?\)", value, re.I)
            if zone is None or abs(int(zone[1] or 0)) > 12:
                continue
            matches = re.findall(r"\b(\d{2}[./]\d{2}[./]\d{4})\s+(\d{1,2}:\d{2})\b", value)
            if len(matches) != 1:
                continue
            day, hour = matches[0]
            try:
                dates.add(datetime.strptime(day.replace("/", ".") + " " + hour, "%d.%m.%Y %H:%M")
                          - timedelta(hours=int(zone[1] or 0)))
            except ValueError:
                continue
        if len(dates) > 1:
            raise ValueError("Conflicting primary RAD procedure dates")
        return next(iter(dates)) if dates else None

    return {
        "application_start_at": clock("till_apps_receiving_start", "app_receipt_elapsed"),
        "application_deadline": clock("till_end_app_receipt"),
        "auction_at": clock("till_tender_start"),
        "primary_auction_url": checked[0],
        "primary_auction_id": checked[1],
        "primary_auction_identity_verified": True,
    }
