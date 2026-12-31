from __future__ import annotations
from bankrotai.services.source_enum import source_enum_text

import logging
import re
from difflib import SequenceMatcher
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import String, asc, cast, desc, func, or_, select, update
from sqlalchemy.orm import Session

from bankrotai.domain import NormalizedLot
from bankrotai.business_time import to_moscow_datetime
from bankrotai.regions import normalize_region_code
from bankrotai.db import (
    LotGeoSnapshot,
    LotPriceEvent,
    LotStatusHistory,
    LotStatusEvent,
    LotEventSubscription,
    LotNote,
    LotWorkflowState,
    CanonicalLot,
    ProcessedLot,
    SourceLot,
    Watchlist,
    WatchlistLot,
    WorkflowTask,
)
from bankrotai.geo import enrich_lot_geo
from bankrotai.services.map_payload import ENDED_STATUSES
from bankrotai.core import get_region_query_values, utc_now # Assuming utc_now exists or I should use datetime.now(timezone.utc)
from bankrotai.services.dedupe_scan import iter_primary_processed_lots

logger = logging.getLogger(__name__)

# --- Classifiers ---

from bankrotai.services.asset_category import classify_category

# --- Ingest Utils ---

def _to_decimal(value: float | None) -> Decimal | None:
    if value is None: return None
    return Decimal(f"{value:.2f}")


