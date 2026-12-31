"""Current Next.js detail evidence belongs only to the requested lot record."""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from bankrotai.services.linked_timing import GIS
from bankrotai.torgi_russia_detail_fields import (
    collect_primary_detail_labels, is_public_offer, parse_detail_datetime,
)
from bankrotai.torgi_russia_status import exact_detail_status


def parse_structured_lot_page(html, page_url, client_cls):
    from bankrotai.torgi_russia import CADASTRAL_RE, TorgiRussiaDetails, canonical_lot_id, normalize_cadastral_number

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
        # A Flight property can point to a separately serialized record.
        # Resolve only the named row, never a recommendation or a nearby ID.
        if isinstance(candidate, str) and re.fullmatch(r"\$[0-9a-f]{1,12}", candidate):
            payloads = re.findall(r"(?m)^" + candidate[1:] + r":([^\r\n]+)", flight)
            if len(payloads) != 1:
                raise RuntimeError("Torgi Russia primary detail identity missing or ambiguous")
            try:
                candidate = json.loads(payloads[0])
            except ValueError:
                raise RuntimeError("Torgi Russia primary detail identity missing or ambiguous") from None
            if not isinstance(candidate, dict) or canonical_lot_id(candidate.get("id")) != expected:
                raise RuntimeError("Torgi Russia primary detail identity missing or ambiguous")
        if (isinstance(candidate, dict) and canonical_lot_id(candidate.get("id")) is not None
                and isinstance(candidate.get("title"), str)):
            named.append(candidate)
    record: dict | None
    if named:
        exact = [item for item in named if canonical_lot_id(item["id"]) == expected]
        if not exact or any(item != exact[0] for item in exact[1:]):
            raise RuntimeError("Torgi Russia primary detail identity missing or ambiguous")
        record = exact[0]
    else:
        records = client_cls._extract_public_lot_records(html, require_linked=False)
        record = next((item for item in records if canonical_lot_id(item.get("id")) == expected), None)
    if record is None:
        # A Next.js not-found page can have HTTP 200. Require the exact root
        # route and a standalone error frame, never a phrase in page text.
        if expected and not named and not records:
            roots = re.findall(r"(?m)^0:(\{[^\r\n]+\})\r?$", flight)
            errors = re.findall(r'(?m)^[0-9a-f]+:E\{"digest":"NEXT_HTTP_ERROR_FALLBACK;404"\}\r?$', flight)
            if len(roots) == len(errors) == 1:
                try:
                    root = json.loads(roots[0])
                except (ValueError, RecursionError):
                    root = None
                if isinstance(root, dict) and root.get("c") == ["", "lot", str(expected)]:
                    from bankrotai.connectors.exact_publication_unavailable import ExactPublicationUnavailable
                    raise ExactPublicationUnavailable("torgi-russia.ru", "next_route_404")
        raise RuntimeError("Torgi Russia detail identity does not match requested lot")
    detail = client_cls.parse_detail_payload(record)
    dom_labels = collect_primary_detail_labels(BeautifulSoup(html, "html.parser"))

    conflicts: set[str] = set()

    def date_evidence(field: str, *needles: str):
        keys = {key.casefold().replace("ё", "е") for key in needles}
        observed = {parse_detail_datetime(detail.get(field))}
        observed.update(
            parse_detail_datetime(value)
            for label, value in dom_labels if label.casefold().replace("ё", "е") in keys
        )
        observed.discard(None)
        if len(observed) > 1:
            conflicts.add(field)
            return None
        return next(iter(observed), None)

    description = detail.get("description") or None
    cadastres = detail.get("cadastral_numbers") or list(dict.fromkeys(
        normalize_cadastral_number(c) for c in CADASTRAL_RE.findall(
            str(record.get("title") or ""),
        )
    ))
    gis_links: dict[tuple[str, str], set[str]] = {}
    for item in record.get("source_links") or []:
        link = item.get("link") if isinstance(item, dict) else None
        if exact_gis := GIS.fullmatch(str(link or "")):
            identity = exact_gis[1], exact_gis[2]
            gis_links.setdefault(identity, set()).add(exact_gis[0])
    # Multiple exact official publications are not interchangeable. Listing
    # order or a shared parcel cannot establish which one supplies the dates.
    gis_link = min(next(iter(gis_links.values()))) if len(gis_links) == 1 else None
    return TorgiRussiaDetails(
        torgi_russia_url=page_url, gis_torgi_url=gis_link,
        etp_url=detail.get("etp_url"), image_urls=detail.get("image_urls") or [],
        cadastral_numbers=cadastres, description=description,
        address=detail.get("address") or client_cls._property_address_from_description(str(record.get("title") or "")),
        trade_form=record.get("trade_form") if isinstance(record.get("trade_form"), str) else None,
        auction_status=exact_detail_status(detail.get("source_status"), dom_labels),
        application_start_at=date_evidence(
            "application_start_at",
            "начало приема заявок", "начало подачи заявок",
            "дата и время начала приема заявок", "дата и время начала подачи заявок",
        ),
        application_deadline=date_evidence(
            "application_deadline",
            "конец приема заявок", "конец приёма заявок",
            "окончание приема заявок", "окончание подачи заявок", "конец подачи заявок",
            "дата и время окончания приема заявок", "дата и время окончания подачи заявок",
        ),
        auction_at=None if is_public_offer(
            record.get("trade_form"), record.get("trade_type"), record.get("trade_type_title"),
        ) else date_evidence(
            "auction_at",
            "начало приема ценовых предложений", "начало приёма ценовых предложений",
            "начало приема предложений о цене", "начало приёма предложений о цене",
            "дата проведения торгов", "дата торгов", "дата аукциона", "дата проведения аукциона",
            "дата и время проведения торгов", "дата и время проведения аукциона",
        ),
        auction_end_at=date_evidence("auction_end_at", "окончание торгов", "дата и время окончания торгов"),
        date_conflicts=conflicts,
        detail_identity_verified=True, detail_external_id=f"torgi-russia:{expected}",
    )
