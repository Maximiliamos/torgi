"""Read-only stage-by-stage diagnostics for the ETP catalogue or the full registry.

This is a diagnostic, NOT a catalogue acceptance, publication or ingestion.
A two-page sample cannot prove the last page; a listing cannot prove a detail.
Only first-party connector requests are used. No browser anti-bot bypass.
Do not log provider HTML, titles, debtor names, query strings or credentials.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

from bankrotai.connectors.etp_sources import (
    EtpSearchFilters, EtpSourceProfile, PROFILES as DIRECT_PROFILES, SOURCE_CONNECTOR_TYPES,
)
from bankrotai.services.source_access_guard import (
    SourceAccessBlocked, source_access_block_reason,
)

CHECKS = (
    "catalogue_url", "transport", "catalogue_markup", "lot_discovery",
    "stable_lot_ids", "pagination_next", "last_page_proven",
    "individual_detail", "detail_identity", "individual_detail_price",
    "individual_detail_status", "initial_or_current_price",
    "auction_status", "property_classification", "cookie_or_tutorial_modal",
    "production_import", "geocoding", "map_publication", "scheduler",
)
NOT_TESTED = "NOT_TESTED"
PASS = "PASS"
FAIL = "FAIL"
BLOCKED = "BLOCKED"
NOT_APPLICABLE = "N/A"

_CORE_ORDER = ("torgi.gov.ru", "torgi-russia.ru", "bidexpert.ru", "lot-online.ru", "tbankrot.ru")
_CORE_PROBE_URLS = {
    "torgi.gov.ru": "https://torgi.gov.ru/new/api/public/lotcards/search",
    "torgi-russia.ru": "https://xn----etbpba5admdlad.xn--p1ai/",
    "bidexpert.ru": "https://bidexpert.ru/bids/",
    "tbankrot.ru": "https://tbankrot.ru/",
    "fedresurs.ru": "https://fedresurs.ru/biddings",
}


def _entry(state: str = NOT_TESTED, *, reason: str | None = None,
           page: int | None = None, count: int | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"state": state}
    if reason:
        result["reason"] = reason[:120]
    if page is not None:
        result["page"] = page
    if count is not None:
        result["count"] = count
    return result


def _http_status(exc: Exception) -> int | None:
    """Extract only a safe HTTP code, never a URL, header or response body."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if type(status) is int and 100 <= status <= 599:
        return status
    if type(exc).__name__ not in {"SourceAccessError", "HTTPError"}:
        return None
    match = re.search(r"\bHTTP\s+([1-5]\d{2})\b", str(exc))
    return int(match.group(1)) if match else None


def _error_kind(exc: Exception) -> tuple[str, str]:
    """Diagnostic categories are allowlisted; never expose provider text."""
    name = type(exc).__name__
    if isinstance(exc, SourceAccessBlocked):
        return BLOCKED, "source_access_gate"
    if name == "ConnectorCapabilityError":
        return NOT_APPLICABLE, "unsupported_connector_capability"
    if name in {"SSLError", "SSLCertVerificationError"}:
        return BLOCKED, "tls_certificate_validation"
    if name in {"ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout"}:
        return BLOCKED, "transport_" + name
    if name in {"SourceAccessError", "HTTPError", "TooManyRedirects"}:
        status = _http_status(exc)
        return BLOCKED, f"provider_http_{status}" if status is not None else "provider_access_or_http"
    if name in {"SourceSchemaError", "ValueError", "KeyError", "JSONDecodeError"}:
        return FAIL, "source_schema_or_page_contract"
    return FAIL, "unexpected_" + name[:60]


def _has_price(lot: Any) -> bool:
    for key in ("start_price", "current_price"):
        value = getattr(lot, key, None)
        if isinstance(value, bool) or value is None:
            continue
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            continue
        if amount.is_finite() and amount > 0:
            return True
    return False


def _safe_catalogue_host(url: str) -> str | None:
    try:
        p = urlsplit(url)
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.port:
            return None
        return p.hostname
    except ValueError:
        return None


