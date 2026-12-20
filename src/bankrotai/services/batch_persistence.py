from __future__ import annotations
from bankrotai.services.source_enum import source_enum_text
from bankrotai.services.source_fact_refresh import SOURCE_FACT_FIELDS, MANUAL_FINANCIAL_FIELDS

from dataclasses import dataclass
from typing import Any

from sqlalchemy import String, and_, bindparam, case, cast, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from bankrotai.db import CanonicalLot, LotPriceEvent, LotStatusHistory, ProcessedLot, SourceLot, utc_now
from bankrotai.business_time import to_moscow_datetime
from bankrotai.domain import NormalizedLot
from bankrotai.services.detail_freshness import compare_source_values
from bankrotai.services.geo_cadastral_retention import retained_batch_ids
from bankrotai.services.source_verification_metadata import ingestion_metadata
from bankrotai.services.bidexpert_gis_evidence import preserve_bidexpert_notice
from bankrotai.services.bidexpert_exact_card_facts import retained_exact_initial_price
from bankrotai.logic import (
    _canonical_key,
    _raw_value,
    _to_datetime,
    _to_decimal,
    _to_float,
    normalize_region_code,
    normalize_status,
)


@dataclass(frozen=True, slots=True)
class BatchPersistenceStats:
    """Observable batch outcome; callers may use it to correct coarse counters."""

    received: int = 0
    semantic_skipped: int = 0
    persisted: int = 0
    chunks: int = 0


def _processed_values(lot: NormalizedLot, existing: ProcessedLot | None = None, *,
                      source: SourceLot | None = None) -> dict[str, Any]:
    auction_status = lot.auction_status
    normalized_status = normalize_status(auction_status)
    now = utc_now()
    terminal = normalized_status == "closed"
    current = normalized_status in {"active", "scheduled"}
    values = {
        "external_id": lot.external_id,
        "source": lot.source,
        "source_system": lot.source_system,
        "title": lot.title,
        "description": lot.description,
        "category": lot.category,
        "region_slug": lot.region_slug,
        "region_name": lot.region_name,
        # Persist the normalized code in the processed projection too.
        # Missing incoming codes must not erase existing valid region metadata.
        "region_code": (
            normalize_region_code(
                str((lot.raw_data or {}).get("region_code") or lot.region_name or lot.region_slug or "")
            ) or (existing.region_code if existing is not None else None)
        ),
        # A later shallow catalogue hit must not erase an authoritative
        # address already recovered from that same lot's verified detail.
        "address": lot.address or (existing.address if existing is not None else None),
        "cadastral_number": lot.cadastral_number,
        "cadastral_numbers": lot.raw_data.get("cadastral_numbers"),
        "vin": lot.vin,
        "start_price": _to_decimal(lot.start_price),
        "current_price": _to_decimal(lot.current_price),
        "auction_status": auction_status,
        # Keep the public projection consistent with explicit terminal source
        # truth.  Before this, SourceLot was archived while ProcessedLot stayed
        # non-archived indefinitely on the batch persistence path.
        "is_archived": True if terminal else False if current else (existing.is_archived if existing is not None else False),
        "archived_at": (
            (existing.archived_at if existing is not None else None) or now
            if terminal else None if current else (existing.archived_at if existing is not None else None)
        ),
        "closed_at": (
            (existing.closed_at if existing is not None else None) or now
            if terminal else (existing.closed_at if existing is not None else None)
        ),
        "lot_url": lot.lot_url,
        "source_url": lot.source_url,
        "area": lot.area,
        "detail_level": lot.detail_level,
        "published_at": to_moscow_datetime(lot.published_at),
        "object_name": lot.object_name,
        "property_type": lot.property_type,
        "total_area_gba": lot.total_area_gba,
        "gla": lot.gla,
        "land_area": lot.land_area,
        "floors": lot.floors,
        "year_built": lot.year_built,
        "occupancy_rate": lot.occupancy_rate,
        "anchor_tenants": lot.anchor_tenants,
        "monthly_fixed_rent": lot.monthly_fixed_rent,
        "monthly_variable_rent": lot.monthly_variable_rent,
        "monthly_other_income": lot.monthly_other_income,
        "monthly_opex": lot.monthly_opex,
        "noi_annual": lot.noi_annual,
        "legal_status": lot.legal_status,
        "encumbrances": lot.encumbrances,
        "land_risk_flag": lot.land_risk_flag,
        "technical_condition": lot.technical_condition,
        "power_kw": lot.power_kw,
        "parking_spaces": lot.parking_spaces,
        "last_update": utc_now(),
    }

    if existing is not None:
        price = retained_exact_initial_price(source, lot)
        if price is not None and existing.start_price == price:
            values["start_price"] = price
        # Sparse catalogue responses do not establish that an old fact vanished.
        for name in SOURCE_FACT_FIELDS:
            if name in values and values[name] in (None, "", []):
                values[name] = getattr(existing, name)
        if existing.review_status is not None:
            for name in MANUAL_FINANCIAL_FIELDS:
                values[name] = getattr(existing, name)
    return values



