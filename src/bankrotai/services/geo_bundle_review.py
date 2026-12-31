"""Read-only review plan for exact compound cadastral publications.

A retained cadastral array proves identity candidates, never an asset boundary.
No provider, queue, coordinate, or database writes occur here.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from sqlalchemy import select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.regions import normalize_region_code, region_code_from_cadastral_number

_PAUSED = {"tbankrot", "tbankrot.ru", "fedresurs", "fedresurs.ru"}
_KIND = re.compile(r"\b(квартир\w*|помещен\w*|земельн\w*\s+участ\w*|здани\w*|жилой дом)\b", re.I)
_UNSAFE = re.compile(r"дол[яиюе]|долов|долев|сосед|смеж|ориентир|обременен|сервитут|организатор|должник|ознакомлен|контакт|залог", re.I)


def numbers(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {number for item in value if isinstance(item, str)
            for number in extract_cadastral_numbers(item)
            if re.sub(r"\s+", "", item) == number}


def review_candidates(*, processed: list[str], retained: list[str] | None,
                      region: str | None, description: str | None) -> dict[str, Any]:
    """Suggest per-number evidence review; never report a verified asset or point."""
    expected, stored = numbers(processed), numbers(retained)
    if len(expected) < 2:
        raise ValueError("Expected multiple distinct cadastral identities")
    # Exact role wording is a candidate, not a verified binding. Mixed clauses,
    # contradictory references and shares remain ambiguous.
    mentions: dict[str, list[bool]] = {}
    for fragment in re.split(r"[;\r\n]+", description or ""):
        found = extract_cadastral_numbers(fragment)
        for number in found:
            safe = len(found) == 1 and bool(_KIND.search(fragment)) and not _UNSAFE.search(fragment)
            mentions.setdefault(number, []).append(safe)
    region_code = normalize_region_code(region)
    items = []
    for number in sorted(expected):
        detected = region_code_from_cadastral_number(number)
        if region_code and detected and region_code != detected:
            state = "region_conflict"
        elif retained is None:
            state = "source_array_unavailable"
        elif stored != expected:
            state = "source_projection_set_mismatch"
        elif number in mentions and all(mentions[number]):
            state = "role_candidate_needs_independent_geometry"
        elif number in mentions:
            state = "ambiguous_role"
        else:
            state = "retained_array_only"
        items.append({"number_sha256": hashlib.sha256(number.encode()).hexdigest(), "state": state})
    return {"number_links": len(expected), "retained_links": len(expected & stored),
            "unmatched_retained_links": len(stored - expected), "items": items,
            "verified_geometry": 0, "queue_tasks_created": 0}


def review_selected_bundle_lots(session: Any, lot_ids: list[int]) -> list[dict[str, Any]]:
    """Read exactly selected active publications; fail closed on source identity drift."""
    if not lot_ids or len(lot_ids) > 100 or len(set(lot_ids)) != len(lot_ids) or min(lot_ids) < 1:
        raise ValueError("Expected 1..100 distinct projection IDs")
    result = []
    for lot_id in sorted(lot_ids):
        row = session.get(ProcessedLot, lot_id)
        if (row is None or not row.source_system or not row.external_id or row.source_system in _PAUSED or row.is_archived
                or row.auction_status not in {"active", "scheduled"} or row.duplicate_of_id
                or row.address or row.cadastral_number
                or row.current_geo_lat is not None or row.current_geo_lon is not None
                or len(numbers(row.cadastral_numbers)) < 2):
            result.append({"lot_id": lot_id, "status": "not_current_bundle_only"})
            continue
        sources = list(session.scalars(select(SourceLot).where(
            SourceLot.processed_lot_id == lot_id,
            SourceLot.source_system == row.source_system,
            SourceLot.external_id == row.external_id,
        )))
        if len(sources) != 1 or not sources[0].is_active or sources[0].is_archived:
            result.append({"lot_id": lot_id, "status": "source_identity_unverified"})
            continue
        source = sources[0]
        if source.address or source.cadastral_number:
            result.append({"lot_id": lot_id, "status": "source_input_changed"})
            continue
        if (source.region_code and row.region_code
                and normalize_region_code(source.region_code) != normalize_region_code(row.region_code)):
            result.append({"lot_id": lot_id, "status": "source_projection_region_mismatch"})
            continue
        raw = source.raw_data if isinstance(source.raw_data, dict) else {}
        value = raw.get("cadastral_numbers")
        result.append({"lot_id": lot_id, "status": "review_only",
                       **review_candidates(processed=row.cadastral_numbers,
                                           retained=value if isinstance(value, list) else None,
                                           region=source.region_code or row.region_code,
                                           description=source.description)})
    return result
