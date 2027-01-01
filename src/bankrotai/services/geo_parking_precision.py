"""A building address observation is not an individual parking-space proof."""
from collections.abc import Mapping
import re
from typing import Any

from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.services.asset_category import primary_object_title

ADDRESS_PROVIDERS = frozenset({"photon", "photon_locality", "nominatim", "yandex"})
CATEGORIES = frozenset({"parking", "real_estate"})
REASON = "parking_exact_unit_unverified"
_PARKING = re.compile(r"^\s*(?:(?:продажа|реализация)\s+)?(?:машино[- ]?место|парковочное\s+место)\b", re.I)
# Avoid applying the parking-only rule to a sale that explicitly bundles
# another individually offered type. Building/address/area mentions alone
# are expected in parking descriptions and are not additional assets.
_ADDITIONAL = re.compile(
    r"(?:\b(?:и|также|вместе\s+с|дополнительно\s+(?:прода[её]тся|реализуется))\s+|[;\r\n]\s*)"
    r"(?:(?:жилое|нежилое|жилой|земельный)\s+)?"
    r"(?:квартир\w*|здани\w*|помещени\w*|участ(?:ок|ка|ки|ков)|дом\b|гараж\w*|"
    r"машино[- ]?мест\w*|парковочн\w*\s+мест\w*)\b", re.I,
)
_TITLE_OTHER = re.compile(
    r",\s*(?:квартир\w*|жилой\s+дом|земельн\w*\s+участ\w*|"
    r"(?:жилое|нежилое)\s+помещение|гараж\w*)\b", re.I,
)


def parking_only(title: str | None, description: str | None, category: str | None) -> bool:
    if category not in CATEGORIES:
        return False
    primary = primary_object_title(title or "")
    evidence = f"{primary} {description or ''}"
    return (bool(_PARKING.match(primary)) and not _TITLE_OTHER.search(primary)
            and not _ADDITIONAL.search(evidence)
            and len(set(extract_cadastral_numbers(evidence))) <= 1)


def _single_asset(*values: Any) -> bool:
    numbers: set[str] = set()
    for value in values:
        if value is None or value == "":
            continue
        if isinstance(value, str):
            numbers.add(value)
        elif isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
            numbers.update(value)
        else:
            return False
    return len(numbers) <= 1


def exact_source_parking(lot: Any, source: Any) -> bool:
    if (source is None or source.processed_lot_id != lot.id
            or (source.source_system, source.external_id) != (lot.source_system, lot.external_id)):
        return False
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    return (raw.get("detail_identity_verified") is True and raw.get("detail_external_id") == lot.external_id
            and _single_asset(lot.cadastral_number, lot.cadastral_numbers, source.cadastral_number,
                              raw.get("cadastral_numbers"))
            and parking_only(source.title, source.description, source.category)
            and parking_only(lot.title, lot.description, lot.category))


def parking_result_rejection(lot: Any, result: Any) -> str | None:
    """Do not promote address-only evidence on an exact parking-only source."""
    if (getattr(result, "source", None) not in ADDRESS_PROVIDERS
            or not parking_only(getattr(lot, "title", None), getattr(lot, "description", None),
                                getattr(lot, "category", None))):
        return None
    from sqlalchemy import select
    from sqlalchemy.orm import object_session
    from bankrotai.db import SourceLot

    session = object_session(lot)
    if session is None:
        return None
    source = session.scalar(select(SourceLot).where(
        SourceLot.processed_lot_id == lot.id, SourceLot.source_system == lot.source_system,
        SourceLot.external_id == lot.external_id,
    ))
    return REASON if exact_source_parking(lot, source) else None


def parking_map_evidence_columns() -> tuple:
    """One exact SQL source join; avoid loading source prose for unrelated rows."""
    from sqlalchemy import and_, case
    from bankrotai.db import ProcessedLot as P, SourceLot as S

    candidate = and_(P.current_geo_source.in_(ADDRESS_PROVIDERS), P.category.in_(CATEGORIES),
                     S.category.in_(CATEGORIES))
    exact = and_(candidate, S.processed_lot_id == P.id,
                 S.source_system == P.source_system, S.external_id == P.external_id,
                 S.raw_data["detail_identity_verified"].as_boolean().is_(True),
                 S.raw_data["detail_external_id"].as_string() == P.external_id)
    return (
        exact.is_(True).label("parking_source_exact"),
        case((exact, S.title), else_=None).label("parking_source_title"),
        case((exact, S.description), else_=None).label("parking_source_description"),
        case((exact, S.category), else_=None).label("parking_source_category"),
        case((exact, P.current_geo_source), else_=None).label("parking_geo_provider"),
        case((exact, P.cadastral_number), else_=None).label("parking_projection_cadastre"),
        case((exact, P.cadastral_numbers), else_=None).label("parking_projection_cadastres"),
        case((exact, S.cadastral_number), else_=None).label("parking_source_cadastre"),
        case((exact, S.raw_data["cadastral_numbers"]), else_=None).label("parking_source_cadastres"),
    )


def parking_map_point_rejection(row: Mapping[str, Any]) -> str | None:
    if (row.get("parking_source_exact") is not True or row.get("parking_geo_provider") not in ADDRESS_PROVIDERS
            or not _single_asset(row.get("parking_projection_cadastre"), row.get("parking_projection_cadastres"),
                                 row.get("parking_source_cadastre"), row.get("parking_source_cadastres"))
            or not parking_only(row.get("parking_source_title"), row.get("parking_source_description"),
                                row.get("parking_source_category"))
            or not parking_only(row.get("title"), row.get("description"), row.get("category"))):
        return None
    return REASON
