"""Read actual application windows, independently of public-offer price steps."""
from datetime import datetime, timedelta
import re


def application_period(soup):
    # These ASP.NET pages show the server's UTC offset in the page header.
    # Do not silently interpret Urals time as Moscow time, or guess an offset.
    text = " ".join(soup.get_text(" ", strip=True).split())
    offsets = set(re.findall(r"\(UTC\s*([+-]\d{1,2})\)", text[:1200], re.I))
    if len(offsets) != 1:
        return None
    offset = int(offsets.pop())
    if not -12 <= offset <= 14:
        return None
    periods = []
    for table in soup.select("table"):
        rows = [r for r in table.find_all("tr") if r.find_parent("table") is table]
        if not rows:
            continue
        headers = [" ".join(c.get_text(" ", strip=True).casefold().split())
                   for c in rows[0].find_all(["td", "th"], recursive=False)]
        start_label = "дата начала приема заявок на интервале"
        end_label = "дата окончания приема заявок на интервале"
        if start_label not in headers or end_label not in headers:
            continue
        starts, ends = [], []
        for row in rows[1:]:
            cells = [" ".join(c.get_text(" ", strip=True).split())
                     for c in row.find_all(["td", "th"], recursive=False)]
            if len(cells) != len(headers):
                continue
            try:
                start = datetime.strptime(cells[headers.index(start_label)], "%d.%m.%Y %H:%M")
                end = datetime.strptime(cells[headers.index(end_label)], "%d.%m.%Y %H:%M")
            except ValueError as exc:
                raise ValueError("Source public-offer application timestamp is missing or malformed") from exc
            if start > end:
                raise ValueError("Source public-offer application interval is inverted")
            starts.append(start + timedelta(hours=3-offset))
            ends.append(end + timedelta(hours=3-offset))
        if starts:
            periods.append((min(starts), max(ends)))
    if len(periods) > 1:
        raise ValueError("Multiple public-offer application schedules cannot certify one lot")
    return periods[0] if periods else None
