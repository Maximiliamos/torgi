"""Keep repair provenance through ordinary source refreshes."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from typing import Any


_KEYS = ("verified_source_fields", "repair_observed_fields", "repair_evidence_sha256",
         "repair_evidence_checked_at", "ingestion_observed_at", "ingestion_run_id",
         "map_auction_dates_refresh", "map_auction_timing_form_v1", "bidexpert_gallery_v1", "gis_exact_timing_v1",
         "bidexpert_gis_publication_v1", "exact_publication_status_review")


def verification_value(value: Any) -> Any:
    """Bind field provenance to its stored value, independently of row refreshes."""
    if isinstance(value, Decimal):
        return str(value.normalize())
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def source_field_value_sha256(value: Any) -> str:
    """Hash the canonical serialized value actually persisted for one source field."""
    normalized = verification_value(value)
    encoded = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()



def source_field_evidence_sha256(
    *,
    field: str,
    source_system: str,
    external_id: str,
    source_url: str,
    checked_at_utc: str,
    evidence_sha256: str,
    value: Any,
) -> str:
    """Hash the complete v3 field proof, including its reviewed bundle pointer."""
    payload = {
        "proof_version": 3,
        "field": field,
        "source_system": source_system,
        "external_id": external_id,
        "source_url": source_url,
        "checked_at_utc": checked_at_utc,
        "evidence_sha256": evidence_sha256,
        "value": verification_value(value),
        "value_sha256": source_field_value_sha256(value),
    }
    return source_field_value_sha256(payload)


def geo_input_sha256(
    *,
    source_system: str,
    external_id: str,
    address: Any,
    cadastral_number: Any,
    title: Any,
    description: Any,
    region_code: Any,
    region_name: Any,
) -> str:
    """Hash the exact identity, asset text and location fields supplied to a resolver."""
    payload = {
        "source_system": source_system,
        "external_id": external_id,
        "address": verification_value(address),
        "cadastral_number": verification_value(cadastral_number),
        "title": verification_value(title),
        "description": verification_value(description),
        "region_code": verification_value(region_code),
        "region_name": verification_value(region_name),
    }
    return source_field_value_sha256(payload)


def preserve_verification_metadata(incoming: Any, previous: Any) -> dict[str, Any]:
    result = dict(incoming or {})
    previous = previous if isinstance(previous, dict) else {}
    linked = previous.get("linked_timing_v1")
    if (isinstance(linked, dict) and linked.get("external_id")
            and linked["external_id"] == result.get("detail_external_id")
            and result.get("detail_identity_verified") is True
            and not result.get("date_conflicts")
            and linked.get("url") in (result.get("gis_torgi_url"), result.get("etp_url"))
            and all(not linked.get(field) or not result.get(field) or linked[field] == result[field]
                    for field in ("application_start_at", "application_deadline", "auction_at"))):
        result.setdefault("linked_timing_v1", deepcopy(linked))
    for key in _KEYS:
        if key not in result and key in previous:
            result[key] = deepcopy(previous[key])
    return result


def ingestion_metadata(
    incoming: Any, previous: Any, *, run_id: str, observed_at: datetime,
) -> dict[str, Any]:
    result = preserve_verification_metadata(incoming, previous)
    observed_at = observed_at.replace(tzinfo=timezone.utc) if observed_at.tzinfo is None else observed_at
    result.update(ingestion_observed_at=observed_at.astimezone(timezone.utc).isoformat(),
                  ingestion_run_id=run_id)
    return result
