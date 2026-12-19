"""Procedure timing from the exact first-party general page, not the lot grid."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from bankrotai.connectors.etp_sources.aukcioncenter import (
    _TRADE_RE, _clean, _decode_html, _external_parts, _provider_identity, browser_url,
)
from bankrotai.domain import NormalizedLot

_TIMING_LABELS = {
    "начало предоставления заявок на участие": "application_start_at",
    "окончание предоставления заявок на участие": "application_deadline",
    "начало подачи предложений о цене имущества": "auction_at",
}
_TYPE_LABEL = "форма проведения торгов и подачи предложений"
_CLOCK = re.compile(r"(\d{2}\.\d{2}\.\d{4})[ ,]+(?:в\s+)?(\d{1,2}:\d{2}(?::\d{2})?)", re.I)


def _clock(value: str) -> datetime | None:
    match = _CLOCK.fullmatch(value)
    if not match:
        return None
    clock = match[2]
    try:
        return datetime.strptime(f"{match[1]} {clock}", "%d.%m.%Y %H:%M:%S" if clock.count(":") == 2 else "%d.%m.%Y %H:%M")
    except ValueError:
        return None


def apply_procedure_timing(detail: NormalizedLot, html: str | bytes, *, page_url: str) -> NormalizedLot:
    """Combine exact lot and exact procedure evidence without copying result time."""
    expected = _external_parts(detail.external_id)
    raw = detail.raw_data or {}
    if (
        detail.source_system != "aukcioncenter.ru"
        or raw.get("individual_lot_section_verified") is not True
        or (raw.get("procedure_provider_id"), raw.get("lot_number")) != expected
    ):
        raise ValueError("aukcioncenter_timing_individual_identity_not_proven")
    if _provider_identity(page_url) != expected or page_url != browser_url(detail.external_id):
        raise ValueError("aukcioncenter_timing_requested_identity_mismatch")
    soup = BeautifulSoup(_decode_html(html), "html.parser")
    headings = soup.select("h1")
    trade_ids = [match[0].upper() for item in headings if (match := _TRADE_RE.search(item.get_text(" ", strip=True)))]
    referers = soup.select("input[type=hidden][name=referer][value]")
    if len(referers) != 1 or _provider_identity(urljoin(page_url, str(referers[0].get("value")))) != expected:
        raise ValueError("aukcioncenter_timing_response_identity_mismatch")
    if len(trade_ids) != 1:
        raise ValueError("aukcioncenter_timing_displayed_trade_identity_unverified")
    # The source initializes its visible lot grid against this trade. A
    # referer alone can echo request parameters even on an unrelated response.
    grid_targets = {
        (match[1], int(match[2]))
        for script in soup.select("script:not([src])")
        for match in re.finditer(
            r"(?m)^\s*changeLotsPage\(\s*(\d+)\s*,\s*1\s*,\s*(\d+)\s*\)\s*;",
            script.string or "",
        )
    }
    if grid_targets != {expected}:
        raise ValueError("aukcioncenter_timing_lot_grid_identity_mismatch")
    tables = soup.select("#info > div > table.data")
    observed: dict[str, set[str]] = {}
    primary = []
    for table in tables:
        labels = []
        for row in table.select(":scope > tr, :scope > tbody > tr"):
            cells = row.find_all("td", recursive=False)
            if len(cells) != 2:
                continue
            label = _clean(cells[0].get_text(" ", strip=True)).casefold().replace("ё", "е")
            if field := _TIMING_LABELS.get(label) or (_TYPE_LABEL if label == _TYPE_LABEL else None):
                labels.append((field, _clean(cells[1].get_text(" ", strip=True))))
        if any(field == _TYPE_LABEL for field, _ in labels):
            primary.append((table, labels))
    if len(primary) != 1:
        raise ValueError("aukcioncenter_timing_primary_table_unverified")
    table, labels = primary[0]
    for field, value in labels:
        if value:
            observed.setdefault(field, set()).add(value)
    types = observed.get(_TYPE_LABEL, set())
    if len(types) != 1:
        raise ValueError("aukcioncenter_timing_trade_form_ambiguous")
    auction_type = next(iter(types))
    public_offer = bool(re.search(r"публичн\w*\s+предложен", auction_type, re.I))

    interval_names = ("application_start_at", "application_deadline")
    dates = {}
    for field in (*interval_names, "auction_at"):
        explicit = observed.get(field, set())
        if len(explicit) > 1:
            raise ValueError("aukcioncenter_timing_conflicting_date_labels")
        dates[field] = _clock(next(iter(explicit))) if explicit else None
    # The lot's own, complete schedule has precedence over procedure bounds.
    # Do not combine a fragment of a different window with a procedure value.
    start, deadline = detail.application_start_at, detail.application_deadline
    if raw.get("lot_schedule_bounds_state") != "invalid":
        primary_start, primary_deadline = (dates[name] for name in interval_names)
        if start is None and (deadline is None or deadline == primary_deadline):
            start = primary_start
        if deadline is None and (detail.application_start_at is None or start == primary_start):
            deadline = primary_deadline
    if start is not None and deadline is not None and start > deadline:
        raise ValueError("aukcioncenter_timing_inverted_application_window")
    auction = detail.auction_at or dates["auction_at"]
    if public_offer:
        auction = None
    elif detail.auction_at and dates["auction_at"] and detail.auction_at != dates["auction_at"]:
        raise ValueError("aukcioncenter_timing_lot_and_procedure_auction_conflict")
    primary_text = table.get_text(" ", strip=True)
    moscow = re.search(r"московск\w*\s+времен|время\s+мск", primary_text, re.I)
    conflicting_zone = re.search(
        r"(?:\b(?:UTC|GMT)\s*[+−-]\s*(?!0?3(?:\D|$))\d{1,2}|"
        r"\bместн\w*\s+времен|\bвремя\s+местн\w*)", primary_text, re.I,
    )
    if conflicting_zone:
        raise ValueError("aukcioncenter_timing_timezone_conflict")
    # The published operator server-time contract has been Moscow since
    # 2018-11-15; see the linked source audit. Apply only to labelled fields.
    timezone_proof = "procedure_explicit_moscow" if moscow else "platform_server_time_moscow"
    return replace(
        detail, procedure_number=trade_ids[0], application_start_at=start,
        application_deadline=deadline, auction_at=auction,
        auction_type=auction_type, auction_timezone="Europe/Moscow",
        raw_data={
            **raw, "date_procedure_url": page_url,
            "date_procedure_provider_id": expected[0], "date_procedure_lot_number": expected[1],
            "auction_at_applicable": not public_offer, "date_timezone_evidence": timezone_proof,
        },
    )
