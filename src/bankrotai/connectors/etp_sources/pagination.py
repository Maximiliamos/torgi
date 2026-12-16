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


def page_evidence(profile: EtpSourceProfile, content: bytes, page: int,
                  next_cursor: str | None, total: int | None, count: int) -> str:
    """No navigation is not evidence that a catalogue is finished."""
    from bankrotai.connectors.etp_sources.common import _parse_soup
    from bankrotai.connectors.etp_sources.common import SourceSchemaError

    if total is not None:
        if count != min(21, max(0, total - (page - 1) * 21)):
            return "unknown"
        return "next" if next_cursor else "end"
    soup = _parse_soup(content)
    if profile.source_id == "roseltorg.ru" and soup.select_one(".search-category__pagination"):
        return "next" if next_cursor else "end"
    if profile.source_id == "utpl.ru":
        from bankrotai.connectors.etp_sources.utpl_contract import is_terminal_page
        return "end" if is_terminal_page(content, page) else "next"
    pagers = soup.select('.pagination, .pager, .pages, .paginator, .paging, .page-numbers, [role=navigation]')
    current = set()
    for nav in pagers:
        for el in nav.select('.active, .current, [aria-current="page"], .selected'):
            value = el.get_text(strip=True)
            if value.isdecimal():
                current.add(int(value))
    if current and current != {page}:
        raise SourceSchemaError(f"{profile.source_id}: wrong current page {current}, requested {page}")
    if next_cursor:
        return "next"
    for nav in pagers:
        if any(int(t) > page for t in nav.stripped_strings if t.isdecimal()):
            return "unknown"
        if nav.select_one('a[rel=next]:not(.disabled), .next:not(.disabled):not([aria-disabled=true])'):
            return "unknown"
    counts = {(int(a), int(b)) for a, b in re.findall(
        r"страница\s+(\d+)\s+из\s+(\d+)", soup.get_text(" ", strip=True), re.I)}
    if counts == {(page, page)} or (current == {page} and any(
        nav.select_one(".next.disabled, .disabled [rel=next], .next[aria-disabled=true]") for nav in pagers
    )):
        return "end"
    return "unknown"
