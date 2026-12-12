"""Application periods on legacy, explicitly linked RAD sales pages."""
import re
from datetime import datetime
from email.utils import parsedate_to_datetime

from bs4 import BeautifulSoup

from bankrotai.business_time import MOSCOW

_LINK = re.compile(
    r"https://sales\.lot-online\.ru/e-auction/auctionLotProperty\.xhtml\?parm=lotUnid=[0-9]{1,20};mode=just"
)


def sales_reference(form):
    refs = {(a["href"], a.get_text(" ", strip=True)) for a in form.select("a[href]")
            if _LINK.fullmatch(a["href"])}
    if len(refs) != 1:
        return None
    url, code = refs.pop()
    return (url, code) if re.fullmatch(r"РАД-[0-9]{1,15}", code) else None


def sales_period_dates(content, *, reference, http_date):
    url, code = reference
    if not _LINK.fullmatch(url) or len(content) > 2_000_000:
        raise ValueError("Invalid RAD sales reference")
    soup = BeautifulSoup(content, "lxml")
    codes = [node.get_text(strip=True) for node in soup.select("h1 em.field-lot")]
    if [value for value in codes if value.startswith("РАД-")] != [code]:
        raise ValueError("RAD sales identity mismatch")
    clocks = soup.select('input[id$="inputServerTime"][value]')
    if len(clocks) != 1 or not http_date:
        return {}
    try:
        instant = parsedate_to_datetime(http_date)
        if instant.tzinfo is None:
            return {}
        expected = instant.astimezone(MOSCOW)
        clock = datetime.strptime(clocks[0]["value"], "%H:%M:%S").time()
    except (ValueError, TypeError, OverflowError):
        return {}
    shown = expected.replace(hour=clock.hour, minute=clock.minute, second=clock.second)
    delta = abs((expected - shown).total_seconds())
    if min(delta, 86400-delta) > 90:
        return {}
    headers = ["время начала периода, начала приема заявок", "время окончания приема заявок", "время окончания периода"]
    tables = [t for t in soup.select("table") if [
        " ".join(th.get_text(" ", strip=True).split()).casefold() for th in t.select("th")
    ][:3] == headers]
    if len(tables) != 1 or tables[0].parent.parent.select('[class*="paginator"]'):
        return {}
    periods: list[tuple[datetime, datetime, datetime]] = []
    for row in tables[0].select("tbody tr"):
        cells = row.find_all("td", recursive=False)
        if len(cells) < 3:
            return {}
        try:
            start, end, stop = [datetime.strptime(c.get_text(strip=True), "%d.%m.%Y %H:%M") for c in cells[:3]]
        except ValueError:
            return {}
        if not start < end <= stop or (periods and start < periods[-1][2]):
            return {}
        periods.append((start, end, stop))
    if not periods:
        return {}
    return {"application_start_at": periods[0][0], "application_deadline": periods[-1][1],
            "primary_auction_url": url, "primary_auction_identity_verified": True,
            "primary_auction_id": code}
