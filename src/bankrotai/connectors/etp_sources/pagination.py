"""Pure pagination helpers shared by official ETP catalogue adapters.

This module cannot issue network requests or write data. An ETP's final-page
proof still requires source-specific evidence; these helpers only construct
navigation requests and inspect observed public pagination controls.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import Tag

if TYPE_CHECKING:
    from bankrotai.connectors.etp_sources.common import EtpSourceProfile


def get_form_params(form: Tag, page_field: str, page: int) -> list[tuple[str, str]]:
    """Browser-style GET form fields, retaining repeated checked filters."""
    params: list[tuple[str, str]] = []
    for node in form.select("input[name]"):
        field_type = str(node.get("type") or "").lower()
        if field_type in {"submit", "button", "image", "file"}:
            continue
        if field_type in {"checkbox", "radio"} and not node.has_attr("checked"):
            continue
        name = str(node.get("name"))
        value = str(page) if name == page_field else str(node.get("value") or "")
        params.append((name, value))
    if not any(name == page_field for name, _ in params):
        params.append((page_field, str(page)))
    return params


def has_next_page(profile: EtpSourceProfile, html: str | bytes, page: int) -> bool:
    # Local import avoids an import cycle while retaining the project's
    # established legacy-encoding parser and text normalization.
    from bankrotai.connectors.etp_sources.common import _clean, _parse_soup

    soup = _parse_soup(html)
    if profile.form_page_field:
        return any(
            _clean(node.get_text(" ", strip=True)) == str(page + 1)
            and re.search(rf"pagenum_send\(\s*{page + 1}\s*\)", str(node.get("onclick") or ""))
            for node in soup.select("[onclick]")
        )
    if profile.postback_pagination:
        if profile.source_id == "utpl.ru":
            from bankrotai.connectors.etp_sources.utpl_contract import is_terminal_page
            return not is_terminal_page(html, page)
        return any(
            _clean(node.get_text(" ", strip=True)) == str(page + 1)
            and "__doPostBack" in str(node.get("href") or "")
            for node in soup.select("a[href]")
        )
    if not profile.supports_get_pagination or not profile.page_parameter:
        return False
    expected = str(profile.first_page_value + page)
    for anchor in soup.select("a[href]"):
        query = parse_qs(urlparse(urljoin(profile.listing_url, str(anchor.get("href") or ""))).query)
        if expected in query.get(profile.page_parameter, []):
            return True
    return False


def page_url(profile: EtpSourceProfile, page: int) -> str:
    if page <= 1 or not profile.page_parameter:
        return profile.listing_url
    parsed = urlparse(profile.listing_url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    query[profile.page_parameter] = [str(profile.first_page_value + page - 1)]
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


def _ausib_terminal(soup: Tag, page: int, count: int) -> bool:
    """The selected catalogue uses a bracketed table cell, with bold current page."""
    if page < 2 or not count:
        return False
    selected = soup.select('select[name="processStatus"] option[selected]')
    if len(selected) != 1 or selected[0].get("value") != "BID_SUBMISSION":
        return False
    cells = [td for td in soup.select("td") if td.get_text(" ", strip=True).startswith("Страницы:")]
    if len(cells) != 1:
        return False
    cell = cells[0]
    nodes = cell.find_all(recursive=False)
    if len(nodes) < 2 or nodes[-1].name != "strong" or nodes[-1].get_text(strip=True) != str(page):
        return False
    previous = []
    for node in nodes[:-1]:
        label = node.get_text(strip=True)
        if node.name != "a" or not re.fullmatch(r"[1-9][0-9]{0,7}", label):
            return False
        url = urlparse(str(node.get("href", "")))
        if (url.scheme or url.netloc or url.path != "/etp/trade/list.html" or url.fragment
                or parse_qs(url.query, keep_blank_values=True) != {"processStatus": ["BID_SUBMISSION"], "page": [label]}):
            return False
        previous.append(int(label))
    text = re.sub(r"\s+", "", cell.get_text())
    return (previous == sorted(set(previous)) and previous[0] == 1 and previous[-1] == page - 1
            and text == "Страницы:[" + "|".join(map(str, [*previous, page])) + "]")



def page_evidence(profile: EtpSourceProfile | str, content: bytes | str, page: int,
                  next_cursor: str | None, total: int | None, count: int) -> str:
    """No navigation is not evidence that a catalogue is finished."""
    from bankrotai.connectors.etp_sources.common import _parse_soup
    from bankrotai.connectors.etp_sources.common import SourceSchemaError

    if total is not None:
        if count != min(21, max(0, total - (page - 1) * 21)):
            return "unknown"
        return "next" if next_cursor else "end"
    source = profile if isinstance(profile, str) else profile.source_id
    soup = _parse_soup(content)
    if source == "roseltorg.ru" and soup.select_one(".search-category__pagination"):
        return "next" if next_cursor else "end"
    pagers = soup.select('.pagination, .pager, .pages, .paginator, .paging, .page-numbers, [role=navigation], .Pager, [id$=Pager], .pagination-block, #paginator')
    current = set()
    for nav in pagers:
        for el in nav.select('.active, .current, [aria-current="page"], .selected'):
            value = el.get_text(strip=True)
            if value.isdecimal():
                current.add(int(value))
    if current and current != {page}:
        raise SourceSchemaError(f"{source}: wrong current page {current}, requested {page}")
    counts = {(int(a), int(b)) for a, b in re.findall(
        r"страница\s+(\d+)\s+из\s+(\d+)", soup.get_text(" ", strip=True), re.I)}
    if any(a != page or b < page or bool(next_cursor) != (b > page) for a, b in counts):
        return "unknown"
    if next_cursor:
        return "more"
    for nav in pagers:
        if any(int(t) > page for t in nav.stripped_strings if t.isdecimal()):
            return "unknown"
        if nav.select_one('a[rel=next]:not(.disabled), .next:not(.disabled):not([aria-disabled=true])'):
            return "unknown"
    if source == "ausib.ru":
        return "terminal" if _ausib_terminal(soup, page, count) else "unknown"
    if source == "etp-profit.ru":
        if current == {page} and page > 1 and all(
            nav.select_one("li.page-item.active + li.disabled:last-child > a:not([href])")
            and nav.select_one("li:last-child").get_text(strip=True) == "»"
            and not nav.select_one('a[rel="next"]')
            for nav in pagers
        ):
            return "terminal"
        # Never let the generic previous-page fallback weaken this provider's
        # explicit last-page contract when a paginator is incomplete/truncated.
        return "unknown"
    if source in {"zakazrf.ru", "arbbitlot.ru", "centerr.ru", "etpu.ru"} and page > 1 and soup.select("td.pager"):
        for nav in soup.select("td.pager"):
            selected = [s.get_text(strip=True) for s in nav.select("span") if s.get_text(strip=True).isdecimal()]
            links = nav.select("a")
            if source != "zakazrf.ru":
                # ASP.NET switches to a new group at 11, 21, ... . A single
                # page in the last group has only the previous group control.
                labels = [a.get_text(strip=True) for a in links]
                if (selected != [str(page)] or not labels
                        or any("__doPostBack" not in a.get("href", "") for a in links)
                        or any(t not in {"<<", "«"} and (not t.isdecimal() or int(t) >= page) for t in labels)
                        or not (labels[-1] == str(page - 1) or
                                (page % 10 == 1 and labels == ["<<"]))
                        or any(t in {">", ">>", "»", "Далее", "...", "…"} for t in nav.stripped_strings)
                        or links[-1].find_next_sibling("span") != nav.select("span")[-1]):
                    return "unknown"
                continue
            if (selected != [str(page)] or not links or links[-1].get_text(strip=True) != str(page - 1)
                    or any("__doPostBack" not in a.get("href", "") for a in links)
                    or any(t in {">", ">>", "»", "Далее"} for t in nav.stripped_strings)
                    or links[-1].find_next_sibling("span") != nav.select("span")[-1]):
                return "unknown"
        return "terminal"
    if source in {"nistp.ru", "sistematorg.com", "rus-on.ru"} and soup.select("[onclick*=pagenum_send]"):
        controls = soup.select("ul.pagination")
        if not controls or page <= 1 or (source == "rus-on.ru" and len(controls) != 2):
            return "unknown"
        for link in soup.select("[onclick*=pagenum_send]"):
            match = re.fullmatch(r"\s*pagenum_send\((\d+)\);?\s*", link["onclick"])
            if not match or int(match[1]) > page:
                return "unknown"
        for nav in controls:
            for number, selector in ((page, "li.active a"), (page - 1, "li a")):
                if not any(a.get_text(strip=True) == str(number)
                           and a.get("onclick", "").strip().rstrip(";") == f"pagenum_send({number})"
                           for a in nav.select(selector)):
                    return "unknown"
            if any(t in {">>", "»", ">", "…", "...", "Далее"} for t in nav.stripped_strings):
                return "unknown"
        return "terminal"
    if source == "rus-on.ru":
        # The observed selected catalogue has two explicit numbered postback
        # pagers. No pager or a partial pager is not a last-page observation.
        return "unknown"
    if source == "vertrades.ru" and page > 1 and soup.select(".pagination-work"):
        for nav in soup.select(".pagination-work"):
            current_link = nav.select_one("a.pagination_link.last.active")
            if (not current_link or current_link.get_text(strip=True) != str(page)
                    or not nav.select_one("span.pagination_next") or nav.select_one("a.pagination_next")
                    or nav.select_one("a[rel=next]")):
                return "unknown"
            targets = [parse_qs(urlparse(a["href"]).query).get("page", [""])[-1]
                       for a in nav.select("a[href]")]
            if (str(page - 1) not in targets or str(page) not in targets
                    or any(not t.isdecimal() or int(t) > page for t in targets)):
                return "unknown"
        return "terminal"
    if current == {page} and page > 1 and any(
        any(anchor.get_text(strip=True) == str(page - 1) for anchor in nav.select("a[href]"))
        and not any(t in {">>", "»", ">", "…", "...", "Далее"} for t in nav.stripped_strings)
        for nav in pagers
    ):
        return "terminal"
    if counts == {(page, page)} or (current == {page} and any(
        nav.select_one(".next.disabled, .disabled [rel=next], .next[aria-disabled=true]") for nav in pagers
    )):
        return "end"
    return "unknown"
