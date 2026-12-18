"""Dates from an explicitly linked RAD primary lot, never similar products."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

PRIMARY_HOSTS = frozenset({"arrested.lot-online.ru", "privatization.lot-online.ru", "bankruptcy.lot-online.ru", "sales.lot-online.ru"})


def rad_minimum_price_form(value: object) -> bool:
    return isinstance(value, str) and " ".join(value.casefold().split()) == "продажа по минимально допустимой цене"


def checked_primary_url(url: str) -> tuple[str, str] | None:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme != "https" or parsed.hostname not in PRIMARY_HOSTS or parsed.username or parsed.password
            or parsed.path != "/lot/details.html" or port not in (None, 443)):
        return None
    ids = parse_qs(parsed.query).get("lotId", [])
    if len(ids) != 1 or re.fullmatch(r"[0-9]{1,20}", ids[0]) is None:
        return None
    return f"https://{parsed.hostname}/lot/details.html?lotId={ids[0]}", ids[0]


def primary_lot_url(own_product_form) -> str | None:
    links = {checked[0] for anchor in own_product_form.select("a[href]")
             if (checked := checked_primary_url(str(anchor.get("href") or ""))) is not None}
    return next(iter(links)) if len(links) == 1 else None


def parse_primary_dates(content: bytes, url: str) -> dict:
    checked = checked_primary_url(url)
    if checked is None:
        raise ValueError("Unverified primary RAD lot URL")
    if len(content) > 2_000_000:
        raise ValueError("Primary RAD lot HTML exceeds safety limit")
    document = BeautifulSoup(content, "lxml")
    identity = document.select("input#l_id[value]")
    if len(identity) != 1 or identity[0].get("value") != checked[1]:
        raise ValueError("Primary RAD lot identity differs from owned catalogue link")

    def clock(*markers):
        dates = set()
        for marker in markers:
            nodes = document.select("#" + marker)
            if len(nodes) > 1:
                raise ValueError("Repeated primary RAD timeline marker")
            row = nodes[0].find_parent("tr") if nodes else None
            if row is None:
                continue
            cells = row.find_all("td", recursive=False)
            value = cells[-1].get_text(" ", strip=True) if cells else ""
            # The primary portal labels these wall clocks explicitly as MSK.
            zone = re.search(r"\((?:МСК|MCK|MSK)([+-]\d{1,2})?\)", value, re.I)
            if zone is None or abs(int(zone[1] or 0)) > 12:
                continue
            matches = re.findall(r"\b(\d{2}[./]\d{2}[./]\d{4})\s+(\d{1,2}:\d{2})\b", value)
            if len(matches) != 1:
                continue
            day, hour = matches[0]
            try:
                dates.add(datetime.strptime(day.replace("/", ".") + " " + hour, "%d.%m.%Y %H:%M")
                          - timedelta(hours=int(zone[1] or 0)))
            except ValueError:
                continue
        if len(dates) > 1:
            raise ValueError("Conflicting primary RAD procedure dates")
        return next(iter(dates)) if dates else None

    return {
        "application_start_at": clock("till_apps_receiving_start", "app_receipt_elapsed"),
        "application_deadline": clock("till_end_app_receipt"),
        "auction_at": clock("till_tender_start"),
        "primary_auction_url": checked[0],
        "primary_auction_id": checked[1],
        "primary_auction_identity_verified": True,
    }
