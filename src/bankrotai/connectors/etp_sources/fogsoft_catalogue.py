"""Public FogSoft acceptance grid evidence for ZakazRF and uTender only."""
from dataclasses import dataclass
from datetime import datetime
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag


@dataclass(frozen=True)
class Site:
    source: str
    name: str
    code: str
    origin: str
    grid: str
    search_marker: str
    search_button: str

    @property
    def catalogue(self) -> str:
        return self.origin + "/public/purchases-all/"

    def url(self, href: str, *, base: str | None = None) -> str:
        # uTender's observed public native catalogue is HTTP. Never permit
        # credentials, cross-host redirects, or a scheme downgrade on ZakazRF.
        absolute = urljoin(base or self.catalogue, href)
        p, origin = urlsplit(absolute), urlsplit(self.origin)
        if (p.scheme != origin.scheme or p.hostname != origin.hostname
                or p.username is not None or p.password is not None
                or p.port is not None or p.fragment):
            raise ValueError(f"{self.source}: refused provider URL")
        return absolute

    def catalogue_url(self, href: str, *, base: str | None = None) -> str:
        url = self.url(href, base=base)
        if urlsplit(url).path.rstrip("/") not in {"", "/public/purchases-all"}:
            raise ValueError(f"{self.source}: unexpected catalogue route")
        return url

    def identity(self, href: str, *, base: str | None = None) -> str:
        url = self.url(href, base=base)
        match = re.fullmatch(r"/public/(auctions|contests|public-offers)/lots/view/(\d+)/?",
                             urlsplit(url).path, re.I)
        if not match or urlsplit(url).query:
            raise ValueError(f"{self.source}: invalid individual lot URL")
        return f"{self.source}:{match[1].lower()}-{match[2]}"

    def detail(self, identity: str) -> str:
        match = re.fullmatch(re.escape(self.source) + r":(auctions|contests|public-offers)-(\d+)", identity)
        if not match:
            raise ValueError(f"{self.source}: invalid individual lot identity")
        return f"{self.origin}/public/{match[1]}/lots/view/{match[2]}/"


ZAKAZRF = Site("zakazrf.ru", "ЗаказРФ", "zakazrf", "https://bankrot.zakazrf.ru",
               "PurchasesSearchResult", "$PurchasesSearchCriteria$", "SearchButton")
UTENDER = Site("utender.ru", "uTender", "utender", "http://utender.ru",
               "srPurchaseAllSearch", "$scPurchaseAllSearch$", "btnSearch")


def norm(value: str) -> str:
    return " ".join(value.split()).casefold().replace("ё", "е")


def status_control(soup: BeautifulSoup) -> Tag:
    controls = [
        s for s in soup.select("select[name]") if "purchasestatusid" in s["name"].lower()
        and any(o.get("value") == "7" and norm(o.get_text(" ", strip=True)) == "прием заявок"
                for o in s.select("option"))
    ]
    if len(controls) != 1:
        raise ValueError("Missing or ambiguous application-acceptance control")
    return controls[0]


def acceptance_selected(soup: BeautifulSoup) -> bool:
    control = status_control(soup)
    if control.has_attr("multiple"):
        return False
    selected = control.select("option[selected]")
    # Chrome saved HTML for a single-select can retain the original empty
    # option as well as the actual selected value. Reject every other value;
    # every actual row must independently carry the acceptance status.
    values = [str(x.get("value") or "") for x in selected]
    return values.count("7") == 1 and all(v in {"", "7"} for v in values)


def form_data(soup: BeautifulSoup, site: Site) -> tuple[Tag, dict[str, str]]:
    form = status_control(soup).find_parent("form")
    if not isinstance(form, Tag) or str(form.get("method")).lower() != "post":
        raise ValueError("Missing public catalogue POST form")
    data: dict[str, str] = {}
    for node in form.select("input[name], select[name]"):
        name = str(node["name"])
        kind = str(node.get("type") or "text").lower()
        if kind != "hidden" and site.search_marker not in name:
            continue
        if kind in {"submit", "button", "image", "file", "password"} or "login" in name.lower():
            continue
        if kind in {"checkbox", "radio"} and not node.has_attr("checked"):
            continue
        if node.name == "select":
            option = node.select_one("option[selected]") or node.select_one("option")
            data[name] = str(option.get("value") or "") if option else ""
        else:
            data[name] = str(node.get("value") or "")
    data[str(status_control(soup)["name"])] = "7"
    return form, data


def search_request(soup: BeautifulSoup, site: Site, current: str) -> tuple[str, dict[str, str]]:
    form, data = form_data(soup, site)
    buttons = [n for n in form.select('input[type="submit"][name]')
               if str(n["name"]).endswith("$" + site.search_button)
               and norm(str(n.get("value") or "")) in {"искать", "искать торги"}]
    if len(buttons) != 1:
        raise ValueError("Missing public catalogue search button")
    data[str(buttons[0]["name"])] = str(buttons[0]["value"])
    data["__EVENTTARGET"] = data["__EVENTARGUMENT"] = ""
    return site.catalogue_url(str(form.get("action") or ""), base=current), data


