from __future__ import annotations

from datetime import datetime, timezone
from time import perf_counter
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from bankrotai.services.map_source_filters import source_match_condition
from bankrotai.services.map_lifecycle import active_map_condition
from bankrotai.core import get_region_query_values
from bankrotai.db import LotGeoSnapshot, ProcessedLot, SourceLot
from bankrotai.services.linked_timing import evidence
from bankrotai.services.roseltorg_dates import confirmed_day
from bankrotai.services.source_auction_facts import auction_timing_kind, business_datetime_iso, source_auction_date, source_price_checked_at, trusted_preview_raw, unverified_auction_fields
from bankrotai.services.map_geo_projection import current_map_geo
from bankrotai.services.geo_building_projection import public_geo_projection_condition
from bankrotai.services.stale_status_review import status_review_indicator
from bankrotai.services.duplicate_projection_policy import sale_projection_key, valid_duplicate_target
from bankrotai.services.map_sale_evidence import sale_evidence
from bankrotai.services.geo_parking_precision import (
    ADDRESS_PROVIDERS, REASON as PARKING_PRECISION_REASON, exact_source_parking,
    parking_map_evidence_columns, parking_map_point_rejection, parking_source_exact_condition,
)
from bankrotai.services.map_property_eligibility import map_source_join_condition


def extract_map_image_urls(raw_data: object) -> list[str]:
    """Extract unique public image URLs from heterogeneous source payloads."""
    preferred_keys = (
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
    )
    found: list[str] = []

    def collect(value: object, depth: int = 0) -> None:
        if depth > 4:
            return
        if isinstance(value, str):
            candidate = value.strip()
            if candidate.startswith("//"):
                candidate = "https:" + candidate
            parsed = urlparse(candidate)
            if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
                found.append(candidate)
            return
        if isinstance(value, (list, tuple)):
            for item in value:
                collect(item, depth + 1)
            return
        if isinstance(value, dict):
            lowered = {str(key).lower(): item for key, item in value.items()}
            if depth > 0:
                for key in ("url", "src"):
                    if key in lowered:
                        collect(lowered[key], depth + 1)
            for key in preferred_keys:
                if key in lowered:
                    collect(lowered[key], depth + 1)
            for key, item in lowered.items():
                if any(token in key for token in ("image", "photo", "thumb")):
                    collect(item, depth + 1)

    collect(raw_data)
    return list(dict.fromkeys(found))


def _display_datetime(value: datetime | None) -> str | None:
    if not value:
        return None
    utc_value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return utc_value.isoformat().replace("+00:00", "Z")


