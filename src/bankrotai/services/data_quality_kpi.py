"""Applicability-aware, read-only data-quality KPIs for current auction lots."""
from __future__ import annotations

import ipaddress
import re
from decimal import Decimal
from typing import Any, TypedDict
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.db import ProcessedLot
from bankrotai.regions import normalize_region_code
from bankrotai.services.geo_cadastral_properties import CADASTRAL_RE
from bankrotai.services.map_payload import ENDED_STATUSES


POLICY_VERSION = "2026-12-11.1"

# These are the categories emitted by services.asset_category.classify_category
# and connectors.etp_sources.asset_classification.classify_etp_category.
_PROPERTY_CATEGORIES = frozenset(
    {
        "apartment",
        "living",
        "commercial_room",
        "commercial_building",
        "commercial_building_with_land",
        "house",
        "land",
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
        "movable",
        "movable_property",
        "transport",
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
_VALID_STATUSES = ENDED_STATUSES | frozenset({"active", "scheduled", "paused"})
_ADDRESS_PLACEHOLDERS = frozenset(
    {
        "-", "—", "0", "нет", "нет адреса", "адрес отсутствует",
        "адрес не указан", "не указан", "не указана", "не указано",
        "неизвестно", "отсутствует", "unknown", "n/a", "na", "null", "none",
    }
)


class FieldCounts(TypedDict):
    applicable_fields: int
    present: int
    applicable_missing: int
    not_applicable: int
    unknown_applicability: int
    invalid: int
    invalid_values: int
    partial_invalid: int


class FieldSummary(FieldCounts):
    label_ru: str
    completeness_percent: float | None
    defect_percent: float | None


class QualityTotals(TypedDict):
    applicable_fields: int
    present: int
    applicable_missing: int
    not_applicable: int
    unknown_applicability: int
    invalid: int
    invalid_values: int
    partial_invalid: int
    completeness_percent: float | None
    defect_percent: float | None


def _normalize_category(value: Any) -> str:
    return str(value or "").strip().casefold().replace("ё", "е")


def field_applicability(
    category: Any,
    property_type: Any,
    field: str,
) -> bool | None:
    """Return True (required), False (not applicable), or None (unknown)."""
    if field not in _FIELD_LABELS_RU:
        raise ValueError(f"Unsupported quality field: {field}")

    if field not in {"address", "cadastre"}:
        return True

    category_key = _normalize_category(category)
    has_property_type = bool(str(property_type or "").strip())

    if category_key in _PROPERTY_CATEGORIES:
        return True
    if category_key in _MOVABLE_OR_RIGHT_CATEGORIES:
        # Conflicting property evidence is surfaced as unknown, not hidden.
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


def _has_text(value: Any) -> bool:
    return value is not None and bool(str(value).strip())


def _address_state(value: Any) -> tuple[str, int]:
    if not _has_text(value):
        return "missing", 0
    normalized = re.sub(r"\s+", " ", str(value)).strip().casefold().replace("ё", "е")
    if (
        normalized in _ADDRESS_PLACEHOLDERS
        or normalized in {"адрес: не указан", "адрес: отсутствует", "не указан адрес"}
        or normalized.startswith(("http://", "https://", "www."))
        or not re.search(r"[a-zа-яё]", normalized)
        or re.fullmatch(r"[a-z0-9.-]+\\.[a-z]{2,}(?:/.*)?", normalized)
    ):
        return "invalid", 1
    return "present", 0


def _cadastre_state(single: Any, multiple: Any) -> tuple[str, int, int]:
    raw_values: list[str] = []
    if _has_text(single):
        raw_values.append(str(single))
    if isinstance(multiple, list):
        raw_values.extend(str(value) for value in multiple if _has_text(value))

    # The same number may be mirrored in the scalar and list columns.
    normalized_values = list(dict.fromkeys(re.sub(r"\s+", "", value) for value in raw_values))
    if not normalized_values:
        return "missing", 0, 0

    valid_count = sum(1 for value in normalized_values if CADASTRAL_RE.fullmatch(value))
    invalid_count = len(normalized_values) - valid_count
    if valid_count:
        return "present", invalid_count, 1 if invalid_count else 0
    return "invalid", invalid_count, 0


def _valid_price(value: Any) -> bool:
    if value is None:
        return False
    try:
        number = Decimal(str(value))
        return number.is_finite() and number > 0
    except (ArithmeticError, TypeError, ValueError):
        return False


def _price_state(start_price: Any, current_price: Any) -> tuple[str, int, int]:
    raw_values = [value for value in (start_price, current_price) if value is not None]
    if not raw_values:
        return "missing", 0, 0

    valid_count = sum(1 for value in raw_values if _valid_price(value))
    invalid_count = len(raw_values) - valid_count
    if valid_count:
        return "present", invalid_count, 1 if invalid_count else 0
    return "invalid", invalid_count, 0


def _status_state(value: Any) -> tuple[str, int]:
    if not _has_text(value):
        return "missing", 0
    normalized = str(value).strip().casefold()
    if normalized in _VALID_STATUSES:
        return "present", 0
    return "invalid", 1


def _region_state(value: Any) -> tuple[str, int]:
    if not _has_text(value):
        return "missing", 0
    if normalize_region_code(str(value)) is not None:
        return "present", 0
    return "invalid", 1


def _valid_http_url(value: Any) -> bool:
    if not _has_text(value):
        return False
    candidate = str(value).strip()
    if re.search(r"\s", candidate):
        return False
    try:
        parsed = urlsplit(candidate)
        # Accessing .port also validates malformed port syntax.
        _ = parsed.port
    except ValueError:
        return False
    hostname = parsed.hostname
    if not hostname or not parsed.netloc:
        return False
    try:
        ascii_hostname = hostname.encode("idna").decode("ascii").casefold()
    except UnicodeError:
        return False
    try:
        ipaddress.ip_address(ascii_hostname)
    except ValueError:
        labels = ascii_hostname.rstrip(".").split(".")
        if not labels or any(
            not label
            or len(label) > 63
            or re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) is None
            for label in labels
        ):
            return False
    return parsed.scheme.casefold() in {"http", "https"}


def _url_state(lot_url: Any, source_url: Any) -> tuple[str, int, int]:
    raw_values = [value for value in (lot_url, source_url) if _has_text(value)]
    if not raw_values:
        return "missing", 0, 0

    valid_count = sum(1 for value in raw_values if _valid_http_url(value))
    invalid_count = len(raw_values) - valid_count
    if valid_count:
        return "present", invalid_count, 1 if invalid_count else 0
    return "invalid", invalid_count, 0


def _empty_counts() -> FieldCounts:
    return {
        "applicable_fields": 0,
        "present": 0,
        "applicable_missing": 0,
        "not_applicable": 0,
        "unknown_applicability": 0,
        "invalid": 0,
        "invalid_values": 0,
        "partial_invalid": 0,
    }


def current_data_quality_kpi(session: Session) -> dict[str, Any]:
    """Aggregate current-lot quality with bounded-memory row streaming."""
    live = (
        ProcessedLot.duplicate_of_id.is_(None)
        & ProcessedLot.is_archived.is_(False)
        & (
            ProcessedLot.auction_status.is_(None)
            | ProcessedLot.auction_status.notin_(tuple(ENDED_STATUSES))
        )
    )
    statement = (
        select(
            ProcessedLot.category,
            ProcessedLot.property_type,
            ProcessedLot.address,
            ProcessedLot.cadastral_number,
            ProcessedLot.cadastral_numbers,
            ProcessedLot.start_price,
            ProcessedLot.current_price,
            ProcessedLot.auction_status,
            ProcessedLot.region_code,
            ProcessedLot.lot_url,
            ProcessedLot.source_url,
        )
        .select_from(ProcessedLot)
        .where(live)
    )

    counts: dict[str, FieldCounts] = {
        field: _empty_counts() for field in _FIELD_LABELS_RU
    }
    legacy_counts = {
        "missing_address": 0,
        "missing_cadastre": 0,
        "missing_price": 0,
        "unknown_status": 0,
        "missing_region": 0,
        "missing_url": 0,
        "non_positive_price": 0,
    }
    population = 0

    rows = session.execute(statement).mappings().yield_per(1000)
    for row in rows:
        population += 1
        category = row["category"]
        property_type = row["property_type"]

        states: dict[str, tuple[str, int, int]] = {}
        address_state, address_invalid_values = _address_state(row["address"])
        cadastre_state, cadastre_invalid_values, cadastre_partial = _cadastre_state(
            row["cadastral_number"],
            row["cadastral_numbers"],
        )
        price_state, price_invalid_values, price_partial = _price_state(
            row["start_price"],
            row["current_price"],
        )
        status_state, status_invalid_values = _status_state(row["auction_status"])
        region_state, region_invalid_values = _region_state(row["region_code"])
        url_state, url_invalid_values, url_partial = _url_state(
            row["lot_url"],
            row["source_url"],
        )
        states["address"] = (address_state, address_invalid_values, 0)
        states["cadastre"] = (cadastre_state, cadastre_invalid_values, cadastre_partial)
        states["price"] = (price_state, price_invalid_values, price_partial)
        states["status"] = (status_state, status_invalid_values, 0)
        states["region"] = (region_state, region_invalid_values, 0)
        states["url"] = (url_state, url_invalid_values, url_partial)

        for field in _FIELD_LABELS_RU:
            applicable = field_applicability(category, property_type, field)
            target = counts[field]
            if applicable is False:
                target["not_applicable"] += 1
                continue
            if applicable is None:
                target["unknown_applicability"] += 1
                continue

            target["applicable_fields"] += 1
            state, invalid_values, partial_invalid = states[field]
            target["invalid_values"] += invalid_values
            target["partial_invalid"] += partial_invalid
            if state == "present":
                target["present"] += 1
            elif state == "missing":
                target["applicable_missing"] += 1
            else:
                target["invalid"] += 1

        # Preserve the legacy API's original per-lot counters and denominator.
        if not _has_text(row["address"]):
            legacy_counts["missing_address"] += 1
        if not _has_text(row["cadastral_number"]):
            legacy_counts["missing_cadastre"] += 1
        if row["start_price"] is None and row["current_price"] is None:
            legacy_counts["missing_price"] += 1
        if row["auction_status"] is None or row["auction_status"] == "unknown":
            legacy_counts["unknown_status"] += 1
        if not _has_text(row["region_code"]):
            legacy_counts["missing_region"] += 1
        if not _has_text(row["lot_url"]) and not _has_text(row["source_url"]):
            legacy_counts["missing_url"] += 1
        if any(
            value is not None and not _valid_price(value)
            for value in (row["start_price"], row["current_price"])
        ):
            legacy_counts["non_positive_price"] += 1

    fields: dict[str, FieldSummary] = {}
    for field, label in _FIELD_LABELS_RU.items():
        item = counts[field]
        denominator = item["applicable_fields"]
        defect_count = (
            item["applicable_missing"] + item["invalid"]
        )
        fields[field] = {
            "label_ru": label,
            "applicable_fields": item["applicable_fields"],
            "present": item["present"],
            "applicable_missing": item["applicable_missing"],
            "not_applicable": item["not_applicable"],
            "unknown_applicability": item["unknown_applicability"],
            "invalid": item["invalid"],
            "invalid_values": item["invalid_values"],
            "partial_invalid": item["partial_invalid"],
            "completeness_percent": _percent(item["present"], denominator),
            "defect_percent": _percent(defect_count, denominator),
        }

    totals: QualityTotals = {
        "applicable_fields": sum(item["applicable_fields"] for item in counts.values()),
        "present": sum(item["present"] for item in counts.values()),
        "applicable_missing": sum(item["applicable_missing"] for item in counts.values()),
        "not_applicable": sum(item["not_applicable"] for item in counts.values()),
        "unknown_applicability": sum(item["unknown_applicability"] for item in counts.values()),
        "invalid": sum(item["invalid"] for item in counts.values()),
        "invalid_values": sum(item["invalid_values"] for item in counts.values()),
        "partial_invalid": sum(item["partial_invalid"] for item in counts.values()),
        "completeness_percent": None,
        "defect_percent": None,
    }
    total_defects = (
        totals["applicable_missing"] + totals["invalid"]
    )
    totals["completeness_percent"] = _percent(
        totals["present"],
        totals["applicable_fields"],
    )
    totals["defect_percent"] = _percent(total_defects, totals["applicable_fields"])

    legacy_percentages = {
        key: round(value / population * 100.0, 1) if population else 0.0
        for key, value in legacy_counts.items()
    }

    return {
        "population": population,
        "current_population": population,
        "policy_version": POLICY_VERSION,
        "fields": fields,
        "totals": totals,
        "completeness_percent": totals["completeness_percent"],
        "defect_percent": totals["defect_percent"],
        **legacy_counts,
        "percentages": legacy_percentages,
        "policy_description_ru": (
            "Полнота считается как доля лотов с валидным значением среди применимых "
            "полей. Адрес и кадастровый номер обязательны для известных категорий "
            "недвижимости; для транспорта, оборудования и прав требования они не "
            "применяются. Для смешанных и неизвестных категорий применимость "
            "показывается отдельно. Цена считается заполненной, если хотя бы одна "
            "из start_price/current_price положительна; ошибочное второе значение "
            "учитывается отдельно и не обнуляет корректную цену. Некорректные "
            "значения URL, кадастрового номера, региона, адреса и статуса учитываются "
            "как Invalid только при отсутствии корректной альтернативы; иначе фиксируются как partial_invalid. Цена, регион, статус и ссылка обязательны для всех текущих "
            "лотов: схема не содержит подтверждённого признака процедуры без цены."
        ),
    }