def _raw_value(raw: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = raw.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    cleaned = str(value).replace("\xa0", " ").replace(" ", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _to_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    if value in (None, ""):
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
        return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
    except ValueError:
        pass
    for fmt in ("%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    return None

def _canonical_key(normalized: NormalizedLot, *, isolate_source: bool = False) -> str:
    # A cadastral number identifies an asset, not a specific auction sale.
    # Explicitly proven copies use canonical_hint; no implicit cross-sale aliasing.
    return f"source:{normalized.source_system}:{normalized.external_id}"


def _clean_cadastral(value: Any) -> str | None:
    text = re.sub(r"\s+", "", str(value or ""))
    return text if re.fullmatch(r"\d{1,2}:\d{1,2}:\d{4,10}:\d+", text) else None


def _normalized_lot_cadastral_numbers(normalized: NormalizedLot) -> set[str]:
    raw = normalized.raw_data if isinstance(normalized.raw_data, dict) else {}
    values: list[Any] = [normalized.cadastral_number]
    extra = raw.get("cadastral_numbers")
    if isinstance(extra, (list, tuple, set)):
        values.extend(extra)
    elif extra:
        values.extend(re.findall(r"\d{1,2}\s*:\s*\d{1,2}\s*:\s*\d{4,10}\s*:\s*\d+", str(extra)))
    return {cleaned for value in values if (cleaned := _clean_cadastral(value))}


def _processed_lot_cadastral_numbers(lot: ProcessedLot) -> set[str]:
    values: list[Any] = [lot.cadastral_number]
    if isinstance(lot.cadastral_numbers, list):
        values.extend(lot.cadastral_numbers)
    elif lot.cadastral_numbers:
        values.extend(re.findall(r"\d{1,2}\s*:\s*\d{1,2}\s*:\s*\d{4,10}\s*:\s*\d+", str(lot.cadastral_numbers)))
    return {cleaned for value in values if (cleaned := _clean_cadastral(value))}


def _identity_words(value: str | None) -> set[str]:
    words = re.findall(r"[0-9a-zа-яё]+", (value or "").casefold())
    ignored = {"российская", "федерация", "область", "район", "имущества", "имущество", "расположенное", "адресу"}
    return {word for word in words if len(word) > 1 and word not in ignored}


def _text_containment(left: str | None, right: str | None) -> float:
    left_words = _identity_words(left)
    right_words = _identity_words(right)
    if not left_words or not right_words:
        return 0.0
    return len(left_words & right_words) / min(len(left_words), len(right_words))


def _prices_match(left: Any, right: Any) -> bool:
    if left in (None, "") or right in (None, ""):
        return False
    left_value, right_value = float(left), float(right)
    tolerance = max(1.0, min(abs(left_value), abs(right_value)) * 0.001)
    return abs(left_value - right_value) <= tolerance


def _titles_identify_same_lot(left: str | None, right: str | None) -> bool:
    left_words = _identity_words(left)
    right_words = _identity_words(right)
    if min(len(left_words), len(right_words)) < 3:
        return False
    score = SequenceMatcher(None, (left or "").casefold(), (right or "").casefold()).ratio()
    return score >= 0.92


def _published_sale_url(lot: Any) -> tuple[str, int, str, str, str] | None:
    """Canonical lot-specific URL proof; never use a general catalogue page."""
    from urllib.parse import urlsplit

    for raw in (getattr(lot, "lot_url", None), getattr(lot, "source_url", None)):
        if not isinstance(raw, str) or not raw.strip():
            continue
        url = raw.strip()
        if re.search(r"\s", url):
            continue
        try:
            parsed = urlsplit(url)
            if (parsed.scheme != "https" or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None):
                continue
            port = parsed.port if parsed.port is not None else 443
        except ValueError:
            continue
        path = parsed.path.rstrip("/")
        # Generic paths such as /catalog/real-estate are not publication
        # IDs. Query-only schemes need source-specific identity evidence.
        if not re.search(r"[0-9]", path.rsplit("/", 1)[-1]):
            continue
        # Some platforms use a fragment to select the lot within a sale.
        # Never discard that evidence or equate separate endpoints/ports.
        return (parsed.hostname.lower(), port, path, parsed.query, parsed.fragment)
    return None


def _same_published_sale_url(left: Any, right: Any) -> bool:
    one, two = _published_sale_url(left), _published_sale_url(right)
    return one is not None and one == two


def _same_cross_source_lot(existing: ProcessedLot, normalized: NormalizedLot) -> bool:
    if (existing.source_system or "").casefold() == (normalized.source_system or "").casefold():
        return False
    # A cadastral number, an identical address/title and even the same price
    # identify an ASSET, not the same sale. Only matching original lot URLs
    # together with cadastral evidence qualify for automatic cross-source merge.
    # Other pairs require reviewed manual merge, preserving provenance.
    existing_assets = _processed_lot_cadastral_numbers(existing)
    incoming_assets = _normalized_lot_cadastral_numbers(normalized)
    return bool(existing_assets and existing_assets == incoming_assets
                and _same_published_sale_url(existing, normalized))


def _find_cross_source_processed_lot(session: Session, normalized: NormalizedLot) -> ProcessedLot | None:
    candidates: list[ProcessedLot] = []
    cadastral_numbers = _normalized_lot_cadastral_numbers(normalized)
    if cadastral_numbers:
        candidates.extend(session.scalars(select(ProcessedLot).where(
            ProcessedLot.duplicate_of_id.is_(None),
            ProcessedLot.source_system != normalized.source_system,
            ProcessedLot.cadastral_number.in_(cadastral_numbers),
        )).all())
    price = normalized.current_price or normalized.start_price
    if price is not None:
        tolerance = max(1.0, abs(float(price)) * 0.001)
        candidates.extend(session.scalars(select(ProcessedLot).where(
            ProcessedLot.duplicate_of_id.is_(None),
            ProcessedLot.source_system != normalized.source_system,
            or_(
                ProcessedLot.current_price.between(float(price) - tolerance, float(price) + tolerance),
                ProcessedLot.start_price.between(float(price) - tolerance, float(price) + tolerance),
            ),
        )).all())
    seen: set[int] = set()
    for candidate in candidates:
        if candidate.id in seen:
            continue
        seen.add(candidate.id)
        if _same_cross_source_lot(candidate, normalized):
            return candidate
    return None


def _promote_active_projection(
    session: Session,
    *,
    archived_primary: ProcessedLot,
    active_projection: ProcessedLot,
) -> ProcessedLot:
    """Promote a newly active source projection without losing user state."""
    active_projection.duplicate_of_id = None
    active_projection.is_archived = False
    active_projection.archived_at = None
    active_projection.review_status = active_projection.review_status or archived_primary.review_status
    archived_primary.duplicate_of_id = active_projection.id

    session.execute(
        update(ProcessedLot)
        .where(ProcessedLot.duplicate_of_id == archived_primary.id, ProcessedLot.id != active_projection.id)
        .values(duplicate_of_id=active_projection.id)
    )
    for model in (Watchlist, WatchlistLot, LotNote, WorkflowTask, LotWorkflowState, LotEventSubscription):
        session.execute(update(model).where(model.lot_id == archived_primary.id).values(lot_id=active_projection.id))

    def latest_geo(lot_id: int) -> LotGeoSnapshot | None:
        return session.scalar(
            select(LotGeoSnapshot)
            .where(LotGeoSnapshot.lot_id == lot_id)
            .order_by(LotGeoSnapshot.observed_at.desc(), LotGeoSnapshot.id.desc())
            .limit(1)
        )
    active_geo = latest_geo(active_projection.id)
    previous_manual_geo = session.scalar(
        select(LotGeoSnapshot)
        .where(
            LotGeoSnapshot.lot_id == archived_primary.id,
            or_(LotGeoSnapshot.geo_source == "manual", LotGeoSnapshot.geo_method == "manual_override"),
        )
        .order_by(LotGeoSnapshot.observed_at.desc(), LotGeoSnapshot.id.desc())
        .limit(1)
    )
    active_has_manual_geo = active_geo is not None and (
        active_geo.geo_source == "manual" or active_geo.geo_method == "manual_override"
    )
    previous_geo = (
        previous_manual_geo if previous_manual_geo is not None and not active_has_manual_geo
        else latest_geo(archived_primary.id) if active_geo is None
        else None
    )
    if previous_geo is not None:
        inherited_at = utc_now()
        session.add(LotGeoSnapshot(
            lot_id=active_projection.id,
            geo_source=previous_geo.geo_source,
            geo_method=previous_geo.geo_method,
            geo_confidence=previous_geo.geo_confidence,
            centroid_lat=previous_geo.centroid_lat,
            centroid_lon=previous_geo.centroid_lon,
            observed_at=inherited_at,
            geometry_json=previous_geo.geometry_json,
            trace_reason=f"Promoted canonical sibling; inherited from lot {archived_primary.id}",
            source_checked_at=previous_geo.source_checked_at,
            metadata_json={**(previous_geo.metadata_json or {}), "inherited_from_lot_id": archived_primary.id},
        ))
        active_projection.current_geo_lat = previous_geo.centroid_lat
        active_projection.current_geo_lon = previous_geo.centroid_lon
        active_projection.current_geo_source = previous_geo.geo_source
        active_projection.current_geo_confidence = previous_geo.geo_confidence
        active_projection.current_geo_observed_at = inherited_at
    primary_link = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == archived_primary.id))
    if primary_link is not None:
        canonical = session.get(CanonicalLot, primary_link.canonical_lot_id)
        if canonical is not None:
            # The promoted projection may still be referenced as the legacy
            # primary of a stale/orphan canonical row.  legacy_processed_lot_id
            # is unique, so explicitly release that old ownership before
            # assigning it to the canonical group that just promoted the
            # active projection.  SourceLot links remain authoritative.
            previous_owner = session.scalar(
                select(CanonicalLot).where(
                    CanonicalLot.legacy_processed_lot_id == active_projection.id,
                    CanonicalLot.id != canonical.id,
                )
            )
            if previous_owner is not None:
                previous_owner.legacy_processed_lot_id = None
                session.flush()
            canonical.legacy_processed_lot_id = active_projection.id
    return active_projection


def _sync_source_lot(
    session: Session,
    processed: ProcessedLot,
    normalized: NormalizedLot,
    canonical_hint: CanonicalLot | None = None, *, isolate_source: bool = False,
) -> SourceLot:
    raw = normalized.raw_data or {}
    preferred_key = _canonical_key(normalized, isolate_source=isolate_source)
    source_lot = session.scalar(
        select(SourceLot).where(
            SourceLot.source_system == normalized.source_system,
            SourceLot.external_id == normalized.external_id,
        )
    )
    canonical = canonical_hint or (
        session.get(CanonicalLot, source_lot.canonical_lot_id) if source_lot else None
    ) or session.scalar(select(CanonicalLot).where(CanonicalLot.canonical_key == preferred_key))
    if canonical is None:
        existing_link = session.scalar(
            select(SourceLot).where(SourceLot.processed_lot_id == processed.id).order_by(SourceLot.id)
        )
        if existing_link is not None:
            canonical = session.get(CanonicalLot, existing_link.canonical_lot_id)
    if canonical is None:
        canonical = CanonicalLot(
            canonical_key=preferred_key,
            legacy_processed_lot_id=processed.id if source_lot is None else None,
            title=normalized.title,
            category=normalized.category,
            address=normalized.address,
            cadastral_number=normalized.cadastral_number,
            area=normalized.area,
        )
        session.add(canonical)
        session.flush()
    else:
        canonical.title = normalized.title or canonical.title
        canonical.address = normalized.address or canonical.address
        canonical.cadastral_number = normalized.cadastral_number or canonical.cadastral_number
        canonical.area = normalized.area if normalized.area is not None else canonical.area

    if source_lot is None:
        observed_at = utc_now()
        source_lot = SourceLot(
            canonical_lot_id=canonical.id, processed_lot_id=processed.id,
            source_system=normalized.source_system, external_id=normalized.external_id,
            first_seen_at=observed_at, last_seen_at=observed_at,
        )
        session.add(source_lot)
    elif source_lot.canonical_lot_id != canonical.id and preferred_key.startswith(("cadastral:", "efrsb:", "case:")):
        source_lot.canonical_lot_id = canonical.id

    source_lot.source_url = normalized.source_url or normalized.lot_url or source_lot.source_url
    source_lot.lot_url = normalized.lot_url or source_lot.lot_url
    source_lot.etp_url = _raw_value(raw, "etp_url")
    source_lot.title = normalized.title or source_lot.title
    source_lot.description = normalized.description or source_lot.description
    source_lot.category = normalized.category or source_lot.category
    source_lot.region_code = normalize_region_code(
        str(raw.get("region_code") or normalized.region_name or normalized.region_slug or "")
    )
    source_lot.region_name = normalized.region_name or source_lot.region_name
    source_lot.address = normalized.address or source_lot.address
    source_lot.cadastral_number = normalized.cadastral_number or source_lot.cadastral_number
    from bankrotai.services.bidexpert_exact_card_facts import retained_exact_initial_price
    source_lot.start_price = (_to_decimal(normalized.start_price) if normalized.start_price is not None
                              else retained_exact_initial_price(source_lot, normalized))
    source_lot.current_price = _to_decimal(normalized.current_price)
    source_lot.source_status = normalized.auction_status
    source_lot.platform_name = normalized.platform_name or _raw_value(raw, "etp", "platform_name", "trade_place")
    source_lot.platform_code = normalized.platform_code or _raw_value(raw, "etp_code", "platform_code")
    source_lot.procedure_number = normalized.procedure_number or _raw_value(raw, "procedure_number", "trade_number")
    from bankrotai.services.bidexpert_gis_evidence import preserve_bidexpert_notice
    if normalized.source_system == "bidexpert.ru":
        from bankrotai.services.source_verification_metadata import preserve_verification_metadata
        source_lot.notice_number = preserve_bidexpert_notice(
            normalized.notice_number or _raw_value(raw, "notice_number", "noticeNumber"),
            preserve_verification_metadata(raw, source_lot.raw_data),
            normalized.source_system, normalized.external_id, source_lot,
        )
    else:
        source_lot.notice_number = normalized.notice_number or _raw_value(raw, "notice_number", "noticeNumber")
    source_lot.efresb_message_number = normalized.efresb_message_number or _raw_value(
        raw, "efresb_message_number", "fedresurs_message_number"
    )
    source_lot.debtor_name = normalized.debtor_name or _raw_value(raw, "debtor", "debtor_name")
    source_lot.organizer_name = normalized.organizer_name or _raw_value(raw, "organizer", "organizer_name")
    source_lot.auction_manager_name = normalized.auction_manager_name or _raw_value(
        raw, "auction_manager", "arbitration_manager"
    )
    source_lot.bankruptcy_case_number = normalized.bankruptcy_case_number or _raw_value(
        raw, "bankruptcy_case_number", "case_number"
    )
    source_lot.deposit_amount = _to_decimal(
        normalized.deposit_amount if normalized.deposit_amount is not None else _to_float(_raw_value(raw, "deposit", "deposit_amount"))
    )
    source_lot.deposit_percent = normalized.deposit_percent or _to_float(_raw_value(raw, "deposit_percent"))
    source_lot.deposit_payment_details = normalized.deposit_payment_details or _raw_value(
        raw, "deposit_payment_details", "deposit_requisites"
    )
    source_lot.deposit_deadline = to_moscow_datetime(normalized.deposit_deadline) or to_moscow_datetime(_raw_value(raw, "deposit_deadline"))
    source_lot.application_start_at = to_moscow_datetime(normalized.application_start_at) or to_moscow_datetime(
        _raw_value(raw, "bidd_start_time", "application_start_at", "application_start")
    ) or source_lot.application_start_at
    source_lot.application_deadline = to_moscow_datetime(normalized.application_deadline) or to_moscow_datetime(
        _raw_value(raw, "bidd_end_time", "application_deadline")
    ) or source_lot.application_deadline
    source_lot.auction_at = to_moscow_datetime(normalized.auction_at) or to_moscow_datetime(
        _raw_value(raw, "auction_start_date", "auction_at")
    ) or source_lot.auction_at
    source_lot.auction_timezone = "Europe/Moscow"
    source_lot.published_at = to_moscow_datetime(normalized.published_at)
    source_lot.source_updated_at = _to_datetime(_raw_value(raw, "updated_at", "source_updated_at", "last_update"))
    source_lot.auction_step_amount = _to_decimal(
        normalized.auction_step_amount
        if normalized.auction_step_amount is not None
        else _to_float(_raw_value(raw, "auction_step", "auction_step_amount"))
    )
    source_lot.auction_step_percent = normalized.auction_step_percent or _to_float(
        _raw_value(raw, "auction_step_percent")
    )
    source_lot.auction_type = source_enum_text(normalized.auction_type) or source_enum_text(_raw_value(raw, "trade_type", "auction_type"))
    source_lot.public_offer_schedule = normalized.public_offer_schedule or _raw_value(raw, "public_offer_schedule")
    source_lot.next_interval_price = _to_decimal(
        normalized.next_interval_price
        if normalized.next_interval_price is not None
        else _to_float(_raw_value(raw, "next_interval_price"))
    )
    source_lot.next_price_reduction_at = to_moscow_datetime(normalized.next_price_reduction_at) or to_moscow_datetime(
        _raw_value(raw, "next_price_reduction_at")
    )
    source_lot.document_completeness = normalized.document_completeness or _raw_value(raw, "document_completeness")
    source_lot.inspection_procedure = normalized.inspection_procedure or _raw_value(raw, "inspection_procedure")
    source_lot.organizer_contact = normalized.organizer_contact or _raw_value(raw, "organizer_contact")
    from bankrotai.services.source_verification_metadata import preserve_verification_metadata
    source_lot.raw_data = preserve_verification_metadata(raw, source_lot.raw_data)
    source_lot.last_seen_at = utc_now()
    normalized_source_status = normalize_status(normalized.auction_status)
    if normalized_source_status == "closed":
        source_lot.is_active = False
        source_lot.is_archived = True
        source_lot.archived_at = source_lot.archived_at or utc_now()
        source_lot.archive_reason = "source_status"
    elif normalized_source_status in {"active", "scheduled"}:
        source_lot.is_active = True
        source_lot.is_archived = False
        source_lot.archived_at = None
        source_lot.archive_reason = None
    elif normalized_source_status == "unknown":
        source_lot.is_active = False
        source_lot.archive_reason = source_lot.archive_reason or "source_status_unverified"
    source_lot.missing_successful_runs = 0
    processed.region_code = source_lot.region_code or processed.region_code
    canonical.region_code = source_lot.region_code or canonical.region_code
    session.flush()
    return source_lot


def _ensure_processed_source_lot(session: Session, processed: ProcessedLot) -> SourceLot:
    existing = session.scalar(select(SourceLot).where(
        SourceLot.source_system == processed.source_system,
        SourceLot.external_id == processed.external_id,
    ))
    if existing is not None:
        if existing.processed_lot_id != processed.id:
            existing.processed_lot_id = processed.id
        return existing

    # Reconciliation must not silently attach a new sale to another sale's
    # historical cadastral-key canonical group.
    canonical_key = f"legacy:{processed.id}"
    canonical = session.scalar(select(CanonicalLot).where(CanonicalLot.canonical_key == canonical_key))
    if canonical is None:
        canonical = CanonicalLot(
            canonical_key=canonical_key,
            legacy_processed_lot_id=processed.id,
            title=processed.title,
            category=processed.category,
            address=processed.address,
            cadastral_number=processed.cadastral_number,
            area=processed.area,
        )
        session.add(canonical)
        session.flush()
    observed_at = utc_now()
    existing = SourceLot(
        canonical_lot_id=canonical.id, processed_lot_id=processed.id,
        source_system=processed.source_system, external_id=processed.external_id,
        source_url=processed.source_url or processed.lot_url,
        first_seen_at=observed_at, last_seen_at=observed_at,
    )
    session.add(existing)
    session.flush()
    return existing
# --- Pipelines (Geo & Status) ---

def build_geo_decision(city_slug: str, raw_payload: dict[str, Any], fallback_text: str = "") -> dict:
    address = raw_payload.get("address") or raw_payload.get("location") or fallback_text

    return {
        "geo_source": "fallback",
        "geo_method": "unresolved",
        "geo_confidence": "none",
        "centroid_lat": None,
        "centroid_lon": None,
        "needs_geo_check": True,
        "trace_reason": "Coordinates were not resolved; no synthetic fallback was assigned",
        "geometry_json": None,
        "metadata_json": {"address_used": address}
    }

def build_status_decision(raw_payload: dict[str, Any], fallback_status: str = "") -> dict: 
    raw_status = str(raw_payload.get("status") or fallback_status or "").lower() 
    dates = raw_payload.get("dates") or [] 
    date_text = " ".join( 
        f"{d.get('title', '')} {d.get('text', '')}" 
        for d in dates 
    ).lower() 

    text = f"{raw_status} {date_text}" 

    final_status = "unknown" 

    if any(word in text for word in ("заверш", "архив", "состоял", "продан")): 
        final_status = "closed" 
    elif any(word in text for word in ("опублик", "прием заявок", "приём заявок", "осталось", "до окончания")): 
        final_status = "active" 
    elif "начало торгов" in text: 
        final_status = "scheduled" 

    return { 
        "final_status": final_status, 
        "confidence": "medium", 
        "source": "primary", 
        "trace_reason": f"Normalized from raw status/dates: {text[:300]}" 
    } 

def normalize_status(status: str) -> str:
    value = (status or "").strip().lower()
    if not value:
        return "unknown"
    if any(token in value for token in ("closed", "completed", "finished", "заверш", "закрыт", "несостоя", "архив", "отмен", "прекращ", "окончен", "cancel", "expired", "failed", "archiv")):
        return "closed"
    if any(token in value for token in ("scheduled", "pending", "приём", "прием", "ожида")):
        return "scheduled"
    if any(token in value for token in ("active", "published", "open", "опублик", "идут торги")):
        return "active"
    if value in {"active", "scheduled", "closed", "unknown"}:
        return value
    return status.strip()
# --- Scoring Logic ---

def calculate_discount_percent(market_price: float | None, auction_price: float | None) -> float | None:
    if not market_price or not auction_price or market_price <= 0: return None
    return round(((market_price - auction_price) / market_price) * 100, 2)

def calculate_potential_profit(market_price: float | None, auction_price: float | None) -> float | None:
    if market_price is None or auction_price is None: return None
    return float(market_price - auction_price)

def calculate_rating( 
    discount_percent: float | None, 
    risk_score: int | None, 
    status: str = "active", 
    confidence: str = "low", 
    category: str = "", 
    legal_status: str | None = None, 
    address: str | None = None, 
    area: float | None = None, 
) -> float | None: 
    if discount_percent is None or risk_score is None: 
        return None 

    if status not in {"active", "scheduled"}: 
        return 0 

    score = 0.0 

    # Дисконт важен, но не должен доминировать 
    safe_discount = max(-50, min(discount_percent, 95)) 
    score += safe_discount * 0.35 

    # Риск 
    score += (10 - risk_score) * 3.0 

    # Базовая ликвидность по типу объекта 
    liquidity_by_category = { 
        "apartment": 20, 
        "house": 14, 
        "commercial_room": 10, 
        "commercial_building": 8, 
        "commercial_building_with_land": 8, 
        "land": 7, 
        "parking": 9, 
        "unfinished": 3, 
        "receivable": 2, 
        "other": 3, 
    } 
    score += liquidity_by_category.get(category, 4) 

    # Штраф за низкую уверенность оценки 
    if confidence == "low": 
        score -= 10 
    elif confidence == "medium": 
        score -= 4 

    text_legal = (legal_status or "").lower() 
    text_addr = (address or "").lower() 

    # ОКН / наследие 
    if "культурн" in text_legal or "наслед" in text_legal: 
        score -= 20 

    # Плохой адрес 
    if not address or len(address) < 15: 
        score -= 8 

    # Нет площади 
    if not area: 
        score -= 8 

    # Сельская коммерция 
    if category in {"commercial_building", "commercial_building_with_land", "commercial_room"}: 
        if any(x in text_addr for x in [" д ", " дерев", " с ", " село", "посел", "р-н", "район"]): 
            score -= 8 

    return round(max(0, min(score, 100)), 2) 

def needs_human_review(confidence: str) -> bool:
    return confidence.lower() in ("низкая", "low")

# --- Core Logic ---

def delete_lot(session: Session, lot_id: int) -> bool:
    """Archive a user-selected lot without destroying related evidence."""
    processed = session.get(ProcessedLot, lot_id)
    if not processed or processed.is_archived:
        return False
    processed.is_archived = True
    processed.archived_at = processed.archived_at or utc_now()
    session.add(LotStatusHistory(
        lot_id=processed.id,
        old_status=processed.auction_status,
        new_status=processed.auction_status,
        source="manual_archive",
    ))
    session.flush()
    logger.info("Manually archived lot %s without deleting related evidence", lot_id)
    return True

def delete_lots_batch(session: Session, lot_ids: list[int]) -> int:
    count = 0
    for lid in lot_ids:
        if delete_lot(session, lid): count += 1
    return count

def cleanup_closed_lots(session: Session) -> int:
    """Archive closed lots without deleting their analytical or workflow history."""
    closed_lots = session.scalars(
        select(ProcessedLot).where(
            ProcessedLot.auction_status == "closed",
            ProcessedLot.is_archived.is_(False),
        )
    ).all()
    now = utc_now()
    for lot in closed_lots:
        lot.is_archived = True
        lot.archived_at = lot.archived_at or now
        lot.closed_at = lot.closed_at or now
    session.flush()
    if closed_lots:
        logger.info("Archived %s closed lots without deleting related data", len(closed_lots))
    return len(closed_lots)


def apply_lot_status(session: Session, lot: ProcessedLot, new_status: str, source: str) -> bool:
    normalized = normalize_status(new_status)
    old_status = lot.auction_status
    if not normalized:
        return False
    if normalized == "closed":
        lot.closed_at = lot.closed_at or utc_now()
        lot.is_archived = True
        lot.archived_at = lot.archived_at or utc_now()
    elif normalized in {"active", "scheduled"}:
        # A fresh publisher observation can revive an archived projection even
        # when its old textual status was already active (missing-run archive).
        lot.is_archived = False
        lot.archived_at = None
        if lot.current_geo_lat is None or lot.current_geo_lon is None:
            lot.needs_geo_check = True
    if normalized == old_status:
        return False
    lot.auction_status = normalized
    session.add(LotStatusHistory(
        lot_id=lot.id,
        old_status=old_status,
        new_status=normalized,
        source=source or "sync",
    ))
    return True

def _retain_geo_after_source_refresh(session, processed, previous_spatial_identity):
    from bankrotai.services.geo_cadastral_retention import retain_verified_cadastral_point

    return (
        previous_spatial_identity == (
            processed.cadastral_number,
            frozenset(_processed_lot_cadastral_numbers(processed)),
            processed.region_code,
            processed.region_name,
        )
        and retain_verified_cadastral_point(
            session, processed, previous_cadastral_number=previous_spatial_identity[0],
        )
    )


def persist_lot(session: Session, normalized: NormalizedLot, *, isolate_source: bool = False) -> ProcessedLot:
    from bankrotai.services.source_lot_exclusions import assert_not_excluded

    assert_not_excluded(session, [normalized])
    from bankrotai.services.mets_identity_aliases import resolve_mets_alias_lots
    normalized = resolve_mets_alias_lots(session, [normalized])[0]
    source_link = session.scalar(select(SourceLot).where(
        SourceLot.source_system == normalized.source_system,
        SourceLot.external_id == normalized.external_id,
    ))
    processed = session.get(ProcessedLot, source_link.processed_lot_id) if source_link else None
    old_current_price = processed.current_price if processed is not None else None
    if processed is None:
        processed = session.scalar(
            select(ProcessedLot).where(
                ProcessedLot.source_system == normalized.source_system,
                ProcessedLot.external_id == normalized.external_id,
            )
        )
    duplicate_primary = _find_cross_source_processed_lot(session, normalized) if processed is None and not isolate_source else None
    if processed is None:
        processed = ProcessedLot(
            external_id=normalized.external_id,
            source=normalized.source,
            source_system=normalized.source_system,
            title=normalized.title,
            description=normalized.description,
            category=normalized.category,
            region_slug=normalized.region_slug,
            region_name=normalized.region_name,
            address=normalized.address,
            cadastral_number=normalized.cadastral_number,
            cadastral_numbers=normalized.raw_data.get("cadastral_numbers"),
            vin=normalized.vin,
            start_price=_to_decimal(normalized.start_price),
            current_price=_to_decimal(normalized.current_price),
            auction_status=normalized.auction_status,
            lot_url=normalized.lot_url,
            source_url=normalized.source_url,
            area=normalized.area,
            published_at=to_moscow_datetime(normalized.published_at),
            # Новые инвестиционные поля
            object_name=normalized.object_name,
            property_type=normalized.property_type,
            total_area_gba=normalized.total_area_gba,
            gla=normalized.gla,
            land_area=normalized.land_area,
            floors=normalized.floors,
            year_built=normalized.year_built,
            occupancy_rate=normalized.occupancy_rate,
            anchor_tenants=normalized.anchor_tenants,
            monthly_fixed_rent=normalized.monthly_fixed_rent,
            monthly_variable_rent=normalized.monthly_variable_rent,
            monthly_other_income=normalized.monthly_other_income,
            monthly_opex=normalized.monthly_opex,
            noi_annual=normalized.noi_annual,
            legal_status=normalized.legal_status,
            encumbrances=normalized.encumbrances,
            land_risk_flag=normalized.land_risk_flag,
            technical_condition=normalized.technical_condition,
            power_kw=normalized.power_kw,
            parking_spaces=normalized.parking_spaces,
            duplicate_of_id=duplicate_primary.id if duplicate_primary is not None else None,
        )
        session.add(processed)
        session.flush()
        apply_lot_status(session, processed, normalized.auction_status, normalized.source or "import")
        if processed.auction_status:
            session.add(LotStatusHistory(
                lot_id=processed.id,
                old_status=None,
                new_status=processed.auction_status,
                source=normalized.source or "import",
            ))
    else:
        previous_spatial_identity = (
            processed.cadastral_number,
            frozenset(_processed_lot_cadastral_numbers(processed)),
            processed.region_code,
            processed.region_name,
        )
        # A review records a user's decision, not a freeze of primary facts.
        if (processed.review_status is not None
                and processed.source_system == normalized.source_system
                and processed.external_id == normalized.external_id):
            from bankrotai.services.source_fact_refresh import GEO_INPUT_FIELDS, SOURCE_FACT_FIELDS
            previous_inputs = tuple(getattr(processed, name) for name in GEO_INPUT_FIELDS)
            for name in SOURCE_FACT_FIELDS - {"region_code", "cadastral_numbers"}:
                value = getattr(normalized, name)
                if value not in (None, "", []):
                    setattr(processed, name, value)
            if normalized.raw_data.get("cadastral_numbers"):
                processed.cadastral_numbers = normalized.raw_data["cadastral_numbers"]
            region_code = normalize_region_code(str(normalized.raw_data.get("region_code") or ""))
            if region_code:
                processed.region_code = region_code
            if tuple(getattr(processed, name) for name in GEO_INPUT_FIELDS) != previous_inputs:
                processed.needs_geo_check = True
                processed.geo_input_hash = None
                if not _retain_geo_after_source_refresh(session, processed, previous_spatial_identity):
                    processed.current_geo_lat = processed.current_geo_lon = None
                    processed.current_geo_source = processed.current_geo_confidence = None
                    processed.current_geo_observed_at = None

        # Обновляем существующий лот, если он еще не прошел ручную проверку
        if processed.review_status is None:
            previous_geo_input = (
                processed.address,
                processed.cadastral_number,
                frozenset(_processed_lot_cadastral_numbers(processed)),
                processed.title,
                processed.description,
                processed.region_name,
            )
            processed.title = normalized.title
            processed.description = normalized.description
            processed.category = normalized.category
            processed.address = normalized.address or processed.address
            processed.cadastral_number = normalized.cadastral_number or processed.cadastral_number
            if normalized.raw_data.get("cadastral_numbers"):
                processed.cadastral_numbers = normalized.raw_data["cadastral_numbers"]
            processed.area = normalized.area if normalized.area is not None else processed.area
            processed.total_area_gba = normalized.total_area_gba if normalized.total_area_gba is not None else processed.total_area_gba
            processed.gla = normalized.gla if normalized.gla is not None else processed.gla
            processed.land_area = normalized.land_area if normalized.land_area is not None else processed.land_area
            processed.floors = normalized.floors if normalized.floors is not None else processed.floors
            processed.year_built = normalized.year_built or processed.year_built
            processed.occupancy_rate = normalized.occupancy_rate if normalized.occupancy_rate is not None else processed.occupancy_rate
            processed.anchor_tenants = normalized.anchor_tenants or processed.anchor_tenants
            processed.monthly_fixed_rent = normalized.monthly_fixed_rent if normalized.monthly_fixed_rent is not None else processed.monthly_fixed_rent
            processed.monthly_variable_rent = normalized.monthly_variable_rent if normalized.monthly_variable_rent is not None else processed.monthly_variable_rent
            processed.monthly_other_income = normalized.monthly_other_income if normalized.monthly_other_income is not None else processed.monthly_other_income
            processed.monthly_opex = normalized.monthly_opex if normalized.monthly_opex is not None else processed.monthly_opex
            processed.noi_annual = normalized.noi_annual if normalized.noi_annual is not None else processed.noi_annual
            processed.legal_status = normalized.legal_status or processed.legal_status
            processed.encumbrances = normalized.encumbrances or processed.encumbrances
            processed.land_risk_flag = normalized.land_risk_flag if normalized.land_risk_flag is not None else processed.land_risk_flag
            processed.technical_condition = normalized.technical_condition or processed.technical_condition
            processed.power_kw = normalized.power_kw if normalized.power_kw is not None else processed.power_kw
            processed.parking_spaces = normalized.parking_spaces if normalized.parking_spaces is not None else processed.parking_spaces
            processed.object_name = normalized.object_name or processed.object_name
            processed.property_type = normalized.property_type or processed.property_type
            processed.vin = normalized.vin or processed.vin
            current_geo_input = (
                processed.address,
                processed.cadastral_number,
                frozenset(_processed_lot_cadastral_numbers(processed)),
                processed.title,
                processed.description,
                processed.region_name,
            )
            if current_geo_input != previous_geo_input:
                retain_point = _retain_geo_after_source_refresh(
                    session, processed, previous_spatial_identity,
                )
                processed.needs_geo_check = True
                processed.geo_input_hash = None
                if not retain_point:
                    processed.current_geo_lat = None
                    processed.current_geo_lon = None
                    processed.current_geo_source = None
                    processed.current_geo_confidence = None
                    processed.current_geo_observed_at = None

        if normalized.start_price is not None:
            processed.start_price = _to_decimal(normalized.start_price)
        if normalized.current_price is not None:
            processed.current_price = _to_decimal(normalized.current_price)
        new_status = (normalized.auction_status or "").strip()
        if new_status:
            apply_lot_status(session, processed, new_status, normalized.source or "sync")
        processed.last_update = utc_now()

        logger.info(f"Updated lot {normalized.external_id}")
    if processed.current_price is not None and processed.current_price != old_current_price:
        session.add(LotPriceEvent(
            lot_id=processed.id,
            source=normalized.source or "sync",
            price_kind="current",
            amount=processed.current_price,
            metadata_json={"external_id": normalized.external_id},
        ))
    session.flush()
    canonical_hint = None
    if duplicate_primary is not None:
        primary_link = _ensure_processed_source_lot(session, duplicate_primary)
        canonical_hint = session.get(CanonicalLot, primary_link.canonical_lot_id)
    previous_region = processed.region_code
    _sync_source_lot(session, processed, normalized, canonical_hint=canonical_hint, isolate_source=isolate_source)
    # Primary source linking can update the region even when no textual GEO input
    # changed earlier. Keep the same fail-closed rule as batch persistence.
    if processed.region_code != previous_region:
        processed.needs_geo_check = True
        processed.geo_input_hash = None
        processed.current_geo_lat = processed.current_geo_lon = None
        processed.current_geo_source = processed.current_geo_confidence = None
        processed.current_geo_observed_at = None
    if (
        duplicate_primary is not None
        and duplicate_primary.is_archived
        and normalize_status(normalized.auction_status) in {"active", "scheduled"}
    ):
        return _promote_active_projection(
            session,
            archived_primary=duplicate_primary,
            active_projection=processed,
        )
    return duplicate_primary or processed


def _same_processed_cross_source_lot(left: ProcessedLot, right: ProcessedLot) -> bool:
    if (left.source_system or "").casefold() == (right.source_system or "").casefold():
        return False
    left_assets = _processed_lot_cadastral_numbers(left)
    right_assets = _processed_lot_cadastral_numbers(right)
    return bool(left_assets and left_assets == right_assets and _same_published_sale_url(left, right))


def reconcile_cross_source_duplicates(session: Session) -> int:
    """Revalidate legacy suppression links before reconciling proven copies."""
    from bankrotai.services.legacy_duplicate_repair import reconcile_source_copies
    return reconcile_source_copies(session)


def upsert_lot_events_from_raw(session: Session, processed: ProcessedLot, raw_payload: dict) -> None:
    if not session.query(LotGeoSnapshot).filter_by(lot_id=processed.id).first():
        enrich_lot_geo(session, processed)
    status = build_status_decision(raw_payload)
    final_status = status["final_status"]
    if final_status == "unknown" and processed.auction_status not in {None, "", "unknown"}:
        final_status = processed.auction_status
        status["trace_reason"] = f"{status['trace_reason']} | Existing normalized status was preserved."
    else:
        apply_lot_status(session, processed, final_status, processed.source or "sync")
    session.add(LotStatusEvent(
        lot_id=processed.id,
        source=processed.source,
        source_status=str(raw_payload.get("status", "unknown")),
        normalized_status=final_status,
        status_confidence=status["confidence"],
        trace_reason=status["trace_reason"]
    ))

# --- Response Builders ---

def build_lots_response(
    session: Session,
    city_slug: str,
    page: int = 1,
    per_page: int = 12,
    search: str = "",
    categories: list[str] | None = None,
    statuses: list[str] | None = None,
    min_price: float = 0,
    max_price: float = 1e10,
    min_discount: float = 0,
    max_discount: float = 100,
    min_risk: int | None = None,
    max_risk: int | None = None,
    sort_mode: str = "recommended"
) -> dict:
    """Формирует структурированный ответ со списком лотов для API."""
    # Базовый запрос с фильтрацией по региону 
    region_values = get_region_query_values(city_slug)
    query = select(ProcessedLot).where(
        ProcessedLot.region_slug.in_(region_values),
        ProcessedLot.is_archived.is_(False),
        or_(
            ProcessedLot.auction_status.is_(None),
            func.lower(ProcessedLot.auction_status).notin_(ENDED_STATUSES),
        ),
    )

    # Поиск по названию 
    search_term = search.strip()
    if search_term:
        columns = (
            ProcessedLot.title,
            ProcessedLot.description,
            ProcessedLot.address,
            ProcessedLot.cadastral_number,
            cast(ProcessedLot.cadastral_numbers, String),
            ProcessedLot.external_id,
            ProcessedLot.object_name,
        )
        if session.get_bind().dialect.name == "sqlite":
            pattern = f"%{search_term.casefold()}%"
            query = query.where(or_(*(func.unicode_casefold(column).like(pattern) for column in columns)))
        else:
            pattern = f"%{search_term}%"
            query = query.where(or_(*(column.ilike(pattern) for column in columns)))

    # Фильтр по категориям 
    if categories: 
        query = query.where(ProcessedLot.category.in_(categories)) 

    # Фильтр по статусам 
    if statuses: 
        query = query.where(ProcessedLot.auction_status.in_(statuses)) 

    # Ценовой диапазон 
    query = query.where(ProcessedLot.current_price.between(min_price, max_price)) 

    # Дисконт (может быть None) 
    if min_discount > 0: 
        query = query.where(ProcessedLot.discount_percent >= min_discount) 
    if max_discount < 100: 
        query = query.where(ProcessedLot.discount_percent <= max_discount) 

    # Риск 
    if min_risk is not None or max_risk is not None:
        lower = 0 if min_risk is None else min_risk
        upper = 10 if max_risk is None else max_risk
        query = query.where(ProcessedLot.risk_score.between(lower, upper))

    # Сортировка 
    sort_mapping = { 
        "recommended": desc(ProcessedLot.rating), 
        "price_asc": asc(ProcessedLot.current_price), 
        "price_desc": desc(ProcessedLot.current_price), 
        "discount": desc(ProcessedLot.discount_percent), 
        "newest": desc(ProcessedLot.last_update) 
    } 
    order = sort_mapping.get(sort_mode, desc(ProcessedLot.rating)) 
    query = query.order_by(order) 

    # Подсчёт общего количества 
    total_query = select(func.count()).select_from(query.subquery()) 
    total = session.scalar(total_query) 

    # Пагинация 
    offset = (page - 1) * per_page 
    query = query.offset(offset).limit(per_page) 
    lots = session.scalars(query).all() 

    # Формирование ответа 
    items = [] 
    for lot in lots: 
        items.append({ 
            "id": lot.id, 
            "external_id": lot.external_id, 
            "title": lot.title, 
            "description": (lot.description[:200] + "...") if lot.description and len(lot.description) > 200 else lot.description, 
            "category": lot.category, 
            "region_slug": lot.region_slug, 
            "address": lot.address, 
            "current_price": float(lot.current_price) if lot.current_price else None, 
            "market_price": float(lot.market_price) if lot.market_price else None, 
            "discount_percent": lot.discount_percent, 
            "risk_score": lot.risk_score, 
            "rating": lot.rating, 
            "auction_status": lot.auction_status, 
            "lot_url": lot.lot_url, 
            "building_area": lot.total_area_gba, 
            "land_area": lot.land_area, 
            "land_area_sotki": round(lot.land_area / 100, 2) if lot.land_area else None, 
            "area": lot.area, 
            "last_update": lot.last_update.isoformat() if lot.last_update else None, 
            "needs_human_review": lot.needs_human_review, 
        }) 
    return {"items": items, "total": total}

def get_lot_response(session: Session, city_slug: str, lot_id: int) -> dict | None:
    region_values = get_region_query_values(city_slug)
    lot = session.scalar(
        select(ProcessedLot)
        .where(ProcessedLot.id == lot_id)
        .where(ProcessedLot.region_slug.in_(region_values))
    )
    if not lot:
        return None

    geo = session.scalar(
        select(LotGeoSnapshot)
        .where(LotGeoSnapshot.lot_id == lot.id)
        .order_by(desc(LotGeoSnapshot.observed_at), desc(LotGeoSnapshot.id))
    )
    return {
        "id": lot.id,
        "external_id": lot.external_id,
        "source": lot.source,
        "source_system": lot.source_system,
        "title": lot.title,
        "description": lot.description,
        "category": lot.category,
        "region_slug": lot.region_slug,
        "region_name": lot.region_name,
        "address": lot.address,
        "cadastral_number": lot.cadastral_number,
        "cadastral_numbers": lot.cadastral_numbers,
        "vin": lot.vin,
        "current_price": float(lot.current_price) if lot.current_price else None,
        "start_price": float(lot.start_price) if lot.start_price else None,
        "market_price": float(lot.market_price) if lot.market_price else None,
        "market_price_min": float(lot.market_price_min) if lot.market_price_min else None,
        "market_price_max": float(lot.market_price_max) if lot.market_price_max else None,
        "discount_percent": lot.discount_percent,
        "risk_score": lot.risk_score,
        "rating": lot.rating,
        "auction_status": lot.auction_status,
        "ai_recommendation": lot.ai_recommendation,
        "links_to_analogs": lot.links_to_analogs or [],
        "lot_url": lot.lot_url,
        "source_url": lot.source_url,
        "area": lot.area,
        "building_area": lot.total_area_gba,
        "land_area": lot.land_area,
        "floors": lot.floors,
        "year_built": lot.year_built,
        "legal_status": lot.legal_status,
        "encumbrances": lot.encumbrances,
        "technical_condition": lot.technical_condition,
        "needs_human_review": lot.needs_human_review,
        "review_status": lot.review_status,
        "last_update": lot.last_update.isoformat() if lot.last_update else None,
        "published_at": lot.published_at.isoformat() if lot.published_at else None,
        "geo": None if not geo else {
            "source": geo.geo_source,
            "method": geo.geo_method,
            "confidence": geo.geo_confidence,
            "centroid_lat": geo.centroid_lat,
            "centroid_lon": geo.centroid_lon,
            "geometry_json": geo.geometry_json,
            "trace_reason": geo.trace_reason,
            "metadata_json": geo.metadata_json,
            "observed_at": geo.observed_at.isoformat() if geo.observed_at else None,
        },
    }

def build_stats_response(session: Session, city_slug: str) -> dict:
    """Формирует статистику по региону для API."""
    region_values = get_region_query_values(city_slug)
    base = select(ProcessedLot).where(
        ProcessedLot.region_slug.in_(region_values),
        ProcessedLot.is_archived.is_(False),
    )
    total = session.scalar(select(func.count()).select_from(base.subquery())) 
    active = session.scalar(select(func.count()).select_from(base.where(ProcessedLot.auction_status == "active").subquery())) 
    with_rating = session.scalar(select(func.count()).select_from(base.where(ProcessedLot.rating.isnot(None)).subquery())) 

    avg_discount = session.scalar(select(func.avg(ProcessedLot.discount_percent)) 
                                  .where(ProcessedLot.region_slug.in_(region_values)) 
                                  .where(ProcessedLot.is_archived.is_(False))
                                  .where(ProcessedLot.discount_percent.isnot(None))) 

    return { 
        "total_lots": total, 
        "active_lots": active, 
        "appraised_lots": with_rating, 
        "average_discount": round(float(avg_discount), 2) if avg_discount else None, 
        "region": city_slug 
    }

def get_sync_metrics(session: Session) -> dict:
    from bankrotai.db import RegionSyncState
    return {
        "status": "ok",
        "regions": session.scalar(select(func.count()).select_from(RegionSyncState)) or 0,
    }

def db_get_saved_searches(session: Session, user_id: str) -> list:
    from bankrotai.db import SavedSearch
    rows = session.scalars(
        select(SavedSearch)
        .where(SavedSearch.user_id == user_id)
        .order_by(desc(SavedSearch.created_at))
    ).all()
    return [
        {
            "id": row.id,
            "user_id": row.user_id,
            "name": row.name,
            "query_params": row.query_params,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]

def get_watchlist_lots(session: Session, watchlist_id: int) -> list:
    from bankrotai.db import WatchlistLot
    rows = session.scalars(
        select(ProcessedLot)
        .join(WatchlistLot, WatchlistLot.lot_id == ProcessedLot.id)
        .where(WatchlistLot.watchlist_id == watchlist_id)
        .order_by(desc(WatchlistLot.added_at))
    ).all()
    return [
        {
            "id": lot.id,
            "title": lot.title,
            "current_price": float(lot.current_price) if lot.current_price else None,
            "rating": lot.rating,
            "auction_status": lot.auction_status,
            "lot_url": lot.lot_url,
        }
        for lot in rows
    ]

def get_or_create_workflow_state(session: Session, lot_id: int, user_id: str) -> Any:
    from bankrotai.db import LotWorkflowState
    state = session.scalar(select(LotWorkflowState).where(LotWorkflowState.lot_id == lot_id, LotWorkflowState.user_id == user_id))
    if not state:
        state = LotWorkflowState(lot_id=lot_id, user_id=user_id)
        session.add(state)
    return state

def get_lot_event_subscriptions(session: Session, lot_id: int, user_id: str) -> list:
    from bankrotai.db import LotEventSubscription
    rows = session.scalars(
        select(LotEventSubscription)
        .where(LotEventSubscription.lot_id == lot_id, LotEventSubscription.user_id == user_id)
        .order_by(desc(LotEventSubscription.created_at))
    ).all()
    return [
        {
            "id": row.id,
            "lot_id": row.lot_id,
            "channel": row.channel,
            "target_id": row.target_id,
            "event_types": row.event_types,
            "is_active": row.is_active,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]

def get_admin_dashboard_metrics(session: Session) -> dict:
    from bankrotai.db import AuditLog, SavedSearch, Subscription, WatchlistLot, WorkflowTask
    return {
        "lots": session.scalar(select(func.count()).select_from(ProcessedLot)) or 0,
        "active_lots": session.scalar(select(func.count()).where(ProcessedLot.auction_status == "active")) or 0,
        "saved_searches": session.scalar(select(func.count()).select_from(SavedSearch)) or 0,
        "subscriptions": session.scalar(select(func.count()).select_from(Subscription)) or 0,
        "watchlist_lots": session.scalar(select(func.count()).select_from(WatchlistLot)) or 0,
        "open_tasks": session.scalar(select(func.count()).where(WorkflowTask.task_status == "open")) or 0,
        "audit_events": session.scalar(select(func.count()).select_from(AuditLog)) or 0,
    }

def log_action(session: Session, user_id: str, action: str, entity_type: str, entity_id: str | None, metadata: dict | None):
    from bankrotai.db import AuditLog
    log = AuditLog(user_id=user_id, action=action, entity_type=entity_type, entity_id=entity_id, metadata_json=metadata)
    session.add(log)
