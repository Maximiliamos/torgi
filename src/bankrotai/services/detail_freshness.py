"""Conservative reusable semantic comparison and detail freshness decisions.

The input to compare_source_values is the *persisted projection* created by
batch_persistence._source_values(), not an unnormalized catalogue row.
This module has no network or database side effects.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping


def cached_detail_expired(raw: Mapping[str, Any], max_age_hours: int) -> bool:
    """Last-seen time cannot substitute for an independent detail observation."""
    try:
        fetched = datetime.fromisoformat(str(raw["detail_fetched_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError):
        return True
    fetched = fetched.replace(tzinfo=timezone.utc) if fetched.tzinfo is None else fetched.astimezone(timezone.utc)
    age = datetime.now(timezone.utc) - fetched
    return not timedelta(0) <= age <= timedelta(hours=max_age_hours)


def without_failed_etp_details(lots: list[Any], source_system: str) -> list[Any]:
    """A failed mandatory ETP card cannot refresh facts from its unproven listing."""
    from bankrotai.services.etp_incremental_specs import ADDITIONAL_ETP_SOURCE_IDS
    # NISTP already has an independent rejection stage with its own counters.
    if source_system == "torgi-russia.ru":
        # A real location contradiction is not the same as a temporary
        # network failure, which may safely reuse prior exact detail fields.
        return [lot for lot in lots if not (lot.raw_data or {}).get("detail_enrichment_quarantined")]
    if (source_system not in ADDITIONAL_ETP_SOURCE_IDS and source_system != "utender.ru") or source_system == "nistp.ru":
        return lots
    return [lot for lot in lots if (lot.raw_data or {}).get("detail_enrichment_status") != "failed"]


def needs_status_detail(lot, existing, raw):
    if lot.source_system == "zakazrf.ru" and lot.auction_status == "unknown":
        return not (existing and existing.source_status in {"active", "scheduled", "closed"}
                    and existing.source_url == lot.source_url and existing.external_id == lot.external_id
                    and existing.source_system == lot.source_system and raw.get("detail_status_verified") is True
                    and raw.get("detail_identity_verified") is True
                    and (existing.source_status == "closed" or (existing.is_active and not existing.is_archived)))
    if lot.source_system != "sistematorg.com" or lot.auction_status != "unknown":
        return False
    return not (
        existing and existing.is_active and not existing.is_archived
        and existing.source_status in {"active", "scheduled"}
        and existing.source_system == lot.source_system and existing.external_id == lot.external_id
        and existing.source_url == lot.source_url
        and all(raw.get(key) is True for key in (
            "individual_lot_identity_verified", "detail_status_verified", "per_lot_detail_verified"
        ))
    )


def reuse_detail_evidence(lot: Any, existing: Any, previous_raw: dict, current_raw: dict) -> None:
    """Merge a shallow refresh without erasing independently observed detail facts."""
    for field in ("address", "cadastral_number", "description", "procedure_number"):
        setattr(lot, field, getattr(existing, field) or getattr(lot, field))
    # Current catalogue dates can be more recent than a cached detail page.
    # Keep a nonempty incoming date; use history only for an omitted field.
    for field in ("application_start_at", "application_deadline", "auction_at"):
        setattr(lot, field, getattr(lot, field, None) or getattr(existing, field, None))
    for field in ("start_price", "current_price"):
        if getattr(lot, field) is not None:
            continue
        if (getattr(lot, "source_system", None) == "lot-online.ru" and field not in (
            previous_raw.get("detail_observed_fields") or ()
        )):
            continue  # Legacy RAD copied the same unlabelled display amount into both fields.
        setattr(lot, field, getattr(existing, field))
    if not getattr(lot, "public_offer_schedule", None) and getattr(existing, "public_offer_schedule", None):
        lot.public_offer_schedule = deepcopy(existing.public_offer_schedule)
    lot.detail_level = "detail"
    lot.raw_data = {**previous_raw, **current_raw}
    if (getattr(lot, "source_system", None) == "zakazrf.ru" and lot.auction_status == "unknown"
            and current_raw.get("detail_enrichment_status") != "failed"
            and not needs_status_detail(lot, existing, previous_raw)):
        lot.auction_status = existing.source_status
        lot.category = existing.category
    if (getattr(lot, "source_system", None) == "sistematorg.com" and lot.auction_status == "unknown"
            and current_raw.get("detail_enrichment_status") != "failed"
            and not needs_status_detail(lot, existing, previous_raw)):
        lot.auction_status = existing.source_status
        lot.raw_data["per_lot_detail_verified"] = True
        lot.region_name = lot.region_name or existing.region_name
    if not current_raw.get("cadastral_numbers") and previous_raw.get("cadastral_numbers"):
        lot.raw_data["cadastral_numbers"] = previous_raw["cadastral_numbers"]
    if len(set(lot.raw_data.get("cadastral_numbers") or [])) > 1:
        lot.cadastral_number = None


async def refresh_detail_evidence(lot: Any, connector: Any, semaphore: Any, refused: Any = None) -> None:
    """Do not expose partially mutated source facts when a detail request fails."""
    candidate = replace(lot, raw_data=deepcopy(lot.raw_data or {}))
    async with semaphore:
        if refused is not None and refused.is_set():
            raise RuntimeError("Detail source access was refused earlier in this page")
        try:
            returned = await connector.enrich_lot(candidate)
        except Exception as exc:
            # Some adapters convert the HTTP response into a typed access
            # error. Stop waiting workers before releasing this slot.
            if refused is not None and (
                getattr(getattr(exc, "response", None), "status_code", None) in {401, 403, 429}
                or any(f"provider returned HTTP {code}" in str(exc) for code in (401, 403, 429))
            ):
                refused.set()
            raise
        if returned is not None:
            candidate = returned
    if (candidate.external_id, candidate.source_system) != (lot.external_id, lot.source_system):
        raise ValueError("Detail enrichment changed the exact source identity")
    raw = dict(candidate.raw_data or {})
    raw["detail_enrichment_version"] = connector.detail_enrichment_version
    raw["detail_fetched_at"] = datetime.now(timezone.utc).isoformat()
    candidate.raw_data = raw
    for field in fields(candidate):
        setattr(lot, field.name, getattr(candidate, field.name))

# Changes to a trusted source revision affect freshness, not necessarily the
# actual business content. These raw fields are deliberately not used as the
# business fingerprint; their parsed projections ARE compared below.
VOLATILE_RAW_FIELDS = frozenset({
    "listing_fingerprint", "detail_fetched_at", "fetch_timestamp",
    "request_id", "response_time_ms", "catalogue_page",
    "detail_enrichment_status", "detail_enrichment_version",
    "source_scope", "complete_source_inventory",
    "ingestion_observed_at", "ingestion_run_id",
    # These raw aliases are already normalized into SourceLot.source_updated_at.
    # Treating them as an independent business field would defeat semantic skip.
    "updated_at", "source_updated_at", "last_update",
})
# All SourceLot business fields, including procedure deadlines, status, prices,
# and legal/operational attributes, are compared via their persisted columns.
SOURCE_BUSINESS_FIELDS = (
    "canonical_lot_id", "processed_lot_id", "source_system", "external_id",
    "source_url", "lot_url", "etp_url", "title", "description", "category",
    "region_code", "region_name", "address", "cadastral_number",
    "start_price", "current_price", "source_status", "platform_name",
    "platform_code", "procedure_number", "notice_number",
    "efresb_message_number", "debtor_name", "organizer_name",
    "auction_manager_name", "bankruptcy_case_number", "deposit_amount",
    "deposit_percent", "deposit_payment_details", "deposit_deadline",
    "application_start_at", "application_deadline", "auction_at",
    "auction_timezone", "published_at", "auction_step_amount",
    "auction_step_percent", "auction_type", "public_offer_schedule",
    "next_interval_price", "next_price_reduction_at",
    "document_completeness", "inspection_procedure", "organizer_contact",
    "is_active", "is_archived", "archive_reason",
)
MONEY_FIELDS = frozenset({
    "start_price", "current_price", "deposit_amount",
    "auction_step_amount", "next_interval_price",
})


def _stable(value: Any) -> Any:
    if isinstance(value, dict):
        return tuple((k, _stable(v)) for k, v in sorted(value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_stable(v) for v in value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    return value


def _value(record: Any, key: str) -> Any:
    if isinstance(record, Mapping):
        return record[key]
    return getattr(record, key)


@dataclass(frozen=True)
class ChangeDecision:
    changed: bool
    changed_fields: tuple[str, ...]
    def __bool__(self) -> bool:
        return self.changed


def compare_source_values(existing: Any, projected: Mapping[str, Any]) -> ChangeDecision:
    """Fail closed on missing projected fields; never suppress business changes.

    This compares only SourceLot's business projection. Callers must additionally
    compare ProcessedLot-only attributes before skipping processed upserts.
    """
    differences: list[str] = []
    for field in SOURCE_BUSINESS_FIELDS:
        if field not in projected:
            differences.append(field + ":missing_projection")
            continue
        before, after = _value(existing, field), projected[field]
        if field in MONEY_FIELDS:
            before = Decimal(str(before)) if before is not None else None
            after = Decimal(str(after)) if after is not None else None
        if _stable(before) != _stable(after):
            differences.append(field)
    old_raw = _value(existing, "raw_data") or {}
    new_raw = projected.get("raw_data")
    if not isinstance(old_raw, dict) or not isinstance(new_raw, dict):
        differences.append("raw_data:unverified")
    else:
        # Unknown fields fail closed: they may carry business evidence not yet
        # projected into SourceLot. Only explicitly classified transport fields
        # may vary without creating a business update.
        for key in sorted((set(old_raw) | set(new_raw)) - VOLATILE_RAW_FIELDS):
            if _stable(old_raw.get(key)) != _stable(new_raw.get(key)):
                differences.append("raw_data." + key)
    return ChangeDecision(bool(differences), tuple(differences))


def detail_is_fresh(
    *,
    fetched_at: datetime | None,
    now: datetime,
    max_age: timedelta,
    detail_version: str | int | None,
    accepted_versions: frozenset[str | int],
    previous_listing_fingerprint: str | None = None,
    listing_fingerprint: str | None = None,
    source_updated_at: datetime | None = None,
) -> bool:
    """Fresh detail requires known age and compatible evidence.

    Incompatible/unknown versions, missing fetch timestamps, and a changed
    listing always fail closed. A trusted source update newer than the fetch
    also forces a refresh. Callers still independently compare live catalogue
    price/status/deadlines, even if detail may be reused.
    """
    if max_age <= timedelta(0) or not fetched_at or not accepted_versions:
        return False
    if detail_version not in accepted_versions:
        return False
    if not previous_listing_fingerprint or not listing_fingerprint:
        return False
    if previous_listing_fingerprint != listing_fingerprint:
        return False
    def aware(dt: datetime) -> datetime:
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    fetched, observed = aware(fetched_at), aware(now)
    if fetched > observed or observed - fetched > max_age:
        return False
    if source_updated_at and aware(source_updated_at) > fetched:
        return False
    return True


def mutable_raw_evidence(raw: dict[str, Any]) -> tuple[Any, ...]:
    """Stable evidence for mutable fields that live in heterogeneous source payloads."""
    keys = (
        "image_url",
        "photo_url",
        "thumbnail_url",
        "main_image",
        "image",
        "photo",
        "thumbnail",
        "image_urls",
        "photo_urls",
        "images",
        "photos",
        "gallery",
        "listing_fingerprint",
        "public_offer_schedule",
        "next_interval_price",
        "next_price_reduction_at",
        "minimal_blocks",
        "catalogue_date_evidence",
        "dates",
    )
    return tuple((key, raw.get(key)) for key in keys if key in raw)

