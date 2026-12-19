"""Source-shaped BidExpert clocks. Do not infer a clock from a calendar date."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from bankrotai.business_time import to_moscow_datetime

AUCTION_LABEL = re.compile(
    r"(?:дата(?:\s+и\s+время)?\s+(?:проведения\s+)?(?:торгов|аукциона)|"
    r"начало\s+(?:проведения\s+)?(?:торгов|аукциона))"
)
_CLOCK = re.compile(
    r"(?<!\d)(?P<day>\d{1,2})(?P<sep>[-.])(?P<month>\d{1,2})(?P=sep)(?P<year>\d{4})"
    r"\s*,?\s*(?:в\s+)?(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?(?![\d:])",
    re.I,
)
_ZONE = re.compile(
    r"\s*\(?\s*(?:(МСК|MSK|UTC|GMT)(?![А-ЯA-Z])\s*(?:([+-])\s*(\d{1,2})(?::(\d{2}))?)?"
    r"|([+-])(\d{2}):?(\d{2})(?!\d)|(Z)(?![A-Z])|московское\s+время)\s*\)?",
    re.I,
)

_UNBOUND_ZONE = re.compile(
    r"\s*\(?\s*(?:по\s+)?(?:местн\w*\s+врем\w*|"
    r"врем\w*\s+(?:местн\w*|площадк\w*|организатор\w*|региона)|"
    r"(?:CET|CEST|EET|EEST|EST|EDT|PST|PDT|YEKT|NOVT|OMST|VLAT|MAGT|YAKT|SAKT|KAMT|SAMT)\b)",
    re.I,
)


def detail_clock(text: str) -> tuple[datetime | None, str | None]:
    candidates = list(_CLOCK.finditer(text))
    if len(candidates) != 1:
        return None, None
    clock = candidates[0]
    zone = _ZONE.match(text[clock.end():])
    try:
        value = datetime(
            int(clock["year"]), int(clock["month"]), int(clock["day"]),
            int(clock["hour"]), int(clock["minute"]),
            int(clock["second"] or 0),
        )
        if zone is None:
            if _UNBOUND_ZONE.match(text[clock.end():]):
                return None, "invalid"
            # Unknown or malformed suffixes must not fall through as a
            # timezone-free value. Plain source wall clocks keep their
            # existing representation for the exact GIS corroboration path.
            if re.match(r"\s*\(?\s*(?:[+-]|МСК|MSK|UTC|GMT|Z\b)", text[clock.end():], re.I):
                return None, "invalid"
            return value, None
        name, sign, hour, minute, numeric_sign, numeric_hours, numeric_minutes, zulu = zone.groups()
        if re.match(r"\s*[+-]|\d|:", text[clock.end()+zone.end():]):
            return None, "invalid"
        offset = 0 if numeric_sign or zulu or (name and name.upper() in {"UTC", "GMT"}) else 3 * 60
        if sign or numeric_sign:
            h, m = int(hour or numeric_hours or 0), int(minute or numeric_minutes or 0)
            if h > 14 or m >= 60 or (h == 14 and m):
                return None, "invalid"
            offset += (h * 60 + m) * (-1 if (sign or numeric_sign) == "-" else 1)
        if abs(offset) > 14 * 60:
            return None, "invalid"
        return to_moscow_datetime(value.replace(tzinfo=timezone(timedelta(minutes=offset)))), "moscow"
    except ValueError:
        return None, "invalid"