def _map_lot_payload(
    lot: ProcessedLot,
    geo: LotGeoSnapshot | None,
    source_rows: list[tuple[ProcessedLot, SourceLot]],
    *,
    linked_gis: tuple[SourceLot, str, dict[str, datetime]] | None = None,
) -> dict:
    sources = [source for _processed, source in source_rows]
    primary = next(
        (item for item in sources if item.source_system == lot.source_system and item.external_id == lot.external_id),
        None,
    )
    parking_rejection = lot.current_geo_source in ADDRESS_PROVIDERS and exact_source_parking(lot, primary)
    if parking_rejection:
        geo = None
    source_url = primary.source_url if primary and primary.source_url else lot.source_url or lot.lot_url
    source_system = (lot.source_system or lot.source or "").casefold()
    images: list[str] = []
    gis_url = None
    etp_url = None
    russia_url = None
    for source in ([primary] if primary is not None else []):
        raw = trusted_preview_raw(source)
        for url in extract_map_image_urls(raw):
            if url not in images:
                images.append(url)
        system = (source.source_system or "").casefold()
        if system == "bidexpert.ru":
            from bankrotai.services.bidexpert_gis_evidence import bidexpert_official_source_url
            gis_url = bidexpert_official_source_url(source)
        else:
            gis_url = gis_url or raw.get("gis_torgi_url") or (source.source_url if "torgi.gov" in system else None)
        etp_url = etp_url or raw.get("etp_url") or (source.source_url if "lot-online" in system else None)
        russia_url = russia_url or raw.get("torgi_russia_url")

    timing_source, linked_key, linked_dates = linked_gis or (primary, None, {})
    if linked_gis is not None:
        gis_url = timing_source.source_url or timing_source.lot_url if timing_source else None
    def timing(field: str) -> datetime | None:
        return linked_dates[field] if field in linked_dates else source_auction_date(primary, field)

    price_field = "current_price" if lot.current_price is not None else "start_price"
    price_observed_at = source_price_checked_at(primary, price_field, getattr(lot, price_field))
    primary_raw = primary.raw_data if primary and isinstance(primary.raw_data, dict) else {}
    minimum_price = primary_raw.get("minimum_price")
    publications = [
        {
            "processed_lot_id": processed.id,
            "source_system": source.source_system,
            "external_id": source.external_id,
            "title": processed.title,
            "price": float(processed.current_price if processed.current_price is not None else processed.start_price)
            if (processed.current_price is not None or processed.start_price is not None)
            else None,
            "url": source.source_url or processed.source_url or processed.lot_url,
            "is_primary": processed.id == lot.id,
        }
        for processed, source in source_rows
    ]
    if not publications:
        publications.append(
            {
                "processed_lot_id": lot.id,
                "source_system": lot.source_system or lot.source,
                "external_id": lot.external_id,
                "title": lot.title,
                "price": float(lot.current_price if lot.current_price is not None else lot.start_price)
                if (lot.current_price is not None or lot.start_price is not None)
                else None,
                "url": lot.source_url or lot.lot_url,
                "is_primary": True,
            }
        )
    return {
        "id": lot.id,
        "external_id": lot.external_id,
        "publication_identity_key": linked_key or sale_projection_key(lot),
        "sale_evidence": sale_evidence(lot, primary),
        "title": lot.title,
        "description": lot.description,
        "address": lot.address,
        "cadastral_number": lot.cadastral_number,
        "category": lot.category,
        "region": lot.region_name or lot.region_slug,
        "status": lot.auction_status,
        "status_verification": status_review_indicator(primary),
        "is_archived": lot.is_archived,
        "review_status": lot.review_status,
        "current_price": float(lot.current_price) if lot.current_price is not None else None,
        "start_price": float(lot.start_price) if lot.start_price is not None else None,
        "minimum_price": float(minimum_price) if minimum_price is not None else None,
        "price_observed_at": _display_datetime(price_observed_at),
        "next_interval_price": float(primary.next_interval_price)
        if primary and primary.next_interval_price is not None
        else None,
        "next_price_reduction_at": business_datetime_iso(primary.next_price_reduction_at if primary else None),
        "lat": geo.centroid_lat if geo is not None else None,
        "lon": geo.centroid_lon if geo is not None else None,
        "geometry": geo.geometry_json if geo is not None else None,
        "confidence": geo.geo_confidence if geo is not None else "unknown",
        **({"geo_precision": "building"} if geo is not None and geo.geo_confidence == "building" else {}),
        "geo_source": geo.geo_source if geo is not None else None,
        **({"geo_precision_reason": PARKING_PRECISION_REASON} if parking_rejection else {}),
        "source": lot.source_system or lot.source,
        "source_name": " / ".join(dict.fromkeys(item.platform_name or item.source_system for item in sources))
        if sources
        else lot.source_system or lot.source,
        "source_url": source_url,
        "gis_torgi_url": gis_url or (source_url if "torgi.gov" in source_system else None),
        "etp_url": etp_url or (source_url if "lot-online" in source_system else None),
        "torgi_russia_url": russia_url,
        "image_url": images[0] if images else None,
        "image_urls": images,
        "procedure_number": primary.procedure_number if primary else None,
        "application_start_at": business_datetime_iso(timing("application_start_at")),
        "application_start_day": confirmed_day(timing_source),
        "application_deadline": business_datetime_iso(timing("application_deadline")),
        "auction_at": business_datetime_iso(timing("auction_at")),
        "result_at": business_datetime_iso(evidence(timing_source).get("result_at")),
        "auction_timing_kind": auction_timing_kind(timing_source),
        "unverified_auction_fields": unverified_auction_fields(timing_source),
        "sources": publications,
    }


def _map_base_filters(
    *,
    city_slug: str | None,
    region_code: str | None,
    min_start_price: float | None,
    max_start_price: float | None,
    include_archived: bool,
    review_status: str | None,
    sources: tuple[str, ...] = (),
) -> list:
    filters = [ProcessedLot.duplicate_of_id.is_(None)]
    if sources:
        filters.append(source_match_condition(sources))
    if city_slug:
        filters.append(ProcessedLot.region_slug.in_(get_region_query_values(city_slug)))
    if region_code:
        filters.append(ProcessedLot.region_code == region_code)
    if min_start_price is not None:
        filters.append(ProcessedLot.start_price >= min_start_price)
    if max_start_price is not None:
        filters.append(ProcessedLot.start_price <= max_start_price)
    if not include_archived:
        filters.append(active_map_condition())
    if review_status:
        filters.append(ProcessedLot.review_status == review_status)
    return filters