def _definitions() -> list[tuple[str, str, Any]]:
    profiles: list[tuple[str, str, EtpSourceProfile | None]] = [
        (p.source_id, p.listing_url, p) for p in DIRECT_PROFILES
    ]
    # The 22-source inventory includes Lot-online as an existing first-party
    # production connector; it is deliberately not scraped by the direct ETP registry.
    profiles.append(("lot-online.ru", "https://lot-online.ru/", None))
    if len(profiles) != 22 or len({p[0] for p in profiles}) != 22:
        raise RuntimeError("unexpected_22_source_registry")
    return profiles


def source_ids() -> tuple[str, ...]:
    return tuple(s for s, _, _ in _definitions())


def registered_source_ids() -> tuple[str, ...]:
    """Priority sources first, then all registered source IDs in stable order."""
    from bankrotai.connectors.registry import connector_registry
    registered = set(connector_registry.source_ids())
    return tuple([source for source in _CORE_ORDER if source in registered]
                 + sorted(registered - set(_CORE_ORDER)))


def _connector(source: str) -> tuple[Any, Any]:
    if source in _CORE_PROBE_URLS or source == "lot-online.ru":
        from bankrotai.connectors.registry import connector_registry
        from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsFilters
        from bankrotai.scraper_contracts import (
            BidExpertSearchFilters, LotOnlineSearchFilters, TBankrotSearchFilters,
            TorgiGovSearchFilters, TorgiRussiaSearchFilters,
        )
        from bankrotai.scrapers import LotOnlineClient

        filters = {
            "torgi.gov.ru": TorgiGovSearchFilters(page_size=15),
            "torgi-russia.ru": TorgiRussiaSearchFilters(),
            "bidexpert.ru": BidExpertSearchFilters(),
            "lot-online.ru": LotOnlineSearchFilters(category_id=LotOnlineClient.DEFAULT_CATEGORY_ID),
            "tbankrot.ru": TBankrotSearchFilters(page_size=10),
            "fedresurs.ru": FedresursBiddingsFilters(page_size=10),
        }
        return connector_registry.create(source), filters[source]
    connector_cls: Any = SOURCE_CONNECTOR_TYPES[source]
    return connector_cls(timeout=20), EtpSearchFilters(page=1)


def _record_inline_audit(report: dict[str, Any], sample, source: str) -> None:
    """Record one source-specific catalogue/detail pass without a second fetch."""
    stages = report["stages"]
    metadata = sample.metadata if isinstance(sample.metadata, dict) else {}
    rows, candidates = metadata.get("audit_catalogue_rows"), metadata.get("audit_candidate_count")
    details = tuple(sample.items)
    observed_detail = metadata.get("audit_detail_observed") is True
    if (type(rows) is not int or not 0 <= rows <= 1000
            or type(candidates) is not int or not 0 <= candidates <= 1000
            or len(details) != int(observed_detail)):
        raise ValueError("invalid inline diagnostic sample")
    report.update(pages_checked=1, catalogue_rows_observed=rows, sample_lots=len(details),
                  catalogue_contract="source_specific_single_page_bounded_audit")
    stages["transport"] = _entry(PASS, reason="bounded_connector_audit_returned")
    stages["catalogue_markup"] = _entry(PASS, reason="source_specific_catalogue_parsed", count=rows)
    stages["lot_discovery"] = _entry(
        PASS if candidates else NOT_TESTED, count=candidates,
        reason="bounded_candidates_observed" if candidates else "no_bounded_candidates",
    )
    if sample.next_cursor:
        stages["pagination_next"] = _entry(NOT_TESTED, reason="next_cursor_observed_but_not_followed")
    if not observed_detail:
        return
    lot = details[0]
    if (lot.source_system != source or not lot.external_id or lot.detail_level != "detail"
            or metadata.get("audit_detail_external_id") != lot.external_id):
        stages["detail_identity"] = _entry(FAIL, reason="detail_lot_identity_mismatch")
        report["first_failure"] = {"stage": "detail_identity", "category": "detail_lot_identity_mismatch"}
        return
    stages["individual_detail"] = _entry(PASS, count=1)
    stages["detail_identity"] = _entry(PASS, reason="connector_bound_catalogue_to_detail", count=1)
    for field, is_proven, reason in (
        ("individual_detail_price", _has_price(lot), "missing_price_in_fetched_detail"),
        ("individual_detail_status", str(lot.auction_status or "").casefold() not in {"", "unknown"},
         "unknown_status_in_fetched_detail"),
    ):
        stages[field] = _entry(PASS if is_proven else FAIL,
                               reason="verified_in_individual_detail" if is_proven else reason,
                               count=int(is_proven))
        if not is_proven and report["first_failure"] is None:
            report["first_failure"] = {"stage": field, "category": reason}


