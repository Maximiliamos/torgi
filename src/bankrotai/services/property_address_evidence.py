"""Property-scoped address evidence shared by ETP detail adapters and geocoding.

Only the title and the specific asset's description are eligible inputs.
Whole-page "Address" labels may belong to the seller or trading venue.
This module does not fetch anything or change database records.
"""
from __future__ import annotations

import re

from bankrotai.extractors import extract_address
from bankrotai.regions import region_code_from_cadastral_number, region_code_from_text


_STREET = re.compile(
    r"\b(?:ул\.?|улица|пр-?кт|пр-т|проспект|шоссе|пер\.?|переулок|"
    r"проезд|наб\.?|набережная|площадь|бульвар|б-р|тракт)\b",
    re.IGNORECASE,
)
_HOUSE = re.compile(
    r"\b(?:д\.|дом|вл\.|владение)\s*[№#]?\s*\d",
    re.IGNORECASE,
)
_UNIT = re.compile(
    r"\b(?:кв\.|квартира|пом\.|помещение|офис|м\s*/\s*м)\s*\d",
    re.IGNORECASE,
)
_LOCALITY = re.compile(
    r"\b(?:г\.|город|д\.|деревня|с\.|село|п\.|поселок|посёлок)\s*\S",
    re.IGNORECASE,
)
_LEGAL_TAIL = re.compile(
    r"\.\s+(?:В\s+залоге\b|Находится\s+в\s+(?:совместной|долевой)\s+"
    r"собственности\b|Обременения\s*:)",
    re.IGNORECASE,
)


def _clean_address(value: str) -> str:
    value = _LEGAL_TAIL.split(value, maxsplit=1)[0]
    # A composite lot may append another asset as a list entry immediately
    # after the street and house; its description is not a location component.
    value = re.split(
        r";\s*[-–—•]\s*(?=(?:земельный\s+участок|(?:нежилое|жилое)\s+"
        r"(?:здание|помещение)|квартира|жилой\s+дом)\b)",
        value, maxsplit=1, flags=re.IGNORECASE,
    )[0]
    value = re.split(
        r"[,;.\s]+(?=(?:объект\s+может\s+быть\s+приобрет[её]н|"
        r"принадлежащ\w*\s|залог\s+у\s|ограничения\s+прав\s+на\s|"
        r"организатор\s+торгов\s|вид\s+права\s*[–—:-])\b)",
        value, maxsplit=1, flags=re.IGNORECASE,
    )[0]
    # Official M-ETS descriptions append property classification and cadastre
    # after the address, often separated by commas rather than full stops.
    # These are attributes of the asset, not part of its geocoding address.
    value = re.split(
        r"[,;.]\s*(?=(?:категория\s+земель|кадастров(?:ый|ые)\s+номер(?:а)?|"
        r"вид\s+разреш[её]нного\s+использования)\s*:)",
        value, maxsplit=1, flags=re.IGNORECASE,
    )[0]
    value = re.split(
        r"\.\s+(?=(?:Площадь|Общая\s+площадь|Начальная\s+цена|"
        r"Назначение|Категория|Обременения)\b)",
        value, maxsplit=1, flags=re.IGNORECASE,
    )[0]
    return " ".join(value.split()).strip(" ,.;:-")[:350]


def _extract_property_scoped_address(text: str) -> str | None:
    """Extract address phrases that are safe only inside an asset description."""
    clean = " ".join(text.split())
    # Cadastral/land descriptions often use this exact Rosreestr-style phrase.
    # It is unsafe as a whole-page rule because a generic postal address may
    # belong to the debtor/organizer, but title/description here are already
    # scoped to the sold property.
    landmark = re.search(
        r"\bпочтовый\s+адрес\s+ориентира\s*:\s*(.+?)"
        r"(?=\s+(?:Площадь|Кадастров(?:ый|ые)\s+номер|Категория)\s*:|$)",
        clean,
        re.IGNORECASE,
    )
    if landmark:
        value = _clean_address(landmark.group(1))
        if value:
            return value
    # Explicit native asset-address labels can precede regional fields that
    # the generic extractor misses when the label contains a second word.
    original = extract_address(clean)
    if original:
        return original
    clean = re.sub(r"\bадрес\s+имущества\s*:", "адрес:", clean, flags=re.I)
    return extract_address(clean)