def build_map_lot_statistics(
    session: Session,
    *,
    city_slug: str | None,
    region_code: str | None = None,
    min_start_price: float | None = None,
    max_start_price: float | None = None,
    include_archived: bool = False,
    review_status: str | None = None,
    sources: tuple[str, ...] = (),
) -> dict:
    filters = _map_base_filters(
        city_slug=city_slug,
        region_code=region_code,
        min_start_price=min_start_price,
        max_start_price=max_start_price,
        include_archived=include_archived,
        review_status=review_status,
        sources=sources,
    )
    total = session.scalar(select(func.count(ProcessedLot.id)).where(*filters)) or 0
    mapped_total = (
        session.scalar(
            select(func.count(ProcessedLot.id)).where(
                *filters,
                ProcessedLot.current_geo_lat.is_not(None),
                ProcessedLot.current_geo_lon.is_not(None), public_geo_projection_condition(),
            )
        )
        or 0
    )
    # Conservative parking-only correction to the physical count. A sale
    # with an unresolved unit is still included in total, not mapped_total.
    candidate_rows = session.execute(select(
        ProcessedLot.title, ProcessedLot.description, ProcessedLot.category, *parking_map_evidence_columns(),
    ).select_from(ProcessedLot).join(SourceLot, map_source_join_condition()).where(
        *filters, ProcessedLot.current_geo_lat.is_not(None), ProcessedLot.current_geo_lon.is_not(None),
        parking_source_exact_condition(), public_geo_projection_condition(),
    ).execution_options(yield_per=500))
    try:
        mapped_total -= sum(parking_map_point_rejection(row._mapping) is not None for row in candidate_rows)
    finally:
        candidate_rows.close()
    updated_at = session.scalar(select(func.max(ProcessedLot.last_update)).where(*filters))
    return {"total": total, "mapped_total": mapped_total, "updated_at": updated_at}


def build_map_lots_response(
    session: Session,
    *,
    city_slug: str | None,
    region_code: str | None = None,
    min_start_price: float | None = None,
    max_start_price: float | None = None,
    include_archived: bool = False,
    limit: int = 3000,
    west: float | None = None,
    south: float | None = None,
    east: float | None = None,
    north: float | None = None,
    review_status: str | None = None,
    sources: tuple[str, ...] = (),
    statistics: dict | None = None,
    defer_statistics: bool = False,
) -> dict:
    started = perf_counter()
    filters = _map_base_filters(
        city_slug=city_slug,
        region_code=region_code,
        min_start_price=min_start_price,
        max_start_price=max_start_price,
        include_archived=include_archived,
        review_status=review_status,
        sources=sources,
    )
    map_filters = list(filters)
    if all(value is not None for value in (west, south, east, north)):
        assert west is not None and south is not None and east is not None and north is not None
        map_filters.extend(
            (
                ProcessedLot.current_geo_lat >= south,
                ProcessedLot.current_geo_lat <= north,
            )
        )
        if west <= east:
            map_filters.extend(
                (
                    ProcessedLot.current_geo_lon >= west,
                    ProcessedLot.current_geo_lon <= east,
                )
            )
        else:
            map_filters.append(
                or_(
                    ProcessedLot.current_geo_lon >= west,
                    ProcessedLot.current_geo_lon <= east,
                )
            )

    statement = (
        select(
            ProcessedLot.id,
            ProcessedLot.title,
            ProcessedLot.address,
            ProcessedLot.current_price,
            ProcessedLot.start_price,
            ProcessedLot.region_code,
            ProcessedLot.auction_status,
            ProcessedLot.is_archived,
            ProcessedLot.review_status,
            ProcessedLot.current_geo_confidence,
            ProcessedLot.category, ProcessedLot.description,
            *parking_map_evidence_columns(),
            ProcessedLot.current_geo_lat.label("centroid_lat"),
            ProcessedLot.current_geo_lon.label("centroid_lon"),
        )
        .select_from(ProcessedLot)
        .outerjoin(SourceLot, map_source_join_condition())
        .where(
            *map_filters,
            ProcessedLot.current_geo_lat.is_not(None),
            ProcessedLot.current_geo_lon.is_not(None), public_geo_projection_condition(),
        )
        .order_by(ProcessedLot.last_update.desc(), ProcessedLot.id.desc())
    )
    # Retain the bounded SQL LIMIT, but do not let a rejected address-only
    # parking observation consume a viewport item or the truncation sentinel.
    # Advance through a stable order until enough visible rows are found.
    rows: list[Any] = []
    offset = 0
    page_size = max(1, limit + 1)
    while len(rows) < limit + 1:
        batch = session.execute(statement.limit(page_size).offset(offset)).all()
        rows.extend(row for row in batch if not parking_map_point_rejection(row._mapping))
        if len(batch) < page_size:
            break
        offset += len(batch)
    truncated = len(rows) > limit
    rows = rows[:limit]

    statistics_exact = not defer_statistics
    if defer_statistics and statistics is None:
        # A cold, wide viewport must not wait for full-dataset aggregate scans
        # before it can render markers. Exact statistics can still be reused
        # when another request has already populated the process cache.
        visible_total = len(rows) + (1 if truncated else 0)
        statistics = {
            "total": visible_total,
            "mapped_total": visible_total,
            "updated_at": None,
        }
    if statistics is None:
        statistics = build_map_lot_statistics(
            session,
            city_slug=city_slug,
            region_code=region_code,
            min_start_price=min_start_price,
            max_start_price=max_start_price,
            include_archived=include_archived,
            review_status=review_status,
            sources=sources,
        )
    total = statistics["total"]
    mapped_total = statistics["mapped_total"]
    updated_at = statistics["updated_at"]

    items = [
        {
            "id": row.id,
            "title": row.title,
            "address": row.address,
            "current_price": float(row.current_price) if row.current_price is not None else None,
            "start_price": float(row.start_price) if row.start_price is not None else None,
            "region_code": row.region_code,
            "status": row.auction_status,
            "is_archived": row.is_archived,
            "review_status": row.review_status,
            **({"confidence": "locality"} if row.current_geo_confidence == "locality" else {}),
            **({"geo_precision": "building"} if row.current_geo_confidence == "building" else {}),
            "lat": row.centroid_lat,
            "lon": row.centroid_lon,
        }
        for row in rows
    ]
    return {
        "items": items,
        "returned": len(items),
        "limit": limit,
        "truncated": truncated,
        "total": total,
        "mapped_total": mapped_total,
        "without_coordinates": max(total - mapped_total, 0),
        "updated_at": updated_at,
        "statistics_exact": statistics_exact,
        "timings": {"server_ms": round((perf_counter() - started) * 1000, 1)},
    }


