"""Stored-publication signals for finding cases similar to user reports.

The caller should report these as review candidates, not source facts. Nothing
here retrieves an ETP, changes a card or publishes a new map dataset.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from bankrotai.services.geo_cadastral_properties import CADASTRAL_RE
from bankrotai.services.map_view import extract_map_image_urls
from bankrotai.services.source_auction_facts import (
    AUCTION_DATE_FIELDS, auction_timing_kind, source_auction_date, trusted_preview_raw,
)

_DATE_LABEL = re.compile(r"^\s*(?:дата|срок)\s+(?:окончания|начала|проведения|подведения)\b", re.I)
_NON_ADDRESS = re.compile(
    r"\b(?:зарегистрирован[ыо]?\s+(?:лица|граждан[еин]|[0-9])|"
    r"в\s+залоге\s+у|залогодержатель\s*:|обременение\s*:|"
    r"собственник\s*:|контактный\s+телефон\s*:)",
    re.I,
)
_NO_SEPARATE_AUCTION = frozenset({"public_offer", "minimum_price", "sealed_bids", "notice", "competition", "own_price"})
_GIS_NATIVE = re.compile(r"[0-9]{20}_[1-9][0-9]{0,5}")


def bidexpert_gis_candidate(source: dict) -> str | None:
    """Use the card's explicit link, not similarity of price, address or CAD."""
    raw = source.get("raw_data")
    if (source.get("source_system") != "bidexpert.ru" or not isinstance(raw, dict)
            or raw.get("source") != "bidexpert_detail_html"
            or raw.get("detail_enrichment_status") != "success"):
        return None
    native_id = raw.get("geo_gis_lot_id")
    if isinstance(native_id, str) and _GIS_NATIVE.fullmatch(native_id):
        return f"torgi_gov:{native_id}"
    return None


def publication_review_signals(values: dict) -> tuple[str, ...]:
    source = SimpleNamespace(**values)
    signals: list[str] = []
    address = values.get("address")
    if isinstance(address, str) and (_DATE_LABEL.search(address) or _NON_ADDRESS.search(address)):
        signals.append("address_contains_non_address_text_candidate")
    cadastre = values.get("cadastral_number")
    if isinstance(cadastre, str) and cadastre.strip() and not CADASTRAL_RE.fullmatch(re.sub(r"\s+", "", cadastre)):
        signals.append("scalar_cadastre_format_invalid")
    try:
        kind = auction_timing_kind(source)
        dates = {name: source_auction_date(source, name) for name in AUCTION_DATE_FIELDS}
        if any(values.get(name) is not None and dates[name] is None for name in AUCTION_DATE_FIELDS):
            signals.append("stored_timing_not_publication_verified")
        deadline, auction = dates["application_deadline"], dates["auction_at"]
        if deadline is None and kind in _NO_SEPARATE_AUCTION | {"auction"}:
            signals.append("applicable_deadline_not_verified")
        if auction is None and kind == "auction":
            signals.append("applicable_auction_time_not_verified")
        if kind == "auction" and auction is not None and deadline is not None and auction < deadline:
            signals.append("auction_precedes_deadline_candidate")
    except (TypeError, ValueError, AttributeError):
        signals.append("malformed_timing_evidence")
    try:
        if not extract_map_image_urls(trusted_preview_raw(source)):
            # No preview in our projection is NOT proof the ETP has a photo.
            signals.append("no_trusted_preview_stored")
    except ValueError:
        signals.append("malformed_preview_evidence")
    return tuple(signals)
