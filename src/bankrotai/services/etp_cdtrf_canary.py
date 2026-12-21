"""CDTRF property canary: official public API and Nuxt-validated details.

No scheduled ingestion, no missing-lot archiving. An administrator may inspect
a single JSON page or, if explicitly enabled, import one exact trade/lot pair.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from fastapi import APIRouter, Depends, HTTPException, Path, Query

from bankrotai.connectors.registry.captured_etp_api import parse_cdtrf_api_page
from bankrotai.connectors.registry.cdtrf_public import parse_detail
from bankrotai.domain import NormalizedLot
from bankrotai.logic import classify_category
from bankrotai.services.asset_category import explicit_nonproperty_category

API = "https://torgi.cdtrf.ru/api/Trade/trades"
BASE = "https://torgi.cdtrf.ru/trades/"
# CDTRF regularly needs more than the generic three-second network window.
# The operator catalogue sync is intentionally infrequent, so prefer a bounded
# wait over rejecting the whole source before its first durable checkpoint.
REQUEST_TIMEOUT = (5, 20)
MAX_RESPONSE = 2_000_000
# Shares and lease rights are legitimate property lots selected by CDTRF's
# official real-estate categories.  They must retain their legal nature, not
# be silently promoted as an unrestricted sale of the underlying object.
PROPERTY_RIGHT = re.compile(
    r"(?iu)(?:\b\d+\s*/\s*\d+\s*дол[яиею]|дол[яиею]\s+в\s+праве|прав[оа]\s+аренд[ыа])"
)
# A receivable merely referring to property is not itself a property lot.
NON_PROPERTY_CLAIM = re.compile(r"(?iu)(?:прав[оа]\s+требовани[яй]|дебиторск)")
PROPERTY = frozenset({
    "apartment", "living", "house", "land", "parking", "commercial_room",
    "commercial_building", "commercial_building_with_land",
    "unfinished", "complex", "real_estate",
})
ID = re.compile(r"^[1-9]\d{2,11}$")


class CdtrfCanaryError(ValueError):
    response: requests.Response | None = None


def _http_get(session: requests.Session, url: str, *, accepts: str) -> requests.Response:
    if url != API and not (url.startswith(BASE) and ID.fullmatch(url[len(BASE):])):
        raise CdtrfCanaryError("Unknown CDTRF URL")
    response = session.get(
        url, allow_redirects=False, timeout=REQUEST_TIMEOUT,
        headers={"Accept": accepts, "User-Agent": "TORGI-CDTRF-canary/1"},
    )
    if response.status_code != 200:
        error = CdtrfCanaryError(f"CDTRF HTTP {response.status_code}")
        error.response = response
        raise error
    if len(response.content) > MAX_RESPONSE:
        raise CdtrfCanaryError("CDTRF response exceeds size cap")
    return response


def preview_cdtrf_public_api(page: int = 1, *, session: requests.Session | None = None) -> dict:
    """Official JSON filter from observed browser network; no PII extraction."""
    if not 1 <= page <= 5:
        raise CdtrfCanaryError("Canary preview limited to the first five pages")
    endpoint = f"{API}?Declare=true&RecieveReq=true&PageSize=20&PageNum={page}"
    own = session or requests.Session()
    # Checked URL plus literal query keys, no external redirect.
    response = own.get(
        endpoint, allow_redirects=False, timeout=REQUEST_TIMEOUT,
        headers={"Accept": "application/json", "User-Agent": "TORGI-CDTRF-canary/1"},
    )
    if response.status_code != 200 or len(response.content) > MAX_RESPONSE:
        raise CdtrfCanaryError("CDTRF API inaccessible or oversized")
    if "json" not in response.headers.get("Content-Type", "").lower():
        raise CdtrfCanaryError("CDTRF API is not JSON")
    data = parse_cdtrf_api_page(response.json(), page_num=page)
    return {"source": "cdtrf.ru", "page": page,
            "candidate_count": len(data["property_candidates"]),
            "candidates": data["property_candidates"],
            "complete_source_inventory": False, "database_writes": 0,
            "safe_for_archival": False, "ready_for_production_sync": False}



def _official_moscow_time(raw: object):
    """No guessing from missing or malformed times; timezone-aware source date."""
    if raw in (None, ""):
        return None
    if not isinstance(raw, str):
        raise CdtrfCanaryError("CDTRF_INVALID_TIME")
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
        try:
            return datetime.strptime(raw.strip(), fmt).replace(
                tzinfo=ZoneInfo("Europe/Moscow")
            )
        except ValueError:
            pass
    raise CdtrfCanaryError("CDTRF_INVALID_TIME")



def round_auction_time(detail, now):
    """Use only the selected lot's Dutch auction schedule, including its last historical round."""
    explicit = _official_moscow_time(detail.get("auction_start"))
    if explicit or detail.get("trade_type") != "Публичный голландский аукцион":
        return explicit
    rounds: list[datetime] = []
    for period in detail.get("price_periods") or []:
        start, end, clock = (_official_moscow_time(period.get(k)) for k in ("start", "end", "auction_time"))
        if not start or not end or not clock or not start <= end <= clock or (rounds and start <= rounds[-1]):
            return None
        rounds.append(clock)
    return next((clock for clock in rounds if clock >= now), rounds[-1] if rounds else None)