def build_map_lot_detail(session: Session, lot_id: int) -> dict | None:
    lot = session.get(ProcessedLot, lot_id)
    if lot is None:
        return None
    latest_geo = session.scalar(
        select(LotGeoSnapshot)
        .where(
            LotGeoSnapshot.lot_id == lot_id,
            LotGeoSnapshot.centroid_lat == lot.current_geo_lat,
            LotGeoSnapshot.centroid_lon == lot.current_geo_lon,
        )
        .order_by(LotGeoSnapshot.observed_at.desc(), LotGeoSnapshot.id.desc())
    )
    latest_geo = current_map_geo(lot, latest_geo)
    from types import SimpleNamespace
    from bankrotai.services.geographic_source_identity import geographic_source_identity_available
    if latest_geo is not None and not geographic_source_identity_available(session, lot, SimpleNamespace(
            source=latest_geo.geo_source,
            cadastral_number=(latest_geo.metadata_json or {}).get("cadastral_number"))):
        latest_geo = None
    # Detail remains readable while GEO is invalidated or being rechecked.
    # Never revive an old snapshot to satisfy a stale published marker.
    source_rows = list(
        session.execute(
            select(ProcessedLot, SourceLot)
            .join(SourceLot, SourceLot.processed_lot_id == ProcessedLot.id)
            .where(or_(ProcessedLot.id == lot_id, ProcessedLot.duplicate_of_id == lot_id))
            .order_by(ProcessedLot.id, SourceLot.id)
        )
    )
    # A legacy projection or a stale CanonicalLot relation is not evidence
    # that these publications describe the same sale. Validate even on reads.
    source_rows = [
        (processed, source) for processed, source in source_rows
        if (processed.source_system, processed.external_id) == (source.source_system, source.external_id)
        and (processed.id == lot_id or valid_duplicate_target(processed, lot))
    ]
    primary_source = next((source for processed, source in source_rows if processed.id == lot_id), None)
    if primary_source is not None:
        from bankrotai.services.map_linked_publications import linked_gis_publication
        linked = linked_gis_publication(session, lot, primary_source)
        if linked is not None:
            counterpart, official, key, dates = linked
            if not any(processed.id == counterpart[0].id for processed, _source in source_rows):
                source_rows.append(counterpart)
            return _map_lot_payload(lot, latest_geo, source_rows, linked_gis=(official, key, dates))
    payload = _map_lot_payload(lot, latest_geo, source_rows)
    if primary_source is not None and primary_source.source_system in {"torgi-russia.ru", "fedresurs.ru"}:
        from bankrotai.services.map_mirror_target import mirror_target_id
        payload["publication_target_id"] = mirror_target_id(session, lot, primary_source)
    elif primary_source is not None and primary_source.source_system in {"bidexpert.ru", "lot-online.ru"}:
        from bankrotai.services.map_catalogue_target import catalogue_target_id
        payload["publication_target_id"] = catalogue_target_id(session, lot, primary_source)
    return payload
