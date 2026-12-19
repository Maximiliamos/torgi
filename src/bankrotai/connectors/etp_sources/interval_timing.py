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


def labelled_clock(text: str, label: str) -> datetime | None:
    """Legacy unstructured fallback: require a uniquely labelled complete clock."""
    pattern = rf"(?<!\w)(?:{label})\s*:?\s*(\d{{2}}\.\d{{2}}\.\d{{4}} \d{{2}}:\d{{2}}(?::\d{{2}})?)(?![\d:])"
    values = {clock for match in re.finditer(pattern, text, re.I)
              if (clock := _time(match.group(1))) is not None}
    return next(iter(values)) if len(values) == 1 else None


def _cells(row):
    return [" ".join(cell.get_text(" ", strip=True).split()).casefold().replace("ё", "е").rstrip(":")
            for cell in row.find_all(["td", "th"], recursive=False)]


def _exact_scope(soup):
    """Structured exact-lot fieldset, never a procedure or sibling lot."""
    heading = re.compile(r"информация\s+о\s+лоте\s*№\s*\d+", re.I)
    if len(heading.findall(soup.get_text(" ", strip=True))) != 1:
        return None, False
    matches = [
        legend.find_parent("fieldset") for legend in soup.select("fieldset > legend")
        if heading.fullmatch(" ".join(legend.get_text(" ", strip=True).split()))
    ]
    return (matches[0], True) if len(matches) == 1 else (soup, False)


def lot_timing(soup, sale_type):
    """Return observed start/end/auction and whether a structured lot was used."""
    scope, structured = _exact_scope(soup)
    if scope is None:
        return None, None, None, True
    starts: set[datetime | None] = set()
    ends: set[datetime | None] = set()
    auctions: set[datetime | None] = set()
    schedules = []
    schedule_header_seen = False
    schedule_scope = None
    if structured and sale_type == "public-offers":
        sibling = scope.find_next_sibling("fieldset")
        legend = sibling.find("legend", recursive=False) if sibling else None
        if legend and " ".join(legend.get_text(" ", strip=True).casefold().split()) == "интервалы снижения цены":
            # Official exact single-lot cards put this grid in the next fieldset
            # (not inside the lot identity block).
            schedule_scope = sibling
    rows = [(scope, row) for row in scope.select("tr")]
    if schedule_scope is not None:
        rows.extend((schedule_scope, row) for row in schedule_scope.select("tr"))
    for owner, row in rows:
        if structured and row.find_parent("fieldset") is not owner:
            continue
        cells = _cells(row)
        for label, value in (zip(cells[::2], cells[1::2]) if owner is scope else ()):
            if re.fullmatch(r"(?:дата (?:и время )?)?(начала|начало|окончания|окончание) "
                            r"(?:представления|приема|подачи) заявок(?: на участие)?", label):
                (starts if "начал" in label else ends).add(_time(value))
            elif sale_type != "public-offers" and label in {
                "дата проведения", "дата проведения торгов", "дата и время проведения торгов",
            }:
                auctions.add(_time(value))
        if sale_type != "public-offers":
            continue
        first = "дата начала приема заявок на интервале"
        last = "дата окончания приема заявок на интервале"
        if cells.count(first) != 1 or cells.count(last) != 1:
            continue
        schedule_header_seen = True
        left, right = cells.index(first), cells.index(last)
        table = row.find_parent("table")
        if table is None:
            return None, None, None, structured
        intervals: list[tuple[datetime, datetime]] = []
        for sibling in table.select("tr"):
            if sibling is row or sibling.find_parent("table") is not table:
                continue
            values = _cells(sibling)
            if not any(values):
                continue
            if len(values) != len(cells):
                return None, None, None, structured
            start, end = _time(values[left]), _time(values[right])
            if not start or not end or start > end or (intervals and start < intervals[-1][1]):
                return None, None, None, structured
            intervals.append((start, end))
        if intervals:
            schedules.append((intervals[0][0], intervals[-1][1]))
    if sale_type == "public-offers" and schedule_header_seen:
        start, end = schedules[0] if len(schedules) == 1 else (None, None)
        return start, end, None, structured
    start = next(iter(starts)) if len(starts) == 1 else None
    end = next(iter(ends)) if len(ends) == 1 else None
    auction = next(iter(auctions)) if len(auctions) == 1 else None
    if start and end and start > end:
        start = end = None
    return start, end, auction, structured


def application_window(soup, sale_type):
    start, end, _, _ = lot_timing(soup, sale_type)
    return start, end


def sale_form(sale_type):
    return {"public-offers": "Публичное предложение", "auctions": "Аукцион",
            "contests": "Конкурс"}.get(sale_type)
