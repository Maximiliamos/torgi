"""Shared quarantine checks for normalized source records before persistence."""
from __future__ import annotations

import json
from hashlib import sha256
from typing import Any

from bankrotai.services.ingestion_models import SourceSyncResult

MAX_QUARANTINED_RECORDS_PER_PAGE = 3
MAX_QUARANTINED_RECORDS_PER_SOURCE = 20


def normalized_lot_rejection_reason(lot: Any, *, expected_source: str) -> str | None:
    """Return a safe rejection code for malformed normalized records."""
    external_id = getattr(lot, "external_id", None)
    if not isinstance(external_id, str) or not external_id.strip():
        return "empty_external_id"
    title = getattr(lot, "title", None)
    if not isinstance(title, str) or not title.strip():
        return "empty_title"
    source_system = getattr(lot, "source_system", None)
    if not isinstance(source_system, str) or source_system != expected_source:
        return "source_system_mismatch"
    return None


def quarantine_sample(lot: Any, *, reason: str) -> dict[str, str | None]:
    """Return non-sensitive evidence for one rejected normalized record."""
    external_id = getattr(lot, "external_id", None)
    fingerprint_payload = {
        "external_id": external_id,
        "source_system": getattr(lot, "source_system", None),
        "title": getattr(lot, "title", None),
        "lot_url": getattr(lot, "lot_url", None),
    }
    serialized = json.dumps(
        fingerprint_payload, ensure_ascii=False, sort_keys=True, default=str,
    )
    return {
        "external_id": str(external_id) if external_id not in (None, "") else None,
        "reason": reason,
        "record_sha256": sha256(serialized.encode("utf-8")).hexdigest(),
        "recovery_failure": None,
    }


def merge_page_quarantine(result: SourceSyncResult, metadata: dict[str, Any]) -> None:
    """Merge connector-level raw-record quarantine evidence into one source result."""
    quarantined = int(metadata.get("quarantined_records") or 0)
    if not quarantined:
        return
    result.quarantined_records += quarantined
    result.items_rejected += quarantined
    for reason, count in metadata.get("quarantine_reasons", {}).items():
        key = str(reason)
        result.quarantine_reasons[key] = result.quarantine_reasons.get(key, 0) + int(count)
    for sample in metadata.get("quarantine_samples", []):
        if isinstance(sample, dict) and len(result.quarantine_samples) < 20:
            result.quarantine_samples.append(sample)


def partition_normalized_lots(
    result: SourceSyncResult,
    lots: list[Any],
) -> list[Any]:
    """Quarantine isolated malformed normalized rows before any persistence."""
    accepted: list[Any] = []
    page_quarantined = 0
    for lot in lots:
        reason = normalized_lot_rejection_reason(
            lot, expected_source=result.source_system,
        )
        if reason is None:
            accepted.append(lot)
            continue
        page_quarantined += 1
        result.quarantined_records += 1
        result.items_rejected += 1
        result.quarantine_reasons[reason] = result.quarantine_reasons.get(reason, 0) + 1
        if len(result.quarantine_samples) < 20:
            result.quarantine_samples.append(quarantine_sample(lot, reason=reason))
        if page_quarantined > MAX_QUARANTINED_RECORDS_PER_PAGE:
            raise RuntimeError(
                f"{result.source_system} page has systemic malformed normalized records; "
                f"quarantined={page_quarantined}"
            )
    return accepted


