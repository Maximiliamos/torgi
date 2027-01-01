"""Candidate parser for observed official *demo* rendered DOM, not production.

The demo UI contract was inspected separately. Synthetic minimal fixtures carry
only asset fields and native selectors; unknown labels remain unproven.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID
from typing import NoReturn

from bs4 import BeautifulSoup

from bankrotai.business_time import to_moscow_datetime
from bankrotai.connectors.base import ConnectorPage
from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector, FedresursPublicError
from bankrotai.services.electro_torgi_verification import is_verification_document

DEMO_HOST = "fedresurs-demo.interfax.ru"
_ACTIVE_LABEL = "Только торги, в которых можно принять участие"


def _error(reason: str) -> NoReturn:
    raise FedresursPublicError("Fedresurs demo DOM: " + reason)


def _dom(html: str):
    if not html.strip() or is_verification_document(html):
        _error("verification or empty document")
    return BeautifulSoup(html, "html.parser")


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _guid(value: str) -> str:
    try:
        guid = str(UUID(value))
    except ValueError:
        _error("invalid procedure identity")
    if value != guid:
        _error("noncanonical procedure identity")
    return guid


def _path(url: str) -> str:
    p = urlsplit(url)
    if p.scheme != "https" or p.netloc != DEMO_HOST or p.fragment:
        _error("only official demo URL accepted; production not verified")
    return p.path


def parse_demo_listing(url: str, html: str) -> dict:
    if _path(url) != "/biddings":
        _error("not a listing")
    soup = _dom(html)
    if _ACTIVE_LABEL not in _text(soup):
        _error("public filter control missing")
    cards = soup.select(".u-card-result__wrapper")
    ids = []
    for card in cards:
        links = card.select(".number-wrapper .number a.underlined[href^='/biddings/']")
        if len(links) != 1:
            _error("ambiguous procedure link")
        ids.append(_guid(links[0]["href"].removeprefix("/biddings/")))
    if len(ids) != len(set(ids)):
        _error("repeated procedure identity")
    load_more = any(_text(n) == "Загрузить еще" for n in soup.select("button, a"))
    # The filter label is not proof of selected state, nor is a missing button
    # proof of native terminal count. Neither archive nor green is authorized.
    return {"procedure_guids": ids, "load_more_observed": load_more, "filter_control_observed": True,
            "filter_selected_proven": False, "catalogue_end_reached": False, "demo_only": True}


def _labels(node) -> dict[str, str]:
    values: dict[str, str] = {}
    for entry in node.select(".info-item"):
        name = _text(entry.select_one(".info-item-name")).rstrip(":")
        value = _text(entry.select_one(".info-item-value"))
        if not name:
            continue
        if name in values and values[name] != value:
            _error("conflicting field: " + name)
        values[name] = value
    return values


def _price(value: str):
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:[,.][0-9]{1,2})?(?: ₽| руб\.)?", value):
        return None
    number = float(value.removesuffix(" ₽").removesuffix(" руб.").replace(" ", "").replace(",", "."))
    return number if math.isfinite(number) else None


def _period(value: str) -> dict:
    # Do not manufacture midnight or interpret result time as an auction time.
    clock = r"[0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2}"
    match = re.fullmatch(rf"({clock}) (?:–|—|-) ({clock})", value)
    if not match:
        return {}
    try:
        start, end = (to_moscow_datetime(datetime.strptime(v, "%d.%m.%Y %H:%M")) for v in match.groups())
    except ValueError:
        return {}
    return {"startDate": start.isoformat(), "endDate": end.isoformat()} if start is not None and end is not None and start <= end else {}


def parse_demo_card(url: str, html: str) -> ConnectorPage:
    path = _path(url)
    if not path.startswith("/biddings/"):
        _error("not a card")
    guid = _guid(path.removeprefix("/biddings/"))
    soup = _dom(html)
    # Independent same-procedure UI link corroborates the address-bar ID.
    if not soup.select_one(f"a[href='/biddings/{guid}/lots']"):
        _error("procedure lot link absent or mismatched")
    return _parse_individual_cards(url, guid, html, soup, demo=True)


def _parse_individual_cards(url: str, guid: str, html: str, soup, *, demo: bool, procedure_number: str | None = None) -> ConnectorPage:
    lot_cards = soup.select("bidding-lot-card")
    if not lot_cards:
        _error("no individual lot rows")
    # Remove native individual components from the procedure-level field scope.
    procedure = BeautifulSoup(html, "html.parser")
    for node in procedure.select("bidding-lot-card"):
        node.decompose()
    fields = _labels(procedure)
    card = {"biddingPeriod": _period(fields.get("Период торгов", "")), "applicationPeriod": _period(fields.get("Прием заявок", "")), "type": {"code": {
        "Открытый аукцион": "OpenAuction", "Закрытый аукцион": "CloseAuction",
        "Публичное предложение": "PublicOffer", "Открытый конкурс": "OpenConcours",
        "Закрытый конкурс": "CloseConcours",
    }.get(fields.get("Вид торгов", ""))}}
    items = []
    seen = set()
    for node in lot_cards:
        match = re.fullmatch(r"Лот №\s*([1-9][0-9]*)", _text(node.select_one(".lot-item-header-name")))
        if not match or int(match[1]) in seen:
            _error("missing or duplicate individual lot number")
        number = int(match[1])
        seen.add(number)
        values = _labels(node)
        description = _text(node.select_one(".lot-item-tradeobject"))
        if not description:
            _error("property description missing")
        status = {"Объявлены торги": "BiddingDeclared", "Открыт прием заявок": "ApplicationSessionStarted",
                  "Открыт приём заявок": "ApplicationSessionStarted"}.get(_text(node.select_one(".lot-item-status-name")), "")
        lot = {"number": number, "tradeObject": description, "status": {"code": status},
               "classifiers": [_text(n) for n in node.select(".lot-item-classifiers-element")],
               "startPrice": _price(values.get("Начальная цена", ""))}
        if "Текущая цена" in values:
            lot["currentPrice"] = _price(values["Текущая цена"])
        item = FedresursBiddingsConnector._normalize(guid, {"number": procedure_number}, card, lot)
        item.source_system = DEMO_HOST if demo else "fedresurs-browser-candidate"
        item.source = "fedresurs-demo" if demo else "fedresurs-browser-candidate"
        item.detail_level = "demo_browser_candidate" if demo else "public_browser_dom_candidate"
        item.lot_url = url
        item.source_url = url
        item.raw_data["demo_only"] = demo
        item.raw_data["browser_capture_candidate"] = True
        item.raw_data["browser_field_provenance"] = {
            "application_period": "Прием заявок" if card["applicationPeriod"] else None,
            "start_price": "Начальная цена" if item.start_price is not None else None,
            "trade_period": _period(fields.get("Период торгов", "")),
        }
        items.append(item)
    return ConnectorPage(items, metadata={"demo_only": demo, "candidate_only": True, "observed_individual_lots": len(items),
        "catalogue_end_reached": False, "catalogue_walk_complete": False,
        "complete_source_inventory": False, "archival_enabled": False})
