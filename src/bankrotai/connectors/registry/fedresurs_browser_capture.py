"""Offline, non-archiving candidate validation of public browser captures.

No backend calls here. The JSON schema is an explicit recorded browser-response
contract, not proof that an unobserved production UI uses the same selectors.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, NoReturn
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from bankrotai.connectors.base import ConnectorPage
from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector, FedresursPublicError
from bankrotai.services.electro_torgi_verification import is_verification_document

ORIGIN = "https://fedresurs.ru"
_SCOPE = "fedresurs_browser_active_candidate_v1"
_CAP = 10_000


def _fail(message: str) -> NoReturn:
    raise FedresursPublicError("Fedresurs browser capture: " + message)


def _url(value: str) -> tuple[str, dict[str, str]]:
    p = urlsplit(value)
    if p.scheme != "https" or p.netloc != "fedresurs.ru" or p.fragment or "%" in p.path:
        _fail("unexpected public origin or URL")
    q = parse_qs(p.query, keep_blank_values=True, strict_parsing=True)
    if any(len(v) != 1 for v in q.values()):
        _fail("duplicate URL parameter")
    return p.path, {k: v[0] for k, v in q.items()}


def _guid(value: Any) -> str:
    try:
        guid = str(UUID(str(value)))
    except ValueError:
        _fail("invalid procedure GUID")
    if value != guid:
        _fail("noncanonical procedure GUID")
    return guid


def _pages(responses: list[tuple[dict[str, str], Any]], *, catalogue: bool) -> list[dict]:
    """Prove stable totals and contiguous offsets independently for both scopes."""
    expected = 0
    total = None
    result: list[dict] = []
    if not responses:
        _fail("missing paginated responses")
    for q, payload in responses:
        required = {"limit", "offset"} | ({"onlyAvailableToParticipate"} if catalogue else set())
        if set(q) != required or (catalogue and q["onlyAvailableToParticipate"] != "true"):
            _fail("unexpected or unverified filter scope")
        if not (q["offset"].isascii() and q["offset"].isdigit() and q["limit"].isascii() and q["limit"].isdigit()):
            _fail("invalid pagination")
        offset, limit = int(q["offset"]), int(q["limit"])
        if offset != expected or not 1 <= limit <= 15:
            _fail("noncontiguous or repeated pagination")
        rows, found = FedresursBiddingsConnector._page(payload)
        if total is None:
            total = found
        elif total != found or expected >= total:
            _fail("changed total or extra terminal page")
        if total >= _CAP or len(rows) != min(limit, total - expected):
            _fail("capped or incomplete pagination")
        result.extend(rows)
        expected += len(rows)
    if expected != total:
        _fail("missing terminal page")
    return result


def _allow(obj: dict, keys: tuple[str, ...]) -> dict:
    return {key: obj[key] for key in keys if key in obj}


def _public_card(card: dict) -> dict:
    result = _allow(card, ("number", "applicationPeriod", "biddingPeriod", "type", "status"))
    # Explicit field allowlists; never keep debtor, organizer, manager or legal case.
    for name in ("applicationPeriod", "biddingPeriod"):
        if name in result:
            result[name] = _allow(result[name], ("startDate", "endDate"))
    for name in ("type", "status"):
        if name in result:
            result[name] = _allow(result[name], ("code",))
    if isinstance(card.get("message"), dict):
        result["message"] = _allow(card["message"], ("number", "datePublish"))
    return result


def _public_lot(lot: dict) -> dict:
    result = _allow(lot, ("number", "tradeObject", "classifiers", "startPrice", "currentPrice",
                          "advancePercent", "stepPricePercent", "stepPrice", "status"))
    if "status" in result:
        result["status"] = _allow(result["status"], ("code",))
    return result


def parse_browser_capture(documents: list[dict]) -> ConnectorPage:
    """Normalize exact captured public procedure/lot responses; never publish.

    Each document is an ordinary UI navigation plus UI-triggered XHR observations.
    A valid capture is only candidate evidence, never a fresh server receipt.
    Caller must supply already sanitized property-only content.
    """
    catalogue = []
    cards: dict[str, dict] = {}
    lots: dict[str, list] = defaultdict(list)
    for doc in documents:
        path, query = _url(doc["url"])
        if doc.get("status") != 200 or is_verification_document(doc.get("html", "")):
            _fail("access refusal or verification document")
        if not isinstance(doc.get("html"), str) or not doc["html"].strip():
            _fail("missing rendered document")
        if path == "/biddings":
            if query.get("onlyAvailableToParticipate") != "true":
                _fail("UI filter not selected")
            guid = None
        elif path.startswith("/biddings/") and not query:
            guid = _guid(path.removeprefix("/biddings/"))
        else:
            _fail("unrecognized public UI route")
        for response in doc["responses"]:
            if response.get("status") != 200 or response.get("method") != "GET" or response.get("resource_type") not in {"XHR", "Fetch"}:
                _fail("non-public or unsuccessful UI request")
            target, params = _url(response["url"])
            payload = response["json"]
            if guid is None and target == "/backend/biddings":
                catalogue.append((params, payload))
            elif guid and target == f"/backend/biddings/{guid}" and not params:
                if guid in cards or not isinstance(payload, dict):
                    _fail("duplicate or malformed card")
                if payload.get("guid", guid) != guid:
                    _fail("card identity mismatch")
                cards[guid] = _public_card(payload)
            elif guid and target == f"/backend/biddings/{guid}/lots":
                lots[guid].append((params, payload))
            else:
                _fail("response not attributable to its public UI route")
    rows = _pages(catalogue, catalogue=True)
    by_guid = {_guid(row.get("guid")): row for row in rows}
    if len(by_guid) != len(rows) or set(by_guid) != set(cards) or set(cards) != set(lots):
        _fail("duplicate or missing procedure details")
    items = []
    unresolved = 0
    for guid, bidding in by_guid.items():
        numbers = set()
        for row in _pages(lots[guid], catalogue=False):
            number = row.get("number")
            if type(number) is not int or number < 1 or number in numbers:
                _fail("duplicate or invalid individual lot number")
            numbers.add(number)
            safe_bidding = _allow(bidding, ("number", "type", "dateCreate"))
            item = FedresursBiddingsConnector._normalize(guid, safe_bidding, cards[guid], _public_lot(row))
            item.source_system = "fedresurs-browser-candidate"
            item.source = "fedresurs-browser-candidate"
            item.detail_level = "public_browser_capture_candidate"
            item.raw_data["browser_capture_candidate"] = True
            if (item.auction_status == "unknown" or item.start_price is None or not item.application_start_at
                    or not item.application_deadline or not item.auction_type
                    or (item.raw_data.get("auction_at_applicable") is not False and not item.auction_at)):
                unresolved += 1
            items.append(item)
    return ConnectorPage(items=items, metadata={"source_scope": _SCOPE, "candidate_only": True,
        "observed_procedures": len(rows), "observed_lots": len(items), "unresolved_lots": unresolved,
        "capture_terminal_proof": True, "catalogue_walk_complete": False,
        "catalogue_end_reached": False, "complete_source_inventory": False, "archival_enabled": False})