def page_request(soup: BeautifulSoup, site: Site, current: str, link: Tag) -> tuple[str, dict[str, str]]:
    form, data = form_data(soup, site)
    if link.find_parent("form") != form:
        raise ValueError("Page link outside public catalogue form")
    match = re.search(r"__doPostBack\('([^']*)','([^']*)'\)", str(link.get("href") or ""))
    if not match or ("$" + site.grid + "$") not in match[1]:
        raise ValueError("Unverified pagination event")
    data["__EVENTTARGET"], data["__EVENTARGUMENT"] = match.groups()
    return site.catalogue_url(str(form.get("action") or ""), base=current), data


def table_grid(soup: BeautifulSoup, site: Site) -> Tag | None:
    grids = [t for t in soup.select("table.gridTable[id]") if str(t["id"]).endswith("_" + site.grid)]
    return grids[0] if len(grids) == 1 else None


def parse_clock(text: str) -> datetime | None:
    # Date cells may append "(27 дн.)". Do not infer a clock from date only.
    match = re.fullmatch(r"(\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}(?::\d{2})?)(?:\s*\(\d+\s+дн\.\))?", " ".join(text.split()))
    if match:
        try:
            return datetime.strptime(match[1], "%d.%m.%Y %H:%M:%S" if match[1].count(":") == 2 else "%d.%m.%Y %H:%M")
        except ValueError:
            pass
    return None


@dataclass(frozen=True)
class GridRow:
    identity: str
    href: str
    title: str
    deadline: datetime | None
    clock: datetime | None
    kind: str


def grid_rows(soup: BeautifulSoup, site: Site) -> list[GridRow] | None:
    grid = table_grid(soup, site)
    if grid is None:
        return None
    headings = grid.select("tr.gridHeader")
    if len(headings) != 1:
        return None
    headers = [norm(c.get_text(" ", strip=True)) for c in headings[0].find_all(["th", "td"], recursive=False)]
    required = ("№ лота", "лот", "дата окончания представления заявок", "дата проведения", "статус", "тип торга")
    if any(headers.count(label) != 1 for label in required):
        return None
    index = {x: headers.index(x) for x in required}
    result = []
    seen = set()
    for row in grid.find_all("tr"):
        cells = row.find_all("td", recursive=False)
        if row == headings[0] or len(cells) == 1 and "pager" in cells[0].get("class", []):
            continue
        if "gridRow" not in row.get("class", []):
            return None
        if len(cells) != len(headers):
            return None
        a = cells[index["лот"]].select_one("a[href]")
        number = cells[index["№ лота"]].select_one("a[href]")
        if a is None or number is None:
            return None
        try:
            identity = site.identity(str(a["href"]))
            if site.identity(str(number["href"])) != identity or identity in seen:
                return None
        except ValueError:
            return None
        if norm(cells[index["статус"]].get_text(" ", strip=True)) != "прием заявок":
            return None
        title = " ".join(a.get_text(" ", strip=True).split())
        if len(title) < 4:
            return None
        seen.add(identity)
        kind = " ".join(cells[index["тип торга"]].get_text(" ", strip=True).split())
        end = parse_clock(cells[index["дата окончания представления заявок"]].get_text(" ", strip=True))
        clock = parse_clock(cells[index["дата проведения"]].get_text(" ", strip=True))
        # The public-offer "date conducted" is frequently its first interval,
        # not a separate auction. Do not copy it into auction_at.
        if "public-offers-" in identity or not end or not clock or clock < end:
            clock = None
        result.append(GridRow(identity, site.detail(identity), title, end, clock, kind))
    return result


def page_state(soup: BeautifulSoup, site: Site, page: int, count: int) -> str:
    rows = grid_rows(soup, site)
    grid = table_grid(soup, site)
    if rows is None or grid is None or len(rows) != count or not acceptance_selected(soup):
        return "unknown"
    pagers = grid.select("td.pager")
    if not pagers:
        # The official GridView omits the pager for a nonempty one-page
        # catalogue. A full-size page without controls is not sufficient.
        return "terminal" if page == 1 and 0 < count < 20 else "unknown"
    states = []
    for nav in pagers:
        current = [s.get_text(strip=True) for s in nav.select("span") if s.get_text(strip=True).isdecimal()]
        links = nav.select("a[href]")
        labels = [a.get_text(strip=True) for a in links]
        if current != [str(page)] or not links or any("__doPostBack" not in a["href"] for a in links):
            return "unknown"
        if str(page + 1) in labels or (page % 10 == 0 and any(x in {">>", "»"} for x in labels)):
            states.append("more")
        elif any(x in {">", ">>", "»", "Далее", "...", "…"} or x.isdecimal() and int(x) > page for x in labels):
            return "unknown"
        elif labels[-1] == str(page - 1) or page % 10 == 1 and labels == ["<<"]:
            states.append("terminal")
        else:
            return "unknown"
    return states[0] if len(set(states)) == 1 else "unknown"