async def diagnose_source(
    source: str, *, max_pages: int = 2, detail_probes: int = 1,
    pause_seconds: float = 1.0, access_guard=None,
) -> dict[str, Any]:
    """Small bounded live sample. Never mutate, reconcile or publish lots."""
    if not 1 <= max_pages <= 2 or not 0 <= detail_probes <= 2:
        raise ValueError("unsafe_probe_limits")
    if not 1.0 <= pause_seconds <= 5.0:
        raise ValueError("unsafe_probe_cadence")
    guard = access_guard or source_access_block_reason
    registry = {s: (url, p) for s, url, p in _definitions()}
    registry.update({key: (url, None) for key, url in _CORE_PROBE_URLS.items()})
    if source not in registry and source not in registered_source_ids():
        raise ValueError("unknown_etp_source")
    url, profile = registry.get(source, ("", None))
    stages = {key: _entry() for key in CHECKS}
    stages["catalogue_url"] = _entry(
        PASS if _safe_catalogue_host(url) else FAIL,
        reason="configured_https_host" if _safe_catalogue_host(url) else "invalid_catalogue_url",
    )
    # HTTP and API parsers don't click browser modals. Browser coverage is
    # NOT_TESTED, not an invented green check or a failure.
    stages["cookie_or_tutorial_modal"] = _entry(
        NOT_APPLICABLE, reason="http_or_api_connector_no_browser_ui"
    )
    report: dict[str, Any] = {
        "source": source, "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "catalogue_host": _safe_catalogue_host(url),
        "stages": stages, "pages_checked": 0, "sample_lots": 0,
        "sample_only": True, "complete_source_inventory": False,
        "production_approved": False, "database_writes": 0,
        "map_writes": 0, "archival_enabled": False,
        "first_failure": None,
    }

    def fail(stage: str, exc: Exception, page: int) -> None:
        state, reason = _error_kind(exc)
        stages[stage] = _entry(state, reason=reason, page=page)
        status = _http_status(exc)
        if isinstance(exc, SourceAccessBlocked):
            stages[stage]["block_reason"] = exc.reason
        if status is not None:
            stages[stage]["http_status"] = status
        stages[stage]["exception_class"] = type(exc).__name__[:60]
        if state != NOT_APPLICABLE and report["first_failure"] is None:
            report["first_failure"] = {
                "stage": stage, "page": page, "category": reason,
                **({"block_reason": exc.reason} if isinstance(exc, SourceAccessBlocked) else {}),
                **({"http_status": status} if status is not None else {}),
            }

    if source not in registry:
        stages["catalogue_url"] = _entry(NOT_TESTED, reason="no_approved_probe_profile")
        stages["transport"] = _entry(NOT_TESTED, reason="no_approved_probe_profile")
        return report
    if stages["catalogue_url"]["state"] != PASS:
        report["first_failure"] = {"stage": "catalogue_url", "category": "invalid_url"}
        return report
    if profile is not None and profile.blocked_reason:
        stages["transport"] = _entry(BLOCKED, reason="profile_explicitly_blocked")
        report["first_failure"] = {
            "stage": "transport", "category": "profile_explicitly_blocked",
        }
        return report

    if source == "cdtrf.ru":
        # The catalogue shown in the browser is a hydrated shell. Inspect
        # the independently verified official /api/Trade/trades JSON endpoint,
        # not a generic HTML link parser that falsely reports a schema drift.
        from bankrotai.services.etp_cdtrf_pagination_probe import scan_cdtrf_pages
        import requests
        report["catalogue_contract"] = "cdtrf_official_public_json"
        try:
            with requests.Session() as session:
                evidence = await asyncio.to_thread(
                    scan_cdtrf_pages, session, max_pages=max_pages,
                    delay_seconds=pause_seconds, access_guard=guard,
                )
        except Exception as exc:
            fail("transport" if isinstance(exc, SourceAccessBlocked) or type(exc).__name__ in {
                "ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout",
                "SSLError", "HTTPError", "TooManyRedirects",
            } else "catalogue_markup", exc, 1)
            return report
        if evidence.get("production_database_writes") != 0 or evidence.get("archival_allowed") is not False:
            stages["catalogue_markup"] = _entry(FAIL, reason="read_only_contract_broken")
            report["first_failure"] = {
                "stage": "catalogue_markup", "category": "read_only_contract_broken",
            }
            return report
        report["pages_checked"] = int(evidence["pages_scanned"])
        report["sample_lots"] = int(evidence["property_hint_candidates"])
        report["catalogue_rows_observed"] = int(evidence["unique_catalogue_lot_ids"])
        stages["transport"] = _entry(PASS, reason="official_json_api_response")
        stages["catalogue_markup"] = _entry(PASS, reason="official_json_catalogue_validated")
        stages["stable_lot_ids"] = _entry(
            PASS, reason="unique_catalogue_ids_across_sample",
            count=report["catalogue_rows_observed"],
        )
        stages["lot_discovery"] = _entry(
            PASS if report["sample_lots"] else NOT_TESTED,
            reason=("property_candidates_observed" if report["sample_lots"]
                    else "no_property_hints_in_bounded_sample"),
            count=report["sample_lots"],
        )
        stages["pagination_next"] = _entry(
            PASS if report["pages_checked"] > 1 else NOT_TESTED,
            reason=("independent_second_json_page" if report["pages_checked"] > 1
                    else "second_page_not_observed"),
        )
        # The official API is evidence for identities and page progression,
        # NOT verification of property details, status, individual price or
        # true last page. Those checks intentionally remain NOT_TESTED.
        return report

    connector = None
    try:
        blocked = guard(source)
        if blocked:
            fail("transport", SourceAccessBlocked(blocked), 1)
            return report
        try:
            connector, filters = _connector(source)
        except Exception as exc:
            fail("transport", exc, 1)
            return report

        inline_audit = getattr(connector, "audit_sample", None)
        if source in {"alfalot.ru", "fabrikant.ru"} and callable(inline_audit):
            def before_request() -> None:
                reason = guard(source)
                if reason:
                    raise SourceAccessBlocked(reason)

            try:
                inline = await inline_audit(detail=bool(detail_probes), before_request=before_request)
                _record_inline_audit(report, inline, source)
            except Exception as exc:
                fail("individual_detail" if detail_probes else "transport", exc, 1)
            return report

        cursor: str | None = None
        seen: set[str] = set()
        sample: list[Any] = []
        next_observed = False
        for page_number in range(1, max_pages + 1):
            blocked = guard(source) if page_number != 1 else None
            if blocked:
                fail("transport" if page_number == 1 else "pagination_next",
                     SourceAccessBlocked(blocked), page_number)
                return report
            try:
                page = await connector.search(filters, cursor)
            except Exception as exc:
                fail("transport" if page_number == 1 else "pagination_next", exc, page_number)
                if page_number == 1 and type(exc).__name__ in {
                    "SourceSchemaError", "ValueError", "KeyError", "JSONDecodeError",
                }:
                    stages["catalogue_markup"] = stages["transport"]
                    stages["transport"] = _entry(
                        NOT_TESTED, reason="transport_success_not_independently_proven"
                    )
                    report["first_failure"]["stage"] = "catalogue_markup"
                return report
            report["pages_checked"] += 1
            stages["transport"] = _entry(PASS, reason="connector_search_returned")
            stages["catalogue_markup"] = _entry(PASS, reason="connector_parsed_catalogue")
            items = tuple(page.items)
            metadata = page.metadata if isinstance(page.metadata, dict) else {}
            filtered_sberbank_page = bool(source == 'sberbank-ast.ru' and page.next_cursor
                and metadata.get('api_total_is_source_end') is True
                and type(metadata.get('terminal_page')) is int
                and metadata['terminal_page'] > page_number)
            if not items and not filtered_sberbank_page:
                stages["lot_discovery"] = _entry(FAIL, reason="empty_page", page=page_number)
                report["first_failure"] = report["first_failure"] or {
                    "stage": "lot_discovery", "page": page_number,
                    "category": "empty_page",
                }
                break
            stages["lot_discovery"] = (_entry(PASS, count=report["sample_lots"] + len(items)) if items
                else _entry(NOT_TESTED, reason='verified_source_page_has_no_matching_property'))
            for lot in items:
                ident = str(getattr(lot, "external_id", "") or "")
                if (not ident or ident in seen or
                        getattr(lot, "source_system", None) != source):
                    stages["stable_lot_ids"] = _entry(
                        FAIL, reason="missing_duplicate_or_wrong_source_id",
                        page=page_number,
                    )
                    report["first_failure"] = report["first_failure"] or {
                        "stage": "stable_lot_ids", "page": page_number,
                        "category": "missing_duplicate_or_wrong_source_id",
                    }
                    return report
                seen.add(ident)
            if seen:
                stages["stable_lot_ids"] = _entry(
                    PASS, reason="syntactically_unique_sample_ids", count=len(seen)
                )
            sample.extend(items[:detail_probes])
            report["sample_lots"] += len(items)
            metadata = page.metadata if isinstance(page.metadata, dict) else {}
            if metadata.get("source_end_verified") is True:
                stages["last_page_proven"] = _entry(
                    PASS, reason="connector_source_end_verified", page=page_number
                )
            elif (type(metadata.get("total_pages")) is int and
                  type(metadata.get("progress_current")) is int and
                  metadata["total_pages"] == metadata["progress_current"] == page_number):
                stages["last_page_proven"] = _entry(
                    PASS, reason="declared_total_pages", page=page_number
                )
            if (page.next_cursor and
                    stages["last_page_proven"]["state"] == PASS):
                # Terminal evidence and a next-page cursor are contradictory.
                # Never mark this source as having a proven final page.
                stages["last_page_proven"] = _entry(
                    FAIL, reason="terminal_page_has_next_cursor", page=page_number
                )
                report["first_failure"] = report["first_failure"] or {
                    "stage": "last_page_proven", "page": page_number,
                    "category": "terminal_page_has_next_cursor",
                }
                return report
            if not page.next_cursor:
                # A missing next cursor alone must NEVER prove the last page.
                break
            next_observed = True
            if page_number == max_pages:
                break
            next_cursor = str(page.next_cursor)
            if next_cursor in {cursor, str(page_number), "0"}:
                stages["pagination_next"] = _entry(
                    FAIL, reason="nonadvancing_cursor", page=page_number
                )
                report["first_failure"] = report["first_failure"] or {
                    "stage": "pagination_next", "page": page_number,
                    "category": "nonadvancing_cursor",
                }
                return report
            cursor = next_cursor
            await asyncio.sleep(pause_seconds)
        if report["pages_checked"] > 1:
            stages["pagination_next"] = _entry(
                PASS, reason="independent_second_page_parsed",
                count=report["pages_checked"],
            )
        elif next_observed:
            stages["pagination_next"] = _entry(
                NOT_TESTED, reason="next_cursor_observed_but_not_followed"
            )
        else:
            stages["pagination_next"] = _entry(
                NOT_TESTED, reason="no_next_page_observed_no_terminal_proof"
            )
        if sample:
            price_count = sum(_has_price(lot) for lot in sample)
            unknown = sum(
                str(getattr(lot, "auction_status", "") or "").lower() in {"", "unknown"}
                for lot in sample
            )
            categories = sum(
                str(getattr(lot, "category", "") or "").lower() not in {"", "unknown", "other"}
                for lot in sample
            )
            stages["initial_or_current_price"] = _entry(
                PASS if price_count == len(sample) else FAIL,
                reason="sample_prices_present" if price_count == len(sample)
                else "missing_individual_prices_in_sample", count=price_count,
            )
            stages["auction_status"] = _entry(
                PASS if unknown == 0 else FAIL,
                reason="sample_statuses_recognised" if unknown == 0
                else "unknown_status_in_sample", count=len(sample) - unknown,
            )
            stages["property_classification"] = _entry(
                PASS if categories == len(sample) else FAIL,
                reason="sample_categories_recognised" if categories == len(sample)
                else "unclassified_sample", count=categories,
            )
            for stage in ("initial_or_current_price", "auction_status",
                          "property_classification"):
                if stages[stage]["state"] == FAIL and report["first_failure"] is None:
                    report["first_failure"] = {
                        "stage": stage, "category": stages[stage]["reason"],
                    }
        if sample and detail_probes:
            # A listing URL is not proof of a fetched and isolated lot detail.
            details_ok = 0
            capabilities: frozenset[str] = frozenset(
                getattr(connector, "capabilities", ())
            )
            can_fetch = bool({"fetch_lot", "detail"} & capabilities)
            can_enrich = "detail_enrichment" in capabilities
            # Mature Lot-online exposes enrich_lot, not fetch_lot. This is a
            # read-only probe: it modifies the in-memory candidate only.
            if not (can_fetch or can_enrich):
                stages["individual_detail"] = _entry(
                    NOT_APPLICABLE, reason="connector_has_no_individual_detail_capability"
                )
                stages["detail_identity"] = _entry(
                    NOT_APPLICABLE, reason="no_individual_detail_capability"
                )
                for field in ("individual_detail_price", "individual_detail_status"):
                    stages[field] = _entry(
                        NOT_APPLICABLE, reason="no_individual_detail_capability"
                    )
            else:
                price_proven = 0
                status_proven = 0
                requested_details = sample[:detail_probes]
                for lot in requested_details:
                    await asyncio.sleep(pause_seconds)
                    blocked = guard(source)
                    if blocked:
                        fail("individual_detail", SourceAccessBlocked(blocked), 1)
                        break
                    try:
                        expected_id, expected_source = lot.external_id, lot.source_system
                        if can_fetch:
                            detail = await connector.fetch_lot(expected_id)
                        else:
                            detail = await connector.enrich_lot(deepcopy(lot))
                        if (detail.external_id != expected_id or
                                detail.source_system != expected_source or
                                getattr(detail, "detail_level", None) != "detail"):
                            stages["detail_identity"] = _entry(
                                FAIL, reason="detail_lot_identity_mismatch"
                            )
                            report["first_failure"] = report["first_failure"] or {
                                "stage": "detail_identity",
                                "category": "detail_lot_identity_mismatch",
                            }
                            break
                        details_ok += 1
                        if can_fetch:
                            if _has_price(detail):
                                price_proven += 1
                            if str(getattr(detail, "auction_status", "") or "").lower() not in {"", "unknown"}:
                                status_proven += 1
                    except Exception as exc:
                        fail("individual_detail", exc, 1)
                        break
                all_details_verified = (
                    details_ok == len(requested_details)
                    and stages["detail_identity"]["state"] != FAIL
                    and stages["individual_detail"]["state"] != FAIL
                )
                if not all_details_verified:
                    if stages["individual_detail"]["state"] == NOT_TESTED:
                        stages["individual_detail"] = _entry(
                            FAIL, reason="not_all_requested_details_verified",
                            count=details_ok,
                        )
                    # Independent price/status cannot be proven after any
                    # partial detail failure or identity mismatch.
                else:
                    stages["individual_detail"] = _entry(PASS, count=details_ok)
                    stages["detail_identity"] = _entry(PASS, count=details_ok)
                    if can_enrich and not can_fetch:
                        # Enrichment retains the listing price/status; it is
                        # not independent evidence of the detail's money fields.
                        for field in ("individual_detail_price", "individual_detail_status"):
                            stages[field] = _entry(
                                NOT_APPLICABLE, reason="enrichment_does_not_independently_verify_money_or_status"
                            )
                    else:
                        for field, verified, reason in (
                            ("individual_detail_price", price_proven, "missing_price_in_fetched_detail"),
                            ("individual_detail_status", status_proven, "unknown_status_in_fetched_detail"),
                        ):
                            state = PASS if verified == details_ok else FAIL
                            stages[field] = _entry(state, reason=(
                                "verified_in_individual_detail" if state == PASS else reason
                            ), count=verified)
                            if state == FAIL and report["first_failure"] is None:
                                report["first_failure"] = {
                                    "stage": field, "category": reason,
                                }
    finally:
        session = getattr(connector, "session", None)
        close = getattr(session, "close", None)
        if callable(close):
            close()

    return report


