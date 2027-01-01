"""Prevent a singular automatic pin for a native-proven RAD building bundle."""
from __future__ import annotations

import re
from typing import Any

from bankrotai.regions import normalize_region_code
from bankrotai.services.cadastral_bundle_audit import extract_mentions
from bankrotai.services.geo_bundle_review import numbers

_COMPLEX = re.compile(
    r"^\s*(?:лот\s*№?\s*\d+\s*[:.)-]?\s*)?"
    r"(?:имущественн\w+\s+комплекс|комплекс\s+объект\w+\s+недвижим\w*)\b",
    re.I,
)
_PRIMARY_OBJECT_LABEL = re.compile(
    r"^\s*(?:\d{1,3}[.)]\s*|[-–—]\s*)?"
    r"(?:земельн\w+\s+участ\w+|нежил\w+\s+здани\w+|жил\w+\s+дом\w*|здани\w+"
    r"|сооружени\w+|нежил\w+\s+помещени\w+|квартир\w+)\b",
    re.I,
)
# The general clause parser intentionally reads roles before the KN, because
# legal restrictions after a number need not change the asset's role. Explicit
# exclusions are different: even after the KN, do not count that object.
_EXPLICIT_NOT_OFFERED = re.compile(
    r"\b(?:не\s+вход\w*\s+в\s+состав|исключ\w*\s+из\s+состава"
    r"|не\s+явля\w*\s+предметом\s+(?:торг\w*|продаж\w*|лота|аукцион\w*)"
    r"|не\s+(?:подлеж\w*\s+продаж\w*|прода(?:ется|ётся|ются)|переда(?:ется|ётся|ются))"
    r"|привед[её]н\w*\s+справочно|в\s+справочных\s+целях)\b",
    re.I,
)
_REASON = "rad_compound_publication_point_mismatch"


def explicit_complex_buildings(title: str | None, description: str | None) -> frozenset[str]:
    """Require a complex subject and individually labelled sold buildings.

    A raw number count, neighboring or encumbrance clause, unsplit list, or a
    repeated mention of the same object is not proof of several assets.
    """
    if not isinstance(title, str) or not isinstance(description, str):
        return frozenset()
    if (
        len(title) > 32000 or len(description) > 32000
        or not _COMPLEX.search(title) or not _COMPLEX.search(description)
    ):
        return frozenset()
    groups: dict[str, list] = {}
    for mention in extract_mentions(description):
        if mention.cadastral_number:
            groups.setdefault(mention.cadastral_number, []).append(mention)
    return frozenset(
        number for number, mentions in groups.items()
        if all(
            mention.role == "asset" and mention.kind == "building" and not mention.reason
            and _PRIMARY_OBJECT_LABEL.search(mention.fragment)
            and not _EXPLICIT_NOT_OFFERED.search(mention.fragment)
            for mention in mentions
        )
    )


def verified_rad_compound_geo_reason(lot: Any, source: Any, result: Any) -> str | None:
    """Reject only the demonstrated exact native RAD compound grammar.

    The caller already loaded the current exact native SourceLot for normal
    GEO persistence; this predicate makes no independent DB/provider calls.
    Do not repair a stored scalar or choose a building as the whole lot.
    """
    if (
        result is None or getattr(result, "source", None) == "manual"
        or source is None or getattr(lot, "source_system", None) != "lot-online.ru"
        or getattr(source, "source_system", None) != "lot-online.ru"
        or getattr(source, "processed_lot_id", None) != getattr(lot, "id", None)
        or getattr(lot, "id", None) is None
    ):
        return None
    external = getattr(lot, "external_id", None)
    if (
        not isinstance(external, str) or not re.fullmatch(r"lot-online:\d+", external)
        or getattr(source, "external_id", None) != external
        or getattr(lot, "auction_status", None) not in {"active", "scheduled"}
        or getattr(lot, "is_archived", True) or getattr(lot, "duplicate_of_id", None) is not None
        or getattr(source, "is_active", False) is not True or getattr(source, "is_archived", True)
    ):
        return None
    raw = getattr(source, "raw_data", None)
    if (
        not isinstance(raw, dict) or raw.get("detail_identity_verified") is not True
        or raw.get("detail_external_id") not in (None, external)
        or raw.get("source_sale_eligibility") is False
    ):
        return None
    title, description = getattr(source, "title", None), getattr(source, "description", None)
    if title != getattr(lot, "title", None) or description != getattr(lot, "description", None):
        return None
    buildings = explicit_complex_buildings(title, description)
    if len(buildings) < 2:
        return None
    # Retained source identity must be the same native product, not a mirror.
    from bankrotai.services.map_auction_dates import _lot_online_url_matches

    if not any(_lot_online_url_matches(url, external) for url in (
        getattr(source, "source_url", None), getattr(source, "lot_url", None), raw.get("url"),
    )):
        return None
    source_region = normalize_region_code(getattr(source, "region_code", None))
    projected_region = normalize_region_code(getattr(lot, "region_code", None))
    if (
        not source_region or source_region != projected_region
        or getattr(lot, "cadastral_number", None) != getattr(source, "cadastral_number", None)
        or numbers(getattr(lot, "cadastral_numbers", None)) != numbers(raw.get("cadastral_numbers"))
    ):
        return None
    return _REASON