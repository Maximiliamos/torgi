"""Current Next.js detail evidence belongs only to the requested lot record."""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from bankrotai.torgi_russia_detail_fields import (
    collect_primary_detail_labels, parse_detail_datetime,
)
from bankrotai.torgi_russia_status import public_auction_status


def parse_structured_lot_page(html, page_url, client_cls):
    from bankrotai.torgi_russia import CADASTRAL_RE, TorgiRussiaDetails, normalize_cadastral_number

    flight = client_cls._extract_next_flight_text(html)
    if not flight:
        return None  # Legacy DOM parser remains available for diagnostics.
    match = re.fullmatch(r"/lot/(\d+)/?", urlparse(page_url).path)
    expected = int(match.group(1)) if match else None
    # The detail page can repeat an ID in a short recommendation record.
    # Prefer the named primary lot object rather than the last global match.
    named = []
    for marker in re.finditer(r'"lot"\s*:\s*', flight):
        try:
            candidate, _ = json.JSONDecoder().raw_decode(flight, marker.end())
        except ValueError:
            continue
        if (isinstance(candidate, dict) and type(candidate.get("id")) is int
                and isinstance(candidate.get("title"), str)):
            named.append(candidate)
    record: dict | None
    if named:
        exact = [item for item in named if item["id"] == expected]
        if not exact or any(item != exact[0] for item in exact[1:]):
            raise RuntimeError("Torgi Russia primary detail identity missing or ambiguous")
        record = exact[0]
    else:
        records = client_cls._extract_public_lot_records(html, require_linked=False)
        record = next((item for item in records if item.get("id") == expected), None)
    if record is None:
        raise RuntimeError("Torgi Russia detail identity does not match requested lot")
    detail = client_cls.parse_detail_payload(record)
    dom_labels = collect_primary_detail_labels(BeautifulSoup(html, "html.parser"))

    def dom_value(*needles: str) -> str | None:
        for needle in needles:
            normalized = needle.casefold().replace("ё", "е")
            for label, value in dom_labels.items():
                if normalized in label.casefold().replace("ё", "е"):
                    return value
        return None

    conflicts: set[str] = set()

    def date_evidence(field: str, *needles: str):
        payload_date = parse_detail_datetime(detail.get(field))
        dom_date = parse_detail_datetime(dom_value(*needles))
        # Conflicting payload and visible primary-card evidence is ambiguous;
        # do not silently choose one version.
        if payload_date is not None and dom_date is not None and payload_date != dom_date:
            conflicts.add(field)
            return None
        return payload_date or dom_date

    description = detail.get("description") or None
    cadastres = detail.get("cadastral_numbers") or list(dict.fromkeys(
        normalize_cadastral_number(c) for c in CADASTRAL_RE.findall(
            str(record.get("title") or "") + " " + str(description or ""),
        )
    ))
    gis_link = None
    for item in record.get("source_links") or []:
        link = item.get("link") if isinstance(item, dict) else None
        parsed = urlparse(str(link or ""))
        if (parsed.scheme == "https" and parsed.hostname == "torgi.gov.ru"
                and re.match(r"^/new/public/lots/lot/[^/]+/", parsed.path)):
            gis_link = link
            break
    return TorgiRussiaDetails(
        torgi_russia_url=page_url, gis_torgi_url=gis_link,
        etp_url=detail.get("etp_url"), image_urls=detail.get("image_urls") or [],
        cadastral_numbers=cadastres, description=description,
        address=detail.get("address") or client_cls._property_address_from_description(str(record.get("title") or "")),
        trade_form=record.get("trade_form") if isinstance(record.get("trade_form"), str) else None,
        auction_status=public_auction_status(detail.get("source_status")),
        application_start_at=date_evidence(
            "application_start_at",
            "начало приема заявок", "начало приёма заявок",
        ),
        application_deadline=date_evidence(
            "application_deadline",
            "конец приема заявок", "конец приёма заявок",
            "окончание приема заявок", "окончание приёма заявок",
        ),
        auction_at=date_evidence(
            "auction_at",
            "начало приема ценовых предложений", "начало приёма ценовых предложений",
            "начало приема предложений о цене", "начало приёма предложений о цене",
            "дата проведения торгов", "дата торгов", "дата аукциона",
        ),
        date_conflicts=conflicts,
        detail_identity_verified=True, detail_external_id=f"torgi-russia:{expected}",
    )
