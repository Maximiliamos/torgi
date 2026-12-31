"""Offline candidate for native production browser DOM observed 2026-12-31.

No network access. One actual public catalogue page and one exact individual
card corroborate the selectors, not authorization, selected filter or full pass.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from bankrotai.connectors.base import ConnectorPage
from bankrotai.connectors.registry.fedresurs_browser_demo import (
    _ACTIVE_LABEL, _dom, _guid, _parse_individual_cards, _text,
)
from bankrotai.connectors.registry.fedresurs_public import FedresursPublicError

HOST = "fedresurs.ru"


def _production_url(url: str):
    p = urlsplit(url)
    if p.scheme != "https" or p.netloc != HOST or p.fragment:
        raise FedresursPublicError("Production DOM candidate requires exact public Fedresurs origin")
    return p


def parse_production_listing(url: str, html: str) -> dict:
    parsed = _production_url(url)
    if parsed.path != "/biddings":
        raise FedresursPublicError("Production candidate requires public listing route")
    filter_values = parse_qs(parsed.query, keep_blank_values=True).get("onlyAvailableToParticipate")
    if filter_values is not None and filter_values != ["true"]:
        raise FedresursPublicError("Closed or ambiguous filter: not an active-catalogue candidate")
    soup = _dom(html)
    if _text(soup.title) not in {"Торги – Федресурс", "Торги — Федресурс"}:
        raise FedresursPublicError("Unverified production catalogue title")
    if _ACTIVE_LABEL not in _text(soup):
        raise FedresursPublicError("Missing native active-filter control")
    procedures = {}
    for card in soup.select(".u-card-result__wrapper"):
        links = card.select(".number-wrapper .number a.underlined[href^='/biddings/']")
        if len(links) != 1:
            raise FedresursPublicError("Ambiguous production procedure link")
        guide = str(links[0]["href"]).removeprefix("/biddings/")
        guid = _guid(guide)
        number = _text(links[0])
        if guid in procedures or not re.fullmatch(r"[0-9]+-[0-9]+", number):
            raise FedresursPublicError("Repeated identity or unverified production procedure number")
        procedures[guid] = number
    if not procedures:
        raise FedresursPublicError("No native procedure links; zero not independently proven")
    load_more = any(_text(n) == "Загрузить еще" for n in soup.select("button, a"))
    return {"candidate_only": True, "procedures": procedures, "load_more_observed": load_more,
            "filter_requested_active": filter_values == ["true"], "filter_selected_proven": False,
            "catalogue_end_reached": False, "complete_source_inventory": False}


def parse_production_card(*, listing_url: str, listing_html: str, card_url: str, card_html: str) -> ConnectorPage:
    listing = parse_production_listing(listing_url, listing_html)
    parsed = _production_url(card_url)
    if not parsed.path.startswith("/biddings/") or parsed.query:
        raise FedresursPublicError("Expected exact public production procedure URL")
    guid = _guid(parsed.path.removeprefix("/biddings/"))
    number = listing["procedures"].get(guid)
    soup = _dom(card_html)
    if not number or _text(soup.title) not in {f"{number} – Федресурс", f"{number} — Федресурс"}:
        raise FedresursPublicError("Production card title does not corroborate listing number and GUID")
    # A single visible lot need not provide /lots. If links exist, their
    # identity must match, but presence/absence never proves terminal lot count.
    links = soup.select("a[href^='/biddings/'][href$='/lots']")
    if any(link.get("href") != f"/biddings/{guid}/lots" for link in links):
        raise FedresursPublicError("Production card lot link identity mismatch")
    page = _parse_individual_cards(card_url, guid, card_html, soup, demo=False, procedure_number=number)
    page.metadata.update({"procedure_identity_corroborated": True, "native_lot_total_proven": False,
                          "filter_selected_proven": False, "source_scope": "fedresurs_browser_dom_candidate_v1"})
    for item in page.items:
        item.raw_data["native_production_dom_candidate"] = True
    return page
