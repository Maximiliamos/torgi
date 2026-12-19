"""Read the advertised pages of a NISTP procedure, without fetching attachments."""
from __future__ import annotations

import asyncio
from datetime import datetime
import re
import time
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from .nistp_detail_sections import NistpCardError, get_nistp_lot, parse_nistp_shared_trade_card
from .nistp_procedure_dates import procedure_auction_type, procedure_dates


def _pagination(content, trade, page):
    if b"lots_pagenum" not in content:
        if page != 1:
            raise NistpCardError("missing_lot_page_control")
        return set()
    soup = BeautifulSoup(content, "html.parser")
    controls = soup.select("form#nodesearch input[name=lots_pagenum]")
    pages = {int(m[1]) for a in soup.select("ul.pagination a[onclick]")
             if (m := re.fullmatch(r"pagenum_send\(([1-9]\d{0,3})\);?", str(a["onclick"]).strip()))}
    if page == 1 and not (pages - {1}):
        return set()
    if len(controls) != 1:
        raise NistpCardError("missing_lot_page_control")
    form = controls[0].find_parent("form")
    ids = [node.get("value") for node in form.select("input[name=trade_nid]")]
    active = {a.get_text(strip=True) for a in soup.select("ul.pagination li.active a")}
    if (ids != [trade] or str(form.get("method")).upper() != "GET" or active != {str(page)}
            or page not in pages or max(pages) > 32):
        raise NistpCardError("unexpected_lot_page_identity")
    return pages


def _read(connector, url, trade, number):
    found, native = {}, set()
    code = None
    procedure_kind = None
    shared_dates: dict[str, datetime] = {}
    last = 1
    for page in range(1, 33):
        target = url if page == 1 else url + "&" + urlencode({"lots_pagenum": page})
        content = connector._read_request("get", target, timeout=connector.timeout, allow_redirects=False).content
        pages = _pagination(content, trade, page)
        if not pages:
            section = get_nistp_lot(content, trade_nid=trade, lot_number=number)
            return {number: (section, procedure_dates(content), procedure_auction_type(content))}, False
        last = max(last, max(pages))
        if page < last and page + 1 not in pages:
            raise NistpCardError("missing_next_lot_page")
        sections = parse_nistp_shared_trade_card(content, trade_nid=trade)
        dates, kind = procedure_dates(content), procedure_auction_type(content)
        if procedure_kind is not None and kind is not None and procedure_kind != kind:
            raise NistpCardError("conflicting_procedure_types_across_lot_pages")
        procedure_kind = kind or procedure_kind
        for field, value in dates.items():
            if field in shared_dates and shared_dates[field] != value:
                raise NistpCardError("conflicting_procedure_dates_across_lot_pages")
            shared_dates[field] = value
        for key, section in sections.items():
            code = code or section.trade_code
            if (section.trade_code != code or key in found
                    or (section.native_lot_nid and section.native_lot_nid in native)):
                raise NistpCardError("conflicting_lot_page_identity")
            if section.native_lot_nid:
                native.add(section.native_lot_nid)
            found[key] = section
        if page == last:
            start = shared_dates.get("application_start_at")
            deadline = shared_dates.get("application_deadline")
            if start is not None and deadline is not None and start > deadline:
                raise NistpCardError("reversed_procedure_application_dates")
            # Lots retain their own section identity; only the independently
            # labelled procedure-level timeline is shared across its pages.
            return {key: (section, shared_dates, procedure_kind)
                    for key, section in found.items()}, True
    raise NistpCardError("too_many_lot_pages")


async def read_section(connector, url, trade, number):
    # Share a verified, bounded set of sections only within this connector.
    # A failed walk never enters the cache.
    state = vars(connector).setdefault("_nistp_paging", {})
    lock = state.setdefault("lock", asyncio.Lock())
    async with lock:
        if state.get("trade") == trade and time.monotonic() < state["expires"]:
            sections = state["sections"]
        else:
            sections, multiple = await asyncio.to_thread(_read, connector, url, trade, number)
            if multiple:
                state.update(trade=trade, sections=sections, expires=time.monotonic() + 300)
        if number not in sections:
            raise NistpCardError("requested_lot_missing_in_trade_card")
        return sections[number]
