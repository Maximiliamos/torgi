"""Narrow, source-specific predicates for evidenced primary asset subjects."""
from dataclasses import replace
import re

from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.regions import region_code_from_cadastral_number, region_code_from_text

_MEDICAL = re.compile(
    r"(?:автоматический\s+иммунохемилюминесцентный\s+анализатор\s+[a-z0-9-]+"
    r"|автозагрузчик\s+[a-z0-9-]+\s+для\s+объединения\s+автоматических\s+"
    r"гематологических\s+анализаторов\s+[a-z0-9-]+)"
    r"(?:\s*\(sn\s*:\s*[a-z0-9. /_-]+\))?\s*[.,;]?", re.I,
)
_LOCATION = re.compile(r"\s*местонахождение\s*:", re.I)
_LOCATION_TAIL = re.compile(
    r"г\.\s*[а-яё-]+,\s*ул\.\s*[а-яё -]+,\s*дом\s+\d+[а-яё]?"
    r"(?:,\s*стр\.\s*\d+[а-яё]?)?\s*[.]?", re.I,
)
_PROPERTY = re.compile(
    r"\b(?:недвижим\w*|земельн\w*|участ(?:ок|ка|ки|ков)|здани\w*|"
    r"помещени\w*|квартир\w*|гараж\w*|сооружени\w*|кадастров\w*|"
    r"жил\w*\s+дом|домовлад\w*|машино[- ]?мест\w*|склад\w*|цех\w*)\b"
    r"|\bдом\b(?!\s+\d)", re.I,
)
_APARTMENT_CADASTRE = re.compile(
    r"^\s*(?:жилое\s+помещение\s*\((?:одно|двух|тр[её]х|четыр[её]х)комнатная\s+квартира\)"
    r"|квартира)\s+с\s+кадастровым\s+номером\s+"
    r"(?P<number>\d{2}\s*:\s*\d{2}\s*:\s*\d{6,7}\s*:\s*\d{1,10})(?![\d:])",
    re.I,
)
_ADDITIONAL_PROPERTY = re.compile(
    r"\b(?:земельн\w*|гараж\w*|здани\w*|сооружени\w*|машино[- ]?мест\w*"
    r"|(?:и|также|вместе\s+с)\s+(?:жил\w*\s+дом|нежил\w*\s+помещени\w*|квартир\w*))\b",
    re.I,
)
_SYSTEM_ID = re.compile(r"sistematorg\.com:(\d+):(\d+)")


def medical_equipment_subject(
    title: str | None, description: str | None = None, *, cadastral_numbers: object = None,
) -> bool:
    """Recognize the two exact medical equipment title grammars, not a location."""
    if cadastral_numbers:
        return False
    parts = _LOCATION.split(title or "", maxsplit=1)
    if len(parts) == 2 and not _LOCATION_TAIL.fullmatch(parts[1].strip()):
        return False
    primary = parts[0].strip()
    evidence = f"{title or ''} {description or ''}"
    return bool(_MEDICAL.fullmatch(primary) and not _PROPERTY.search(evidence)
                and not extract_cadastral_numbers(evidence))


def torgi_russia_medical_equipment(lot: object) -> bool:
    raw = getattr(lot, "raw_data", None) or {}
    if not isinstance(raw, dict):
        return False
    return (
        getattr(lot, "source_system", None) == "torgi-russia.ru"
        and bool(re.fullmatch(r"torgi-russia:\d+", str(getattr(lot, "external_id", ""))))
        and medical_equipment_subject(
            getattr(lot, "title", None), getattr(lot, "description", None),
            cadastral_numbers=(getattr(lot, "cadastral_number", None)
                               or getattr(lot, "cadastral_numbers", None)
                               or raw.get("cadastral_numbers")),
        )
    )


def primary_apartment_cadastre(lot: object) -> str | None:
    """Read a cadastral identity explicitly bound to the offered primary apartment."""
    if (getattr(lot, "source_system", None) != "sistematorg.com"
            or not _SYSTEM_ID.fullmatch(str(getattr(lot, "external_id", "")))):
        return None
    match = _APARTMENT_CADASTRE.match(getattr(lot, "title", None) or "")
    return re.sub(r"\s+", "", match["number"]) if match else None


def primary_apartment_claim_agrees(lot: object, number: str) -> bool:
    text = f"{getattr(lot, 'title', '')} {getattr(lot, 'description', '')}"
    return (primary_apartment_cadastre(lot) == number
            and set(extract_cadastral_numbers(text)) == {number}
            and not _ADDITIONAL_PROPERTY.search(text))


def normalize_exact_apartment_detail(detail: NormalizedLot) -> NormalizedLot:
    """Only exact individual native detail may fill a missing primary cadastre."""
    number = primary_apartment_cadastre(detail)
    match = _SYSTEM_ID.fullmatch(detail.external_id)
    raw = detail.raw_data
    if (not number or not match or detail.detail_level != "detail"
            or raw.get("individual_lot_identity_verified") is not True
            or raw.get("per_lot_detail_verified") is not True
            or raw.get("is_property_lot") is not True
            or str(raw.get("trade_id")) != match[1] or str(raw.get("lot_id")) != match[2]):
        return detail
    if not primary_apartment_claim_agrees(detail, number):
        return detail
    values = raw.get("cadastral_numbers") or []
    if not isinstance(values, (list, tuple)):
        return detail
    if any(str(value) != number for value in values):
        return detail
    if detail.cadastral_number and detail.cadastral_number != number:
        return detail
    region = region_code_from_cadastral_number(number)
    if not region:
        return detail
    if any(value and value != region for value in (
        region_code_from_text(detail.address), raw.get("region_code"),
        region_code_from_text(detail.region_name),
    )):
        return detail
    return replace(detail, cadastral_number=number,
                   raw_data={**raw, "cadastral_numbers": [number], "region_code": region,
                             "primary_apartment_cadastre_verified": number})


def unsafe_asset_geo_reason(lot: object, result: object = None) -> str | None:
    """Preclude automatic location saves when the object itself is not proven."""
    if torgi_russia_medical_equipment(lot):
        return "source_property_mismatch"
    from bankrotai.services.exact_primary_nonproperty import (
        candidate_primary_nonproperty, verified_primary_nonproperty,
    )
    if verified_primary_nonproperty(lot):
        return "source_property_mismatch"
    if candidate_primary_nonproperty(lot):
        # A projection has no native receipt: hold GEO for review, never
        # remove the lot or claim verified exclusion from the text alone.
        return "source_primary_subject_unverified"
    number = primary_apartment_cadastre(lot)
    if number:
        numbers = set(extract_cadastral_numbers(
            f"{getattr(lot, 'title', '')} {getattr(lot, 'description', '')}"
        ))
        stored = set(getattr(lot, "cadastral_numbers", None) or [])
        cadastre = getattr(lot, "cadastral_number", None)
        if cadastre:
            stored.add(cadastre)
        if (stored != {number} or numbers != {number}
                or _ADDITIONAL_PROPERTY.search(f"{getattr(lot, 'title', '')} {getattr(lot, 'description', '')}")):
            return "source_cadastral_identity_unresolved"
        if result is not None and (
            getattr(result, "source", None) in {"photon", "nominatim", "yandex", "photon_locality"}
            or re.sub(r"\s+", "", str(getattr(result, "cadastral_number", None) or "")) != number
        ):
            return "source_cadastral_result_unverified"
    return None