def property_address_precision(value: str | None) -> int:
    """A conservative evidence score; not a geocoder confidence value."""
    if not value:
        return 0
    street = bool(_STREET.search(value))
    house = bool(_HOUSE.search(value))
    region = bool(region_code_from_text(value))
    locality = bool(_LOCALITY.search(value))
    unit = bool(_UNIT.search(value))
    return 4 * (street and house) + 2 * street + 2 * house + region + locality + unit


def _asset_address_candidates(
    title: str | None, description: str | None, cadastral_number: str | None,
) -> list[tuple[int, str]]:
    cad_region = region_code_from_cadastral_number(cadastral_number)
    candidates: list[tuple[int, str]] = []
    for text in (title, description):
        if not text:
            continue
        address = _extract_property_scoped_address(text)
        if not address:
            continue
        address = _clean_address(address)
        detected = region_code_from_text(address)
        if cad_region and detected and detected != cad_region:
            continue
        candidates.append((property_address_precision(address), address))
    return candidates


def _numbered_street_claim(value: str) -> tuple[str, str, str, str, str] | None:
    from bankrotai.services.geo_feature_precision import (
        expected_locality_name, explicit_municipal_district, property_number,
        property_street,
    )
    # Only compare explicit street/building assertions; never promote an
    # unlabelled numeric token or an address belonging to a different role.
    if not _HOUSE.search(value):
        return None
    street = property_street(value)
    number = property_number(value)
    if not street or not number:
        return None
    unit_parts = re.findall(
        r"(?<!\w)(кв\.?|квартира|пом\.?|помещение|комната|офис|лит\.?|литера)"
        r"\s*[№#]?\s*([0-9]+[а-яa-z]?|[а-яa-z])(?=\s|[,;]|$)",
        value.casefold(), re.I,
    )
    unit_names = {"кв": "квартира", "пом": "помещение", "лит": "литера"}
    units = "|".join(sorted(
        unit_names.get(kind.strip("."), kind) + "=" + identifier
        for kind, identifier in unit_parts
    ))
    return (
        " ".join(street), number, expected_locality_name(value),
        explicit_municipal_district(value), units,
    )


def _conflicting_candidates(candidates: list[tuple[int, str]]) -> bool:
    claims = [claim for _, addr in candidates if (claim := _numbered_street_claim(addr))]
    if len(claims) != 2:
        return False
    left, right = claims
    # House suffixes (slash, corpus, building, letters) are part of identity.
    # Missing locality/district/unit is not evidence of a different value;
    # two conflicting explicit values are. Distinct explicit unit types are
    # not collapsed into the same address.
    return left[:2] != right[:2] or any(
        a and b and a != b for a, b in zip(left[2:], right[2:])
    )


def conflicting_asset_address_claims(
    *, title: str | None = None, description: str | None = None,
    cadastral_number: str | None = None,
) -> bool:
    """Detect mutually contradictory numbered street assertions."""
    return _conflicting_candidates(_asset_address_candidates(title, description, cadastral_number))


def extract_asset_property_address(
    *, title: str | None = None, description: str | None = None,
    cadastral_number: str | None = None,
) -> str | None:
    """Extract explicit asset address; refuse contradictory numbered claims."""
    candidates = _asset_address_candidates(title, description, cadastral_number)
    if not candidates or _conflicting_candidates(candidates):
        return None
    return max(candidates, key=lambda candidate: candidate[0])[1]


def prefer_evidenced_property_address(
    stored_address: str | None, *, title: str | None = None,
    description: str | None = None, cadastral_number: str | None = None,
) -> str | None:
    """Prefer a more specific per-asset address over a stale generic address.

    An explicit asset address containing street and building is authoritative
    over a conflicting generic field, unless source fields conflict. A vague
    asset address only fills a missing stored value; never downgrades it.
    """
    evidenced = extract_asset_property_address(
        title=title, description=description, cadastral_number=cadastral_number,
    )
    if not evidenced:
        return stored_address
    if not stored_address:
        return evidenced

    # A stored generic/source address from another cadastral region cannot
    # outrank property-scoped evidence merely because it contains a street and
    # house. This is a common failure mode when debtor/organizer addresses are
    # persisted into a lot. The cadastral prefix is independent identity
    # evidence, so fail away from the conflicting stored address.
    cad_region = region_code_from_cadastral_number(cadastral_number)
    stored_region = region_code_from_text(stored_address)
    evidenced_region = region_code_from_text(evidenced)
    if (
        cad_region
        and stored_region
        and stored_region != cad_region
        and (not evidenced_region or evidenced_region == cad_region)
    ):
        return evidenced

    if property_address_precision(evidenced) >= 8:
        return evidenced
    return stored_address
