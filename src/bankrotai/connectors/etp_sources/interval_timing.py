"""Read a single verified lot's application schedule on ARBbitLot and Center-R."""
from datetime import datetime
import re


def _time(value):
    if not re.fullmatch(r"\d\d\.\d\d\.\d{4} \d\d:\d\d(?::\d\d)?", value):
        return None
    try:
        return datetime.strptime(value, "%d.%m.%Y %H:%M" + (":%S" if len(value) == 19 else ""))
    except ValueError:
        return None


def _cells(row):
    return [" ".join(cell.get_text(" ", strip=True).split()).casefold().replace("ё", "е").rstrip(":")
            for cell in row.find_all(["td", "th"], recursive=False)]


def application_window(soup, sale_type):
    # A procedure page with sibling lots cannot prove which schedule belongs to this lot.
    if len(re.findall(r"информация\s+о\s+лоте\s*№\s*\d+", soup.get_text(" ", strip=True), re.I)) != 1:
        return None, None
    starts: set[datetime | None] = set()
    ends: set[datetime | None] = set()
    schedules = []
    for row in soup.select("tr"):
        cells = _cells(row)
        if sale_type != "public-offers":
            for label, value in zip(cells[::2], cells[1::2]):
                if re.fullmatch(r"дата (начала|окончания) (представления|приема) заявок(?: на участие)?", label):
                    (starts if "начала" in label else ends).add(_time(value))
            continue
        first = "дата начала приема заявок на интервале"
        last = "дата окончания приема заявок на интервале"
        if cells.count(first) != 1 or cells.count(last) != 1:
            continue
        left, right = cells.index(first), cells.index(last)
        table = row.find_parent("table")
        if table is None:
            return None, None
        intervals: list[tuple[datetime, datetime]] = []
        for sibling in table.select("tr"):
            if sibling is row or sibling.find_parent("table") is not table:
                continue
            values = _cells(sibling)
            if not any(values):
                continue
            if len(values) != len(cells):
                return None, None
            start, end = _time(values[left]), _time(values[right])
            if not start or not end or start > end or (intervals and start < intervals[-1][1]):
                return None, None
            intervals.append((start, end))
        if intervals:
            schedules.append((intervals[0][0], intervals[-1][1]))
    if sale_type == "public-offers":
        return schedules[0] if len(schedules) == 1 else (None, None)
    if len(starts) == len(ends) == 1:
        a, b = starts.pop(), ends.pop()
        if a and b and a <= b:
            return a, b
    return None, None


def sale_form(sale_type):
    return {"public-offers": "Публичное предложение", "auctions": "Аукцион",
            "contests": "Конкурс"}.get(sale_type)