def _source_values(
    lot: NormalizedLot,
    *,
    run_id: str,
    canonical_lot_id: int,
    processed_lot_id: int,
    existing: SourceLot | None = None,
) -> dict[str, Any]:
    raw = lot.raw_data or {}
    now = utc_now()
    raw = ingestion_metadata(raw, existing.raw_data if existing else {}, run_id=run_id, observed_at=now)
    status = normalize_status(lot.auction_status)
    is_active = existing.is_active if existing is not None else True
    is_archived = existing.is_archived if existing is not None else False
    archived_at = existing.archived_at if existing is not None else None
    archive_reason = existing.archive_reason if existing is not None else None
    if status in {"active", "scheduled"}:
        is_active, is_archived, archived_at, archive_reason = True, False, None, None
    elif status == "closed":
        is_active, is_archived, archived_at, archive_reason = False, True, now, "source_status"
    elif status == "unknown":
        is_active = False
        if not is_archived:
            archive_reason = "source_status_unverified"
    values = {
        "canonical_lot_id": canonical_lot_id,
        "processed_lot_id": processed_lot_id,
        "source_system": lot.source_system,
        "external_id": lot.external_id,
        "source_url": lot.source_url or lot.lot_url,
        "lot_url": lot.lot_url,
        "etp_url": _raw_value(raw, "etp_url"),
        "title": lot.title,
        "description": lot.description,
        "category": lot.category,
        "region_code": normalize_region_code(str(raw.get("region_code") or lot.region_name or lot.region_slug or "")),
        "region_name": lot.region_name,
        "address": lot.address,
        "cadastral_number": lot.cadastral_number,
        "start_price": _to_decimal(lot.start_price),
        "current_price": _to_decimal(lot.current_price),
        "source_status": lot.auction_status,
        "platform_name": lot.platform_name or _raw_value(raw, "etp", "platform_name", "trade_place"),
        "platform_code": lot.platform_code or _raw_value(raw, "etp_code", "platform_code"),
        "procedure_number": lot.procedure_number or _raw_value(raw, "procedure_number", "trade_number"),
        "notice_number": preserve_bidexpert_notice(
            lot.notice_number or _raw_value(raw, "notice_number", "noticeNumber"),
            raw, lot.source_system, lot.external_id, existing,
        ),
        "efresb_message_number": lot.efresb_message_number
        or _raw_value(raw, "efresb_message_number", "fedresurs_message_number"),
        "debtor_name": lot.debtor_name or _raw_value(raw, "debtor", "debtor_name"),
        "organizer_name": lot.organizer_name or _raw_value(raw, "organizer", "organizer_name"),
        "auction_manager_name": lot.auction_manager_name or _raw_value(raw, "auction_manager", "arbitration_manager"),
        "bankruptcy_case_number": lot.bankruptcy_case_number
        or _raw_value(raw, "bankruptcy_case_number", "case_number"),
        "deposit_amount": _to_decimal(
            lot.deposit_amount
            if lot.deposit_amount is not None
            else _to_float(_raw_value(raw, "deposit", "deposit_amount"))
        ),
        "deposit_percent": lot.deposit_percent or _to_float(_raw_value(raw, "deposit_percent")),
        "deposit_payment_details": lot.deposit_payment_details
        or _raw_value(raw, "deposit_payment_details", "deposit_requisites"),
        "deposit_deadline": to_moscow_datetime(lot.deposit_deadline) or to_moscow_datetime(_raw_value(raw, "deposit_deadline")),
        "application_start_at": to_moscow_datetime(lot.application_start_at)
        or to_moscow_datetime(_raw_value(raw, "bidd_start_time", "application_start_at")),
        "application_deadline": to_moscow_datetime(lot.application_deadline)
        or to_moscow_datetime(_raw_value(raw, "bidd_end_time", "application_deadline")),
        "auction_at": to_moscow_datetime(lot.auction_at)
        or to_moscow_datetime(_raw_value(raw, "auction_start_date", "auction_at")),
        "auction_timezone": "Europe/Moscow",
        "published_at": to_moscow_datetime(lot.published_at),
        "source_updated_at": _to_datetime(_raw_value(raw, "updated_at", "source_updated_at", "last_update")),
        "auction_step_amount": _to_decimal(
            lot.auction_step_amount
            if lot.auction_step_amount is not None
            else _to_float(_raw_value(raw, "auction_step", "auction_step_amount"))
        ),
        "auction_step_percent": lot.auction_step_percent or _to_float(_raw_value(raw, "auction_step_percent")),
        "auction_type": source_enum_text(lot.auction_type) or source_enum_text(_raw_value(raw, "trade_type", "auction_type")),
        "public_offer_schedule": lot.public_offer_schedule or _raw_value(raw, "public_offer_schedule"),
        "next_interval_price": _to_decimal(
            lot.next_interval_price
            if lot.next_interval_price is not None
            else _to_float(_raw_value(raw, "next_interval_price"))
        ),
        "next_price_reduction_at": to_moscow_datetime(lot.next_price_reduction_at)
        or to_moscow_datetime(_raw_value(raw, "next_price_reduction_at")),
        "document_completeness": lot.document_completeness or _raw_value(raw, "document_completeness"),
        "inspection_procedure": lot.inspection_procedure or _raw_value(raw, "inspection_procedure"),
        "organizer_contact": lot.organizer_contact or _raw_value(raw, "organizer_contact"),
        "raw_data": raw,
        # ORM default runs later than this timestamp, causing inverted dates.
        # On conflict first_seen_at remains immutable.
        "first_seen_at": existing.first_seen_at if existing is not None else now,
        "last_seen_at": now,
        "last_sync_run_id": run_id,
        "is_active": is_active,
        "is_archived": is_archived,
        "archived_at": archived_at,
        "archive_reason": archive_reason,
        "missing_successful_runs": 0,
    }

    if existing is not None:
        price = retained_exact_initial_price(existing, lot)
        if price is not None:
            values["start_price"] = price
        for name in SOURCE_FACT_FIELDS:
            if name in values and values[name] in (None, "", []):
                values[name] = getattr(existing, name, values[name])
        # A catalogue projection often omits the procedure timeline. Absence
        # is not evidence that an exact publication's observed date vanished.
        # A new nonempty date still replaces the previous observation.
        for name in ("application_start_at", "application_deadline", "auction_at"):
            if values[name] is None:
                values[name] = getattr(existing, name)
    return values