def fetch_verified_cdtrf_lot(trade_id: str, lot_id: str,
                             *, session: requests.Session | None = None) -> NormalizedLot:
    if not ID.fullmatch(trade_id) or not ID.fullmatch(lot_id):
        raise CdtrfCanaryError("Invalid CDTRF trade/lot numeric identifier")
    url = BASE + trade_id
    own = session or requests.Session()
    html = _http_get(own, url, accepts="text/html")
    if "text/html" not in html.headers.get("Content-Type", "").lower():
        raise CdtrfCanaryError("Expected HTML detail")
    detail = parse_detail(html.text, url)
    if detail["trade_id"] != trade_id or detail["trade_lot_id"] != lot_id:
        raise CdtrfCanaryError("Detail lot ID differs from the requested lot")
    title = detail["title"]
    # The auction title often names only the debtor. The property itself
    # is identified in the Nuxt lotInfo, independently of the HTML heading.
    property_description = str(detail.get("property_description") or "").strip()
    category_label = str(detail.get("category_label") or "").strip()
    evidence = f"{title} {property_description}"
    if NON_PROPERTY_CLAIM.search(evidence):
        raise CdtrfCanaryError("CDTRF_NON_PROPERTY_CLAIM")
    property_right_kind = "property_right" if PROPERTY_RIGHT.search(evidence) else "ownership"
    if category_label and ("движим" in category_label.casefold()
                           and "недвижим" not in category_label.casefold()):
        raise CdtrfCanaryError("CDTRF_CATEGORY_UNVERIFIED")
    if explicit_nonproperty_category(property_description) == "commodity":
        raise CdtrfCanaryError("CDTRF_CATEGORY_UNVERIFIED")
    category = classify_category(title, f"{property_description} {category_label}")
    status = detail["source_status_code"]
    mapped = {
        "Declare": "scheduled", "RecieveReq": "active",
        "DefinePart": "scheduled", "TradeGo": "active",
        "SummingUp": "closed",  # bidding over; no longer open for purchase
        "NotHeld": "failed",  # literal official status: Торги не состоялись
        "Complete": "completed",  # Торги завершены
        "SignContract": "completed",  # Подписан договор
        "Cancel": "cancelled",  # Торги отменены
        "Suspend": "paused",  # Explicit suspension is not a completed sale.
    }.get(status)
    if category not in PROPERTY:
        raise CdtrfCanaryError("CDTRF_CATEGORY_UNVERIFIED")
    if detail.get("initial_price_rub") is None:
        raise CdtrfCanaryError("CDTRF_PRICE_MISSING")
    if mapped is None:
        raise CdtrfCanaryError("CDTRF_STATUS_UNRECOGNIZED")
    return NormalizedLot(
        external_id=f"cdtrf:{lot_id}", source="cdtrf.ru",
        source_system="cdtrf.ru", title=(property_description or title)[:600],
        description=property_description or title,
        category=category, region_slug=None,
        region_name=detail.get("region_label") or None,
        address=detail.get("property_address") or None,
        cadastral_number=detail["cadastral_number"],
        vin=None, area=None,
        start_price=float(detail["initial_price_rub"]),
        current_price=None, auction_status=mapped,
        lot_url=url, source_url=url, detail_level="public_detail",
        raw_data={
            "evidence": "url_html_nuxt_identity_match",
            "category_label": category_label,
            "category_evidence": "lotInfo_and_official_badge",
            "trade_id": trade_id, "trade_lot_id": lot_id,
            "source_status_text": detail.get("source_status_text"),
            "source_status_code": status,
            "region_id": detail.get("region_id"),
            "property_right_kind": property_right_kind,
            "cadastral_missing": not bool(detail.get("cadastral_number")),
            "source_coordinates": detail.get("coordinates"),
            "price_periods": detail.get("price_periods", []),
            "current_price_unverified": True,
            # A divergent H1 is not evidence of a different lot when the
            # official trade ID, tradeLotId and individual price still match.
            # Preserve this visible disagreement for operator review.
            "html_title_matches_nuxt_lot_name": detail.get(
                "html_title_matches_nuxt_lot_name", True
            ),
            "source_title_disagreement_review_required": detail.get(
                "source_title_disagreement_review_required", False
            ),
            "title_evidence": detail.get("title_evidence", "legacy_html_nuxt_match"),
            "complete_source_inventory": False,
            "auction_dates_contract_version": 1,
            "sealed_result_at": detail.get("result_time") if detail.get("sealed_price") else None,
        },
        procedure_number=trade_id, platform_name="ЦДТ",
        application_start_at=_official_moscow_time(detail.get("application_start")),
        application_deadline=_official_moscow_time(detail.get("application_end")),
        auction_at=round_auction_time(detail, datetime.now(ZoneInfo("Europe/Moscow"))),
        auction_timezone="Europe/Moscow",
        auction_type=detail.get("trade_type") or None,
        efresb_message_number=str(detail["efrsb_message_id"]) if detail.get("efrsb_message_id") else None,
        public_offer_schedule=detail.get("price_periods") or None,
    )


