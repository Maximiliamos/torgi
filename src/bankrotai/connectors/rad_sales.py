"""Application periods on legacy, explicitly linked RAD sales pages."""
import re
from datetime import datetime
from email.utils import parsedate_to_datetime

from bs4 import BeautifulSoup

from bankrotai.business_time import MOSCOW

_LINK = re.compile(
    r"https://sales\.lot-online\.ru/e-auction/auctionLotProperty\.xhtml\?parm=lotUnid=[0-9]{1,20};mode=just"
)


def title_deadline(document, subject, price):
    """Only for the verified catalogue product, never a related lot."""
    titles = document.select("head > title")
    if len(titles) != 1 or not subject or not price or price <= 0:
        return None
    title = " ".join(titles[0].get_text().split())
    match = re.fullmatch(
        re.escape(" ".join(subject.split())) + r" \| Начальная цена (\d{1,3}(?: \d{3})*|\d+) руб\. "
        r"\| Дата окончания при[её]ма заявок: (\d{2}-\d{2}-\d{4} в \d{2}:\d{2})", title)
    if not match or len(match[1]) > 21 or int(match[1].replace(" ", "")) != price:
        return None
    try:
        return datetime.strptime(match[2], "%d-%m-%Y в %H:%M")
    except ValueError:
        return None


def sales_reference(form):
    refs = {(a["href"], a.get_text(" ", strip=True)) for a in form.select("a[href]")
            if _LINK.fullmatch(a["href"])}
    # The catalogue renders both a navigation link and the RAD code for
    # the very same lot. Never ignore a second target or conflicting codes.
    if len({url for url, _ in refs}) != 1:
        return None
    refs = {(url, text) for url, text in refs if text != "Открыть в прежней версии"}
    if len(refs) != 1:
        return None
    url, code = refs.pop()
    return (url, code) if re.fullmatch(r"РАД-[0-9]{1,15}", code) else None


def sales_period_dates(content, *, reference, http_date, auction=False, session=None, timeout=10):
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
    if auction:
        return _auction_dates(soup, url, code)
    headers = ["время начала периода, начала приема заявок", "время окончания приема заявок", "время окончания периода"]
    tables = [t for t in soup.select("table") if [
        " ".join(th.get_text(" ", strip=True).split()).casefold() for th in t.select("th")
    ][:3] == headers]
    if len(tables) != 1:
        return {}
    scope = tables[0].parent.parent
    paginated = bool(scope.select('[class*="paginator"]'))
    if paginated:
        # A first page proves the start only. Never publish its last row as
        # the closing date of a longer, partially visible schedule.
        pagers = scope.select(".ui-paginator")
        if len(pagers) != 1:
            return {}
        active = pagers[0].select(".ui-paginator-page.ui-state-active")
        if (len(active) != 1 or active[0].get_text(strip=True) != "1"
                or not pagers[0].select_one(".ui-paginator-prev.ui-state-disabled")):
            return {}
    periods: list[tuple[datetime, datetime, datetime]] = []
    rows = tables[0].select("tbody tr")
    if paginated and session is not None:
        from bankrotai.connectors.rad_pages import remaining_rows
        extra = remaining_rows(scope, tables[0], url, session, timeout)
        if extra:
            rows.extend(extra)
            paginated = False
    for row in rows:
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
    return {"application_start_at": periods[0][0],
            **({"sales_interim_deadlines": tuple(end for _, end, _ in periods[:-1])} if not paginated and len(periods) > 1 else {}),
            **({} if paginated else {"application_deadline": periods[-1][1]}),
            "primary_auction_url": url, "primary_auction_identity_verified": True,
            "primary_auction_id": code}


def _auction_dates(soup, url, code):
    scopes = soup.select("#new-form-prop .page-product .tender")
    if len(scopes) != 1:
        return {}
    scope = scopes[0]
    if not " ".join(scope.stripped_strings).casefold().startswith("аукцион"):
        return {}
    ranges: dict[str, tuple[datetime, datetime | None]] = {}
    seen: set[str] = set()
    for paragraph in scope.find_all("p", recursive=False):
        text = " ".join(paragraph.get_text(" ", strip=True).casefold().replace("ё", "е").split())
        if text.startswith("период приема заявок"):
            key = "apps"
        elif text.startswith("время проведения процедуры"):
            key = "auction"
        else:
            continue
        if key in seen:
            return {}  # conflicting/repeated primary timeline shape
        seen.add(key)
        nodes = paragraph.select("em.gray1 span.gray1")
        stamps = [n.get_text(strip=True) for n in nodes]
        if key == "auction" and len(stamps) == 1:
            match = re.match(r"^время проведения процедуры (\d\d\.\d\d\.\d{4}) [сc] (\d\d:\d\d)\b", text)
            if not match or match[1] != stamps[0]:
                continue
            try:
                ranges[key] = (datetime.strptime(" ".join(match.groups()), "%d.%m.%Y %H:%M"), None)
            except ValueError:
                continue
            continue
        if len(stamps) != 2 or not all(re.fullmatch(r"\d\d\.\d\d\.\d{4} \d\d:\d\d", x) for x in stamps):
            continue
        try:
            a, b = [datetime.strptime(x, "%d.%m.%Y %H:%M") for x in stamps]
        except ValueError:
            continue
        if a >= b:
            # An inverted advertised range is not missing evidence and may
            # indicate competing revisions. Reject rather than cherry-pick.
            return {}
        ranges[key] = (a, b)
    apps, auction = ranges.get("apps"), ranges.get("auction")
    if apps and auction and apps[1] is not None and apps[1] > auction[0]:
        return {}
    result: dict[str, object] = {}
    if apps and apps[1] is not None:
        result.update(application_start_at=apps[0], application_deadline=apps[1])
    if auction:
        result["auction_at"] = auction[0]
    if not result:
        return {}
    return {**result, "primary_auction_url": url, "primary_auction_identity_verified": True,
            "primary_auction_id": code}
