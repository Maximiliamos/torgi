"""Resolve a mirror's platform link without changing persisted lot ownership."""
from __future__ import annotations

import re
from urllib.parse import unquote
from datetime import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import _processed_lot_cadastral_numbers

_MIRROR = "torgi-russia.ru"
_RAD = re.compile(r"https://sales\.lot-online\.ru/e-auction/auctionLotProperty\.xhtml\?parm=lotUnid=([0-9]+);mode=just")
_GIS = re.compile(r"https://torgi\.gov\.ru/new/public/lots/lot/(\d{20}_[1-9]\d*)(?:/\(lotInfo:info\))?/?(?:\?fromRec=false)?")
# Only recognized procedure routes. A procedure may contain several lots.
_ROUTES = {
    "fabrikant.ru": r"https://www\.fabrikant\.ru/v2/trades/procedure/(?:lot/)?view/([\w-]+)(?:/[\w-]+)?",
    "cdtrf.ru": r"https://torgi\.cdtrf\.ru/trades/(\d+)",
    "m-ets.ru": r"https://m-ets\.ru/(\d+)(?:-\d+)?",
    "nistp.ru": r"https://nistp\.ru/bankrot/trade_view\.php\?trade_nid=(\d+)",
    "sistematorg.com": r"https://sistematorg\.com/trade_view\.php\?trade_nid=(\d+)",
    "etp-profit.ru": r"https://etp-profit\.ru/oaof/(\d+)(?:/lots/\d+)?",
    "ausib.ru": r"https://ausib\.ru/trade/view/purchase/general\.html\?id=(\d+)(?:&lotNumber=(\d+)#lotNumber\2)?",
}


def _matches_link(mirror: SourceLot, native: SourceLot) -> bool:
    raw = mirror.raw_data if isinstance(mirror.raw_data, dict) else {}
    if mirror.source_system == "fedresurs.ru":
        bidding = raw.get("bidding")
        if not isinstance(bidding, dict) or not isinstance(bidding.get("tradePlace"), dict):
            return False
        number = str(bidding.get("number"))
        item = str(raw.get("lot_number"))
        return bool(native.source_system == "cdtrf.ru"
                    and bidding["tradePlace"].get("name") == "Центр дистанционных торгов"
                    and number.isdigit() and item.isdigit() and native.procedure_number == number
                    and native.source_url == f"https://torgi.cdtrf.ru/trades/{number}"
                    and re.match(rf"Лот\s*№\s*{item}\b", native.title or "", re.I))
    gis = raw.get("gis_torgi_url")
    if gis:
        match = _GIS.fullmatch(str(gis))
        return bool(match and native.source_system == "torgi.gov.ru"
                    and native.external_id == f"torgi_gov:{match[1]}")
    if native.source_system == "lot-online.ru":
        facts = native.raw_data if isinstance(native.raw_data, dict) else {}
        if facts.get("primary_auction_identity_verified") is not True:
            return False
        left = _RAD.fullmatch(unquote(mirror.etp_url or ""))
        right = _RAD.fullmatch(unquote(str(facts.get("primary_auction_url") or "")))
        return bool(left and right and left[1] == right[1])
    route = _ROUTES.get(native.source_system)
    if not route:
        return False
    link = (mirror.etp_url or "").rstrip("/")
    url = (native.source_url or "").rstrip("/")
    target = re.fullmatch(route, link, re.ASCII)
    actual = re.fullmatch(route, url, re.ASCII)
    if not target or not actual or target[1] != actual[1]:
        return False
    # A lot-specific mirror link must never be downgraded to procedure proof.
    if ("/lot/view/" in link or "/lots/" in link or "&lotNumber=" in link
            or (native.source_system == "m-ets.ru" and "-" in link.split("/")[-1])):
        return link == url
    return True


def mirror_target_id(session: Session, lot: ProcessedLot, mirror: SourceLot) -> int | None:
    if mirror.source_system not in {_MIRROR, "fedresurs.ru"} or lot.duplicate_of_id is not None:
        return None
    assets = _processed_lot_cadastral_numbers(lot)
    if (not assets or mirror.cadastral_number not in assets
            or not lot.start_price or lot.start_price <= 0 or lot.start_price != mirror.start_price):
        return None
    schedule: tuple
    if mirror.application_deadline is None:
        # A notice alone is never sufficient. Require a direct lot reference
        # and a matching full description when the mirror omits the deadline.
        raw = mirror.raw_data if isinstance(mirror.raw_data, dict) else {}
        direct = _GIS.fullmatch(str(raw.get("gis_torgi_url") or ""))
        if not direct or mirror.source_system != _MIRROR or len(lot.description or "") < 100:
            return None
        schedule = (SourceLot.external_id == f"torgi_gov:{direct[1]}", ProcessedLot.description == lot.description)
    else:
        schedule = (SourceLot.application_deadline == mirror.application_deadline,)
    # Indexed by cadastral number. Fail closed on ambiguous or crowded results.
    rows = session.execute(
        select(ProcessedLot, SourceLot)
        .join(SourceLot, SourceLot.processed_lot_id == ProcessedLot.id)
        .where(
            SourceLot.cadastral_number == mirror.cadastral_number,
            *schedule,
            SourceLot.start_price == lot.start_price,
            SourceLot.source_system.in_([*_ROUTES, "torgi.gov.ru", "lot-online.ru"]),
            SourceLot.source_system == ProcessedLot.source_system,
            SourceLot.external_id == ProcessedLot.external_id,
            ProcessedLot.duplicate_of_id.is_(None),
            ProcessedLot.is_archived == lot.is_archived,
        ).limit(25)
    ).all()
    if len(rows) > 24:
        return None
    matches = [
        candidate.id for candidate, source in rows
        if _matches_link(mirror, source)
        and candidate.start_price == lot.start_price
        and _processed_lot_cadastral_numbers(candidate) == assets
        and (not source.auction_at or not mirror.auction_at or source.auction_at == mirror.auction_at
             or (source.source_system == "lot-online.ru" and mirror.auction_at.time() == time.min
                 and source.auction_at.date() == mirror.auction_at.date()))
    ]
    return matches[0] if len(matches) == 1 else None