def enforce_source_quarantine_limit(result: SourceSyncResult) -> None:
    limit = MAX_QUARANTINED_RECORDS_PER_SOURCE
    # A long walk can contain sparse, independently rejected price conflicts.
    # Do not let these consume the schema-error allowance or allow archival.
    sparse_prices = result.source_system == "arbbitlot.ru" and set(result.quarantine_reasons) <= {
        "arbbitlot_catalogue_detail_start_price_mismatch",
        "arbbitlot_catalogue_detail_current_price_mismatch",
    }
    sparse_rus_on = result.source_system == "rus-on.ru" and set(result.quarantine_reasons) == {
        "etp_detail_start_price_conflicts_with_listing",
    }
    if (sparse_prices or sparse_rus_on) and result.quarantine_reasons:
        limit = max(limit, min(100, result.items_seen // 200))
    if result.source_system == "roseltorg.ru":
        # Explicit business data is never proof of schema drift. Keep it
        # quarantined and non-archivable, with a separate bounded allowance.
        explicit = result.quarantine_reasons.get("roseltorg_explicit_no_price", 0)
        limit += min(explicit, 100, result.items_seen // 100)
    if result.quarantined_records > limit:
        raise RuntimeError(
            f"{result.source_system} has systemic malformed normalized records; "
            f"quarantined={result.quarantined_records}"
        )


def quarantine_detail_error(result: SourceSyncResult, lot: Any, exc: Exception) -> bool:
    """Isolate known card errors. Identity and primary transport failures remain fatal."""
    from bankrotai.connectors.transient_http import SupplementDNSFailure
    from bankrotai.connectors.etp_sources.common import SourceSchemaError

    from bankrotai.connectors.etp_sources.roseltorg import RoseltorgExplicitNoPrice
    from requests import HTTPError
    import re

    reason = str(exc)
    known_reason = None
    if result.source_system == "roseltorg.ru" and getattr(lot, "source_system", None) == result.source_system:
        if isinstance(exc, RoseltorgExplicitNoPrice):
            known_reason = "roseltorg_explicit_no_price"
        elif isinstance(exc, HTTPError) and exc.response is not None and exc.response.status_code in {404, 410}:
            key = re.fullmatch(r"roseltorg\.ru:([A-Za-z0-9-]+)-([0-9]+)", lot.external_id)
            if (not key or exc.response.history or exc.response.url != getattr(lot, "lot_url", None)
                    or exc.response.url != f"https://www.roseltorg.ru/procedure/{key[1]}/{key[2]}"):
                return False
            known_reason = "roseltorg_lot_gone"
        if known_reason:
            reason = known_reason
            merge_page_quarantine(result, {
                "quarantined_records": 1, "quarantine_reasons": {reason: 1},
                "quarantine_samples": [quarantine_sample(lot, reason=reason)],
            })
            return True
    isolated_content = (
        result.source_system == "aukcioncenter.ru" and isinstance(exc, ValueError)
        and reason in {"aukcioncenter_inner_lot_payload_too_short", "aukcioncenter_detail_mixed_asset_class",
                       "aukcioncenter_individual_lot_section_not_proven"}
    )
    price_disagreement = (
        result.source_system == "arbbitlot.ru" and isinstance(exc, SourceSchemaError)
        and reason in {"arbbitlot_catalogue_detail_start_price_mismatch",
                       "arbbitlot_catalogue_detail_current_price_mismatch"}
    )
    incomplete_offer = (
        result.source_system == "etp-profit.ru" and isinstance(exc, SourceSchemaError)
        and reason in {"Missing or incomplete Profit schedule", "Invalid Profit period boundaries",
                       "Invalid Profit application period", "Invalid Profit schedule row"}
    )
    inactive_or_unpriced = (
        result.source_system == "roseltorg.ru" and isinstance(exc, SourceSchemaError)
        and reason in {
            "Unverified Roseltorg starting price",  # Parser checks the exact lot first.
            "Roseltorg price or acceptance state not verified",
            "Unverified Roseltorg transaction or subject",
        }
    )
    conflicting_rus_on_price = (
        result.source_system == "rus-on.ru" and type(exc) is ValueError
        and reason == "etp_detail_start_price_conflicts_with_listing"
    )
    unknown_vertrades_status = (
        result.source_system == "vertrades.ru" and isinstance(exc, SourceSchemaError)
        and reason == "vertrades.ru: unrecognized explicit lot status"
    )
    conflicting_torgi_russia_location = (
        result.source_system == "torgi-russia.ru" and type(exc) is ValueError
        and reason == "torgi_russia_exact_property_region_conflict"
    )
    missing_supplement = (result.source_system == "lot-online.ru" and isinstance(exc, SupplementDNSFailure)
                          and getattr(lot, "source_system", None) == result.source_system)
    if not (missing_supplement or isolated_content or conflicting_torgi_russia_location or price_disagreement or incomplete_offer or inactive_or_unpriced
            or conflicting_rus_on_price or unknown_vertrades_status):
        return False
    merge_page_quarantine(result, {
        "quarantined_records": 1,
        "quarantine_reasons": {reason: 1},
        "quarantine_samples": [quarantine_sample(lot, reason=reason)],
    })
    return True


def isolated_procedure_errors(result: SourceSyncResult, previous: dict[str, int]) -> bool:
    """Only explicit business-data rejections on otherwise identified cards."""
    expected = {
        "etp-profit.ru": "Invalid Profit application period",
        "roseltorg.ru": "Unverified Roseltorg transaction or subject",
    }.get(result.source_system)
    changed = {k for k, v in result.quarantine_reasons.items() if v > previous.get(k, 0)}
    if result.source_system == "roseltorg.ru" and changed == {"roseltorg_explicit_no_price"}:
        return True
    if result.source_system == "roseltorg.ru" and changed == {"Unverified Roseltorg starting price"}:
        delta = result.quarantine_reasons["Unverified Roseltorg starting price"] - previous.get(
            "Unverified Roseltorg starting price", 0)
        samples = result.quarantine_samples[-delta:]
        ids = [str(row.get("external_id") or "") for row in samples]
        return (len(ids) == delta and len(set(ids)) == delta
                and all(key.startswith("roseltorg.ru:") and key.rpartition("-")[2].isdecimal() for key in ids)
                and len({key.rpartition("-")[0] for key in ids}) == 1)
    return expected is not None and changed == {expected}


def enforce_detail_page_limit(result: SourceSyncResult, before: int, previous: dict[str, int]) -> None:
    """Sibling lots may share a bad procedure. The overall source limit still applies."""
    if result.quarantined_records - before > MAX_QUARANTINED_RECORDS_PER_PAGE:
        if not isolated_procedure_errors(result, previous):
            raise RuntimeError(f"{result.source_system} page has systemic malformed detail records")
