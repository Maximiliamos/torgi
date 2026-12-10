"""Applicability-aware data-quality KPIs for the current auction population.

The policy is deliberately conservative: only explicit, known asset categories can
make address/cadastral fields not applicable. Unknown or mixed categories remain
visible as unknown rather than being silently treated as not applicable.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from bankrotai.db import ProcessedLot
from bankrotai.services.map_payload import ENDED_STATUSES


POLICY_VERSION = "2026-12-10.1"

_PROPERTY_CATEGORIES = frozenset(
    {
        "land",
        "apartment",
        "living",
        "commercial_room",
        "commercial_building",
        "commercial_building_with_land",
        "house",
        "parking",
        "real_estate",
        "unfinished",
    }
)
_MOVABLE_OR_RIGHT_CATEGORIES = frozenset(
    {
        "car",
        "vehicle",
        "equipment",
        "receivable",
        "receivables",
    }
)
_UNCERTAIN_CATEGORIES = frozenset({"other", "complex", "commodity"})

_FIELD_LABELS_RU = {
    "address": "Адрес",
    "cadastre": "Кадастровый номер",
    "price": "Цена",
    "status": "Статус торгов",
    "region": "Регион",
    "url": "Ссылка на первоисточник",
}

_LEGACY_FIELD_KEYS = {
    "missing_address": "address",
    "missing_cadastre": "cadastre",
    "missing_price": "price",
    "unknown_status": "status",
    "missing_region": "region",
    "missing_url": "url",
}


def _normalize_category(value: Any) -> str:
    return str(value or "").strip().casefold().replace("ё", "е")


def field_applicability(
    category: Any,
    property_type: Any,
    field: str,
) -> bool | None:
    """Return True (required), False (not applicable), or None (unknown).

    The current schema has no procedure-type field that could prove a no-price
    auction. Price, region, URL and status are therefore required for every
    current lot. Address and cadastral number are object-specific.
    """
    if field not in _FIELD_LABELS_RU:
        raise ValueError(f"Unsupported quality field: {field}")

    if field not in {"address", "cadastre"}:
        return True

    category_key = _normalize_category(category)
    has_property_type = bool(str(property_type or "").strip())

    if category_key in _PROPERTY_CATEGORIES:
        return True
    if category_key in _MOVABLE_OR_RIGHT_CATEGORIES:
        # A property-type hint contradicts a movable/right category. Do not
        # silently choose either side; surface the applicability as unknown.
        return None if has_property_type else False
    if category_key in _UNCERTAIN_CATEGORIES:
        return True if has_property_type else None
    if has_property_type:
        return True
    return None


def _percent(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator * 100.0, 1)


def current_data_quality_kpi(session: Session) -> dict[str, Any]:
    """Aggregate current-lot quality without penalizing inapplicable fields."""
    live = (
        ProcessedLot.duplicate_of_id.is_(None)
        & ProcessedLot.is_archived.is_(False)
        & or_(
            ProcessedLot.auction_status.is_(None),
            ProcessedLot.auction_status.notin_(tuple(ENDED_STATUSES)),
        )
    )

    address_present = (
        ProcessedLot.address.isnot(None)
        & (func.trim(ProcessedLot.address) != "")
    )
    cadastre_present = (
        ProcessedLot.cadastral_number.isnot(None)
        & (func.trim(ProcessedLot.cadastral_number) != "")
    )
    price_present = (
        ProcessedLot.current_price.isnot(None)
        | ProcessedLot.start_price.isnot(None)
    )
    price_invalid = (
        (ProcessedLot.current_price.isnot(None) & (ProcessedLot.current_price <= 0))
        | (ProcessedLot.start_price.isnot(None) & (ProcessedLot.start_price <= 0))
    )
    status_text = func.lower(func.trim(ProcessedLot.auction_status))
    status_present = (
        ProcessedLot.auction_status.isnot(None)
        & (status_text != "")
    )
    status_invalid = status_text == "unknown"
    region_present = (
        ProcessedLot.region_code.isnot(None)
        & (func.trim(ProcessedLot.region_code) != "")
    )
    url_present = (
        (ProcessedLot.lot_url.isnot(None) & (func.trim(ProcessedLot.lot_url) != ""))
        | (ProcessedLot.source_url.isnot(None) & (func.trim(ProcessedLot.source_url) != ""))
    )

    rows = session.execute(
        select(
            ProcessedLot.category.label("category"),
            ProcessedLot.property_type.label("property_type"),
            func.count().label("population"),
            func.count().filter(address_present).label("address_present"),
            func.count().filter(cadastre_present).label("cadastre_present"),
            func.count().filter(price_present).label("price_present"),
            func.count().filter(price_invalid).label("price_invalid"),
            func.count().filter(status_present).label("status_present"),
            func.count().filter(status_invalid).label("status_invalid"),
            func.count().filter(region_present).label("region_present"),
            func.count().filter(url_present).label("url_present"),
        )
        .select_from(ProcessedLot)
        .where(live)
        .group_by(ProcessedLot.category, ProcessedLot.property_type)
    ).mappings().all()

    counts = {
        field: {
            "applicable_fields": 0,
            "present": 0,
            "applicable_missing": 0,
            "not_applicable": 0,
            "unknown_applicability": 0,
            "invalid": 0,
        }
        for field in _FIELD_LABELS_RU
    }
    population = 0

    for row in rows:
        group_size = int(row["population"] or 0)
        population += group_size
        for field in _FIELD_LABELS_RU:
            applicable = field_applicability(
                row["category"],
                row["property_type"],
                field,
            )
            target = counts[field]
            if applicable is False:
                target["not_applicable"] += group_size
                continue
            if applicable is None:
                target["unknown_applicability"] += group_size
                continue

            target["applicable_fields"] += group_size
            present_count = int(row[f"{field}_present"] or 0)
            invalid_count = int(row.get(f"{field}_invalid") or 0)
            # Invalid takes precedence over present: a value exists, but it
            # must not improve completeness.
            invalid_count = min(invalid_count, present_count)
            valid_present = max(0, present_count - invalid_count)
            target["present"] += valid_present
            target["invalid"] += invalid_count
            target["applicable_missing"] += max(
                0,
                group_size - present_count,
            )

    fields: dict[str, dict[str, Any]] = {}
    for field, label in _FIELD_LABELS_RU.items():
        item = counts[field]
        denominator = item["applicable_fields"]
        fields[field] = {
            "label_ru": label,
            **item,
            "completeness_percent": _percent(item["present"], denominator),
            "defect_percent": _percent(
                item["applicable_missing"] + item["invalid"],
                denominator,
            ),
        }

    totals = {
        key: sum(item[key] for item in counts.values())
        for key in (
            "applicable_fields",
            "present",
            "applicable_missing",
            "not_applicable",
            "unknown_applicability",
            "invalid",
        )
    }
    totals["completeness_percent"] = _percent(
        totals["present"],
        totals["applicable_fields"],
    )
    totals["defect_percent"] = _percent(
        totals["applicable_missing"] + totals["invalid"],
        totals["applicable_fields"],
    )

    legacy = {
        key: fields[field]["applicable_missing"]
        for key, field in _LEGACY_FIELD_KEYS.items()
    }
    legacy["unknown_status"] = (
        fields["status"]["applicable_missing"] + fields["status"]["invalid"]
    )
    legacy["non_positive_price"] = fields["price"]["invalid"]
    percentages = {
        key: fields[field]["defect_percent"]
        for key, field in _LEGACY_FIELD_KEYS.items()
    }
    percentages["non_positive_price"] = _percent(
        fields["price"]["invalid"],
        fields["price"]["applicable_fields"],
    )

    return {
        "population": population,
        "current_population": population,
        "policy_version": POLICY_VERSION,
        "fields": fields,
        "totals": totals,
        "completeness_percent": totals["completeness_percent"],
        "missing_address": legacy["missing_address"],
        "missing_cadastre": legacy["missing_cadastre"],
        "missing_price": legacy["missing_price"],
        "unknown_status": legacy["unknown_status"],
        "missing_region": legacy["missing_region"],
        "missing_url": legacy["missing_url"],
        "non_positive_price": legacy["non_positive_price"],
        "percentages": percentages,
        "policy_description_ru": (
            "Адрес и кадастровый номер обязательны для известных категорий "
            "недвижимости; для транспорта, оборудования и прав требования они "
            "не применяются. Для смешанных и неизвестных категорий применимость "
            "остаётся неизвестной. Цена, регион, статус и ссылка обязательны "
            "для всех текущих лотов: в схеме нет проверяемого признака процедуры "
            "без цены, поэтому автоматически исключать цену из расчёта нельзя."
        ),
    }