async def diagnose_all(sources: tuple[str, ...], *, max_pages: int = 2,
                       detail_probes: int = 1, pause_seconds: float = 1.0) -> dict:
    reports: list[dict] = []
    for index, source in enumerate(sources, 1):
        try:
            item = await diagnose_source(
                source, max_pages=max_pages, detail_probes=detail_probes,
                pause_seconds=pause_seconds,
            )
        except Exception as exc:
            state, category = _error_kind(exc)
            item = {
                "source": source, "first_failure": {
                    "stage": "diagnostic_runner", "category": category,
                    "status": state,
                }, "stages": {key: _entry() for key in CHECKS},
                "production_approved": False, "database_writes": 0,
                "map_writes": 0, "archival_enabled": False,
            }
        reports.append(item)
        print(json.dumps({
            "progress": index, "total": len(sources),
            "source": source, "failure": item.get("first_failure"),
            "pages_checked": item.get("pages_checked", 0),
            "sample_lots": item.get("sample_lots", 0),
            "stage_states": {
                stage: entry.get("state", NOT_TESTED)
                for stage, entry in item.get("stages", {}).items()
            },
        }, ensure_ascii=False, separators=(",", ":")), flush=True)
        if index < len(sources):
            await asyncio.sleep(pause_seconds)
    return {
        "report": "etp_stage_diagnostics_v1",
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "sources_checked": len(reports), "sources": reports,
        "sample_only": True, "complete_source_inventory": False,
        "production_approved": False, "database_writes": 0,
        "map_writes": 0, "archival_enabled": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true", help="legacy 22-source ETP checklist")
    selection.add_argument("--registered", action="store_true", help="all registered parser IDs in order")
    selection.add_argument("--list-registered", action="store_true", help="inventory only; no requests")
    selection.add_argument("--source", choices=tuple(sorted(set(source_ids()) | set(registered_source_ids()))))
    parser.add_argument("--after", choices=registered_source_ids(), help="start after this source in --registered order")
    parser.add_argument("--limit", type=int, help="at most this many sources in the --registered window")
    parser.add_argument("--pages", type=int, choices=(1, 2), default=2)
    parser.add_argument("--detail-probes", type=int, choices=(0, 1, 2), default=1)
    parser.add_argument("--pause-seconds", type=float, default=1.0)
    args = parser.parse_args()
    if args.list_registered:
        print(json.dumps({"sources": registered_source_ids(), "requests": 0, "database_writes": 0}))
        return
    if (args.after is not None or args.limit is not None) and not args.registered:
        parser.error("--after and --limit require --registered")
    selection_ids = registered_source_ids() if args.registered else source_ids() if args.all else (args.source,)
    if args.after is not None:
        selection_ids = selection_ids[selection_ids.index(args.after) + 1:]
    if args.limit is not None:
        if not 1 <= args.limit <= len(registered_source_ids()):
            parser.error("invalid registered source limit")
        selection_ids = selection_ids[:args.limit]
    result = asyncio.run(diagnose_all(
        selection_ids, max_pages=args.pages,
        detail_probes=args.detail_probes, pause_seconds=args.pause_seconds,
    ))
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