def persist_changed_lots_batch(
    session: Session,
    lots: list[NormalizedLot],
    run_id: str,
    *,
    batch_size: int = 500,
    existing_sources: dict[str, SourceLot] | None = None,
) -> BatchPersistenceStats:
    """Set-based exact-identity persistence; fuzzy reconciliation remains a later phase."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    from bankrotai.services.source_lot_exclusions import assert_not_excluded

    assert_not_excluded(session, lots)
    from bankrotai.services.mets_identity_aliases import resolve_mets_alias_lots
    lots = resolve_mets_alias_lots(session, lots)
    skipped = persisted = chunks = 0
    for offset in range(0, len(lots), batch_size):
        chunk_skipped, chunk_persisted = _persist_changed_lots_chunk(
            session,
            lots[offset : offset + batch_size],
            run_id,
            existing_sources=existing_sources or {},
        )
        skipped += chunk_skipped
        persisted += chunk_persisted
        chunks += 1
    return BatchPersistenceStats(
        received=len(lots),
        semantic_skipped=skipped,
        persisted=persisted,
        chunks=chunks,
    )


def _persist_changed_lots_chunk(
    session: Session,
    lots: list[NormalizedLot],
    run_id: str,
    *,
    existing_sources: dict[str, SourceLot],
) -> tuple[int, int]:
    if not lots:
        return 0, 0
    dialect = session.get_bind().dialect.name
    insert_factory = postgres_insert if dialect == "postgresql" else sqlite_insert if dialect == "sqlite" else None
    if insert_factory is None:
        raise RuntimeError(f"Batch source persistence is unsupported for dialect {dialect}")

    # An already-linked source must keep its historical/manual canonical group
    # during normal refresh. Only NEW publications receive new sale-level keys.
    existing_links = {
        row.external_id: row
        for row in session.scalars(select(SourceLot).where(
            SourceLot.source_system == lots[0].source_system,
            SourceLot.external_id.in_([lot.external_id for lot in lots]),
        )).all()
    }
    canonical_values = {
        _canonical_key(lot): {
            "canonical_key": _canonical_key(lot),
            "title": lot.title,
            "category": lot.category,
            "region_code": normalize_region_code(
                str((lot.raw_data or {}).get("region_code") or lot.region_name or lot.region_slug or "")
            ),
            "address": lot.address,
            "cadastral_number": lot.cadastral_number,
            "area": lot.area,
        }
        for lot in lots if lot.external_id not in existing_links
    }
    if canonical_values:
        canonical_statement = insert_factory(CanonicalLot).values(list(canonical_values.values()))
        canonical_excluded = canonical_statement.excluded
        session.execute(
            canonical_statement.on_conflict_do_update(
                index_elements=["canonical_key"],
                set_={
                    "title": canonical_excluded.title,
                    "category": canonical_excluded.category,
                    "region_code": canonical_excluded.region_code,
                    "address": canonical_excluded.address,
                    "cadastral_number": canonical_excluded.cadastral_number,
                    "area": canonical_excluded.area,
                    "updated_at": utc_now(),
                },
            )
        )
    keys = set(canonical_values)
    canonicals = {
        row.canonical_key: row
        for row in session.scalars(select(CanonicalLot).where(CanonicalLot.canonical_key.in_(keys))).all()
    } if keys else {}

    external_ids = [lot.external_id for lot in lots]
    existing_processed = {
        row.external_id: row
        for row in session.scalars(
            select(ProcessedLot).where(
                ProcessedLot.source_system == lots[0].source_system,
                ProcessedLot.external_id.in_(external_ids),
            )
        ).all()
    }
    # Extra guard for direct batch callers, beyond ingestion.py's older
    # fingerprint gate. Skip only when *both* persisted projections match.
    # Preserve observation/coverage liveness via one set-based UPDATE.
    unchanged_ids: list[str] = []
    unchanged_raw_by_id: dict[str, dict[str, Any]] = {}
    unchanged_source_updated_by_id: dict[str, Any] = {}
    remaining: list[NormalizedLot] = []
    for lot in lots:
        source = existing_links.get(lot.external_id)
        processed_row = existing_processed.get(lot.external_id)
        if source is None or processed_row is None or source.processed_lot_id != processed_row.id:
            remaining.append(lot)
            continue
        proposed_processed = _processed_values(lot, processed_row, source=source)
        # Comparing every stored processed field prevents losing updates in
        # fields that do not also exist on SourceLot.
        processed_same = all(
            getattr(processed_row, key) == val
            for key, val in proposed_processed.items()
            if key != "last_update"
        )
        projected_source = _source_values(
            lot, run_id=run_id, canonical_lot_id=source.canonical_lot_id,
            processed_lot_id=processed_row.id, existing=source,
        )
        if processed_same and not compare_source_values(source, projected_source).changed:
            unchanged_ids.append(lot.external_id)
            previous_raw = source.raw_data if isinstance(source.raw_data, dict) else {}
            projected_raw = projected_source["raw_data"] if isinstance(projected_source["raw_data"], dict) else {}
            # A semantic skip must still advance transport/freshness evidence.
            # Preserve previous detail-only metadata if a direct batch caller
            # supplies only a catalogue projection, while allowing fresh
            # transport fields (for example listing_fingerprint) to advance.
            unchanged_raw_by_id[lot.external_id] = {**previous_raw, **projected_raw}
            incoming_source_updated = projected_source["source_updated_at"]
            previous_source_updated = source.source_updated_at
            unchanged_source_updated_by_id[lot.external_id] = (
                incoming_source_updated
                if (
                    incoming_source_updated is not None
                    and (
                        previous_source_updated is None
                        or incoming_source_updated >= previous_source_updated
                    )
                )
                else previous_source_updated
            )
        else:
            remaining.append(lot)
    if unchanged_ids:
        source_table = SourceLot.__table__
        observed_at = utc_now()
        metadata_update = (
            update(source_table)
            .where(
                source_table.c.source_system == bindparam("p_source_system"),
                source_table.c.external_id == bindparam("p_external_id"),
            )
            .values(
                raw_data=bindparam("p_raw_data", type_=source_table.c.raw_data.type),
                source_updated_at=bindparam(
                    "p_source_updated_at", type_=source_table.c.source_updated_at.type
                ),
                last_seen_at=bindparam("p_last_seen_at", type_=source_table.c.last_seen_at.type),
                last_sync_run_id=bindparam("p_last_sync_run_id"),
                missing_successful_runs=0,
            )
        )
        session.execute(
            metadata_update,
            [
                {
                    "p_source_system": lots[0].source_system,
                    "p_external_id": external_id,
                    "p_raw_data": unchanged_raw_by_id[external_id],
                    "p_source_updated_at": unchanged_source_updated_by_id[external_id],
                    "p_last_seen_at": observed_at,
                    "p_last_sync_run_id": run_id,
                }
                for external_id in unchanged_ids
            ],
        )
    semantic_skipped = len(unchanged_ids)
    lots = remaining
    if not lots:
        return semantic_skipped, 0

    old_status_by_id = {external_id: row.auction_status for external_id, row in existing_processed.items()}
    old_price_by_id = {external_id: row.current_price for external_id, row in existing_processed.items()}
    processed_values = [_processed_values(lot, existing_processed.get(lot.external_id),
                                         source=existing_links.get(lot.external_id)) for lot in lots]
    processed_statement = insert_factory(ProcessedLot).values(processed_values)
    processed_excluded = processed_statement.excluded
    immutable_processed = {"source_system", "external_id", "id", "created_at", "review_status"}
    reviewed_fields = MANUAL_FINANCIAL_FIELDS
    processed_updates = {
        column.name: (
            case(
                (ProcessedLot.review_status.isnot(None), getattr(ProcessedLot, column.name)),
                else_=getattr(processed_excluded, column.name),
            )
            if column.name in reviewed_fields
            else getattr(processed_excluded, column.name)
        )
        for column in ProcessedLot.__table__.columns
        if column.name not in immutable_processed and column.name in processed_values[0]
    }
    geo_input_changed = and_(
        or_(
            ProcessedLot.address.is_distinct_from(processed_excluded.address),
            ProcessedLot.cadastral_number.is_distinct_from(processed_excluded.cadastral_number),
            cast(ProcessedLot.cadastral_numbers, String).is_distinct_from(
                cast(processed_excluded.cadastral_numbers, String)
            ),
            ProcessedLot.title.is_distinct_from(processed_excluded.title),
            ProcessedLot.description.is_distinct_from(processed_excluded.description),
            ProcessedLot.region_name.is_distinct_from(processed_excluded.region_name),
            ProcessedLot.region_code.is_distinct_from(processed_excluded.region_code),
        ),
    )
    reactivated_without_geo = and_(
        ProcessedLot.is_archived.is_(True), processed_excluded.is_archived.is_(False),
        or_(ProcessedLot.current_geo_lat.is_(None), ProcessedLot.current_geo_lon.is_(None)),
    )
    processed_updates["needs_geo_check"] = case(
        (or_(geo_input_changed, reactivated_without_geo), True),
        else_=ProcessedLot.needs_geo_check,
    )
    processed_updates["geo_input_hash"] = case(
        (geo_input_changed, None),
        else_=ProcessedLot.geo_input_hash,
    )
    # Keep only verified registry points for the same cadastral object.
    # Text edits still invalidate the hash and request a fresh check above.
    retained = retained_batch_ids(session, processed_values, existing_processed)
    clear_geo = and_(geo_input_changed, ProcessedLot.id.not_in(retained)) if retained else geo_input_changed
    for geo_field in ("current_geo_lat", "current_geo_lon", "current_geo_source",
                      "current_geo_confidence", "current_geo_observed_at"):
        processed_updates[geo_field] = case(
            (clear_geo, None), else_=getattr(ProcessedLot, geo_field),
        )
    session.execute(
        processed_statement.on_conflict_do_update(
            index_elements=["source_system", "external_id"],
            set_=processed_updates,
        )
    )
    processed = {
        row.external_id: row
        for row in session.scalars(
            select(ProcessedLot).where(
                ProcessedLot.source_system == lots[0].source_system,
                ProcessedLot.external_id.in_(external_ids),
            )
        ).all()
    }
    history_values = []
    for lot, proposed in zip(lots, processed_values, strict=True):
        old_status = old_status_by_id.get(lot.external_id)
        new_status = proposed["auction_status"]
        if new_status and new_status != old_status:
            history_values.append(
                {
                    "lot_id": processed[lot.external_id].id,
                    "old_status": old_status,
                    "new_status": new_status,
                    "source": lot.source or "sync",
                }
            )
    if history_values:
        session.execute(insert(LotStatusHistory), history_values)

    price_history_values = []
    for lot in lots:
        new_price = _to_decimal(lot.current_price)
        if new_price is None or new_price == old_price_by_id.get(lot.external_id):
            continue
        price_history_values.append(
            {
                "lot_id": processed[lot.external_id].id,
                "source": lot.source or "sync",
                "price_kind": "current",
                "amount": new_price,
                "metadata_json": {"sync_run_id": run_id},
            }
        )
    if price_history_values:
        session.execute(insert(LotPriceEvent), price_history_values)

    values = [
        _source_values(
            lot,
            run_id=run_id,
            canonical_lot_id=(
                existing_links[lot.external_id].canonical_lot_id
                if lot.external_id in existing_links else canonicals[_canonical_key(lot)].id
            ),
            processed_lot_id=processed[lot.external_id].id,
            existing=existing_sources.get(lot.external_id) or existing_links.get(lot.external_id),
        )
        for lot in lots
    ]
    statement = insert_factory(SourceLot).values(values)
    excluded = statement.excluded
    immutable = {"source_system", "external_id", "first_seen_at", "created_at", "canonical_lot_id"}
    update_values = {
        column.name: getattr(excluded, column.name)
        for column in SourceLot.__table__.columns
        if column.name not in immutable and column.name != "id" and column.name in values[0]
    }
    session.execute(
        statement.on_conflict_do_update(
            index_elements=["source_system", "external_id"],
            set_=update_values,
        )
    )
    return semantic_skipped, len(lots)
