"""Keep repair provenance through ordinary source refreshes."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import re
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


def _preserve_catalogue_only_gis_link(result: dict, previous: dict) -> None:
    """Keep an exact prior GIS binding when a sparse catalogue adds no new evidence."""
    from bankrotai.business_time import to_moscow_datetime
    from bankrotai.services.linked_timing import GIS, KEY

    catalogue = result.get("catalogue_date_evidence")
    if not isinstance(catalogue, dict) or type(catalogue.get("version")) is not int or catalogue["version"] != 1:
        return
    external_id = catalogue.get("external_id")
    parent = re.fullmatch(r"torgi-russia:([1-9][0-9]{0,19})", external_id or "") if isinstance(external_id, str) else None
    clock_fields = catalogue.get("fields")
    if not parent or not isinstance(clock_fields, dict):
        return
    # Fresh detail, an explicit negative proof or a conflicting observation is authoritative.
    if (result.get("detail_identity_verified") is True or result.get("detail_external_id")
            or result.get("torgi_russia_url") or result.get("gis_torgi_url") or result.get("etp_url")
            or result.get("date_conflicts") or "verified_timing_links" in result):
        return
    if previous.get("date_conflicts"):
        return
    old = previous.get("verified_timing_links", previous)
    if not isinstance(old, dict) or old.get("detail_identity_verified") is not True:
        return
    if (old.get("detail_external_id") != external_id
            or type(old.get("detail_enrichment_version")) is not int
            or old["detail_enrichment_version"] not in (7, 8, 9)
            or old.get("date_conflicts")):
        return
    parent_url = old.get("torgi_russia_url")
    if not isinstance(parent_url, str) or not re.fullmatch(
        rf"https://xn----etbpba5admdlad[.]xn--p1ai/lot/{parent[1]}/?", parent_url,
    ):
        return
    url = old.get("gis_torgi_url")
    gis = GIS.fullmatch(url) if isinstance(url, str) else None
    if not gis:
        return
    # A new exact native lot reference may contradict the previous binding.
    # A generic notice/procedure URL is not equivalent to an exact lot.
    current_gis = result.get("trade_link")
    current = GIS.fullmatch(current_gis) if isinstance(current_gis, str) else None
    if current and current.groups() != gis.groups():
        return
    result["verified_timing_links"] = {
        "detail_identity_verified": True,
        "detail_external_id": external_id,
        "detail_enrichment_version": old["detail_enrichment_version"],
        "torgi_russia_url": parent_url,
        "gis_torgi_url": url,
        "date_conflicts": [],
    }
    linked = previous.get(KEY)
    if not isinstance(linked, dict) or linked.get("external_id") != external_id or linked.get("url") != url:
        return
    for field in ("application_start_at", "application_deadline", "auction_at"):
        if (field in clock_fields and linked.get(field)
                and to_moscow_datetime(clock_fields[field]) != to_moscow_datetime(linked[field])):
            return
    # Keep the original receipt time. The display-side evidence reader still
    # enforces expiry, current exact identity and agreement with stored clocks.
    result.setdefault(KEY, deepcopy(linked))


def preserve_verification_metadata(incoming: Any, previous: Any) -> dict[str, Any]:
    result = dict(incoming or {})
    previous = previous if isinstance(previous, dict) else {}
    _preserve_catalogue_only_gis_link(result, previous)
    from bankrotai.services.bidexpert_gis_evidence import NAVIGATION_KEY, native_navigation_observation

    observed, navigation = native_navigation_observation(result)
    if observed:
        # Exact detail may retract the link. A thin listing must not.
        result[NAVIGATION_KEY] = navigation
    elif NAVIGATION_KEY not in result and NAVIGATION_KEY in previous:
        result[NAVIGATION_KEY] = deepcopy(previous[NAVIGATION_KEY])
    linked = previous.get("linked_timing_v1")
    from bankrotai.services.direct_sale import KEY as method_key, vtb_url
    method = previous.get(method_key)
    if (isinstance(method, dict) and method.get("url") and method["url"] == vtb_url(result)
            and result.get("detail_external_id", method.get("external_id")) == method.get("external_id")):
        result.setdefault(method_key, deepcopy(method))
    # A thin catalogue refresh may drop the Roseltorg detail URL. Retain the
    # original GIS receipt only for the same individual publication. The
    # reader revalidates the URL, deadline, proof, and original expiry.
    if (isinstance(linked, dict) and isinstance(linked.get("external_id"), str)
            and linked["external_id"].startswith("roseltorg.ru:")
            and result.get("individual_lot_identity_verified") is True
            and not result.get("date_conflicts")
            and result.get("detail_external_id", linked["external_id"]) == linked["external_id"]):
        result.setdefault("linked_timing_v1", deepcopy(linked))
    if (isinstance(linked, dict) and linked.get("external_id")
            and linked["external_id"] == result.get("detail_external_id")
            and result.get("detail_identity_verified") is True
            and not result.get("date_conflicts")
            and linked.get("url") in (result.get("gis_torgi_url"), result.get("etp_url"))
            and all(not linked.get(field) or not result.get(field) or linked[field] == result[field]
                    for field in ("application_start_at", "application_deadline", "auction_at"))):
        result.setdefault("linked_timing_v1", deepcopy(linked))
    # The exact BidExpert card can prove a lease when the catalogue
    # renders only the property's description. Do not lose that stronger
    # evidence, or relabel the lease as a sale, on the next shallow run.
    eligibility = previous.get("source_sale_eligibility_evidence")
    if (not result.get("detail_identity_verified") and previous.get("source_sale_eligibility") is False
            and isinstance(eligibility, dict) and eligibility.get("reason") in {"bidexpert_exact_lease", "bidexpert_forest_use", "bidexpert_exact_share"}):
        result.setdefault("source_sale_eligibility", False)
        result.setdefault("source_sale_eligibility_evidence", deepcopy(eligibility))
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