def create_cdtrf_canary_router(require_admin):
    router = APIRouter(prefix="/api/etp/pilots", tags=["ETP canary"])

    @router.get("/cdtrf.ru/preview")
    async def preview(page: int = Query(1, ge=1, le=2), _actor=Depends(require_admin)):
        try:
            return await asyncio.to_thread(preview_cdtrf_public_api, page)
        except Exception as exc:
            raise HTTPException(status_code=502, detail="CDTRF public API unavailable") from exc

    @router.post("/cdtrf.ru/import/{trade_id}/{lot_id}")
    async def import_exact(
        trade_id: str = Path(pattern=r"^[1-9]\d{2,11}$"),
        lot_id: str = Path(pattern=r"^[1-9]\d{2,11}$"),
        actor=Depends(require_admin),
    ):
        if os.environ.get("ETP_CDTRF_CANARY_IMPORT_ENABLED") != "1":
            raise HTTPException(status_code=403, detail="CDTRF canary import disabled")
        try:
            lot = await asyncio.to_thread(fetch_verified_cdtrf_lot, trade_id, lot_id)
        except Exception as exc:
            raise HTTPException(status_code=422, detail="CDTRF detail verification failed") from exc
        from bankrotai.db import session_scope
        from bankrotai.services.etp_canary_persistence import (persist_canary_lot, CanaryDuplicateReviewRequired)
        with session_scope() as session:
            try:
                persisted = persist_canary_lot(session, lot, str(actor.id))
            except CanaryDuplicateReviewRequired as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return {"id": persisted.id, "source_system": "cdtrf.ru",
                    "external_id": lot.external_id,
                    "requires_geocoding_and_map_publication": True,
                    "automatic_sync_enabled": False,
                    "missing_lot_archival_enabled": False}
    return router
