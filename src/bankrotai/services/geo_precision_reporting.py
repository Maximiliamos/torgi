"""Read-only precision-aware GEO coverage; scheduling predicates remain independent."""
from collections import Counter
from typing import Any

from sqlalchemy import func, or_, select

from bankrotai.db import GeoFailure, ProcessedLot, SourceLot
from bankrotai.services.geo_building_projection import public_geo_projection_condition
from bankrotai.services.geo_parking_precision import (
    parking_map_evidence_columns, parking_map_point_rejection, parking_source_exact_condition,
)
from bankrotai.services.map_lifecycle import active_map_condition
from bankrotai.services.map_property_eligibility import map_source_join_condition


def _parking_rejections(session, population, has_geo):
    """Only exact primary-source address candidates within the counted set.

    The selected title/description never leaves this in-memory diagnostic;
    native category and provider predicates prefilter the streamed rows.
    """
    lot = ProcessedLot
    input_present = or_(lot.cadastral_number.is_not(None), lot.address.is_not(None))
    # Both accepted Russian parking titles contain this literal word.
    # Explicit case pairs also work with SQLite and C database locales.
    # Reject unrelated rows before parsing large source JSON documents.
    place = r"[мМ][еЕ][сС][тТ][оО]"
    rows = session.execute(select(
        lot.title, lot.description, lot.category, lot.current_geo_source, lot.current_geo_confidence,
        input_present.is_(True).label("input_present"), *parking_map_evidence_columns(),
    ).select_from(lot).join(SourceLot, map_source_join_condition()).where(
        *population, has_geo, lot.title.regexp_match(place),
        SourceLot.title.regexp_match(place), parking_source_exact_condition(),
    ).execution_options(yield_per=500))
    counts: Counter[tuple[str | None, str | None]] = Counter()
    inputs = 0
    try:
        for row in rows:
            if parking_map_point_rejection(row._mapping):
                counts[(row.current_geo_source, row.current_geo_confidence)] += 1
                inputs += int(row.input_present)
    finally:
        rows.close()
    return counts, inputs


def _percentage(mapped, total):
    return (100.0 if mapped == total else min(99.9, round(100 * mapped / total, 1))) if total else None


def reporting_coverage_fields(session, population, has_geo, input_total, input_building_valid):
    lot = ProcessedLot
    building = lot.current_geo_confidence == "building"
    raw_point = lot.current_geo_lat.is_not(None) & lot.current_geo_lon.is_not(None)
    input_present = or_(lot.cadastral_number.is_not(None), lot.address.is_not(None))
    total, mapped, building_only, building_invalid, raw_count, input_raw = session.execute(select(
        func.count(), func.count().filter(has_geo), func.count().filter(has_geo, building),
        func.count().filter(raw_point, building, ~public_geo_projection_condition()),
        func.count().filter(raw_point), func.count().filter(raw_point, input_present),
    ).select_from(lot).where(*population)).one()
    parking, input_parking = _parking_rejections(session, population, has_geo)
    parking_count = sum(parking.values())
    mapped -= parking_count
    building_only -= sum(count for (_, confidence), count in parking.items() if confidence == "building")
    input_validated = input_building_valid - input_parking
    return {
        "all_sales_total": total,
        "all_sales_with_coordinates": mapped,
        "all_sales_raw_db_points": raw_count,
        "all_sales_building_only": building_only,
        "all_sales_building_unverified": building_invalid,
        "all_sales_parking_unverified": parking_count,
        "all_sales_percent": _percentage(mapped, total),
        "input_validated_coordinates": input_validated,
        "input_raw_db_points": input_raw,
        "input_precision_review": input_raw - input_validated,
        "input_validated_percent": _percentage(input_validated, input_total),
    }


def geocoding_statistics(session: Any) -> dict[str, int]:
    """Count the coordinates currently used by the map, not historical snapshots."""
    population = (ProcessedLot.duplicate_of_id.is_(None), active_map_condition())
    raw_geo = ProcessedLot.current_geo_lat.is_not(None) & ProcessedLot.current_geo_lon.is_not(None)
    has_geo = raw_geo & public_geo_projection_condition()
    grouped = session.execute(select(
        ProcessedLot.current_geo_source, ProcessedLot.current_geo_confidence,
        func.count(), func.count().filter(has_geo),
    ).where(*population, raw_geo).group_by(
        ProcessedLot.current_geo_source, ProcessedLot.current_geo_confidence,
    )).all()
    parking, _ = _parking_rejections(session, population, has_geo)
    rows = [(source, confidence, valid - parking[(source, confidence)])
            for source, confidence, _raw, valid in grouped]
    raw_db_points = sum(int(raw) for _, _, raw, _ in grouped)
    # GeoFailure.lot_id is unique. A retained failure must not make an
    # archived, duplicate or subsequently located lot look like pending work.
    missing = ~raw_geo
    active, pending, terminal = session.execute(select(
        func.count(),
        func.count().filter(missing, GeoFailure.status.not_in(("resolved", "terminal"))),
        func.count().filter(missing, GeoFailure.status == "terminal"),
    ).select_from(ProcessedLot).outerjoin(
        GeoFailure, GeoFailure.lot_id == ProcessedLot.id,
    ).where(*population)).one()
    with_coordinates = sum(int(count) for _source, _confidence, count in rows)
    result = {
        "active_lots": active,
        "with_coordinates": with_coordinates,
        "raw_db_points": raw_db_points,
        "precision_unverified": raw_db_points - with_coordinates,
        "without_coordinates": max(0, active - with_coordinates),
        "ik12": 0,
        "nspd": 0,
        "nspdmps": 0,
        "reestr54": 0,
        "yandex": 0,
        "address": 0,
        "low_confidence": 0,
        "geocoding_failed": pending,
        "geocoding_terminal": terminal,
        "unresolved_failure_records_all_lots": int(
            session.scalar(select(func.count()).where(GeoFailure.status.not_in(("resolved",)))) or 0
        ),
    }
    for source, confidence, count in rows:
        key = (
            "ik12"
            if source == "ik12_cadastral"
            else "nspd"
            if source == "nspd"
            else "nspdmps"
            if source == "nspdmps"
            else "reestr54"
            if source == "reestr54"
            else "yandex"
            if source == "yandex"
            else "address"
            if source in {"nominatim", "photon"}
            else None
        )
        if key:
            result[key] += int(count)
        if confidence in {"low", "none", "unknown"}:
            result["low_confidence"] += int(count)
    return result
