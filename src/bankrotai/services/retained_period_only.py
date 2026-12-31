"""Retain a verified period-only clock contract through later transport errors."""
from datetime import datetime
import re

from bankrotai.services.source_verification_metadata import verification_value


def retained_period_only(row, raw, latest):
    if row.source_system not in {"nistp.ru", "m-ets.ru"} or row.auction_at is not None:
        return False
    form = {"nistp.ru": "Публичное предложение",
            "m-ets.ru": "Открытые торги посредством публичного предложения"}[row.source_system]
    if row.auction_type != form or raw.get("date_conflicts"):
        return False
    prior = raw.get("map_auction_timing_form_v1")
    if not isinstance(prior, dict):
        return False
    for receipt in (latest, prior):
        if (receipt.get("version") != 1 or receipt.get("source_system") != row.source_system
                or receipt.get("external_id") != row.external_id or receipt.get("source_lot_id") != row.id
                or receipt.get("conflicting_date_fields")):
            return False
    if (latest.get("status") != "error" or latest.get("outcome") != "source_access_error"
            or latest.get("observed_fields") or latest.get("observed_auction_type")
            or prior.get("status") != "completed" or prior.get("outcome") != "completed"
            or prior.get("observed_auction_type") != form or prior.get("auction_at_applicable") is not False
            or prior.get("not_applicable_date_fields") != ["auction_at"]
            or not isinstance(prior.get("observed_fields"), list)
            or set(prior["observed_fields"]) != {"application_start_at", "application_deadline"}
            or not re.fullmatch(r"[a-f0-9]{64}", str(prior.get("sha256") or ""))):
        return False
    try:
        earlier, later = (datetime.fromisoformat(r["checked_at_utc"]) for r in (prior, latest))
        if not earlier.tzinfo or not later.tzinfo or earlier >= later:
            return False
        if not row.application_start_at or not row.application_deadline or row.application_start_at >= row.application_deadline:
            return False
    except (KeyError, TypeError, ValueError):
        return False
    proofs = raw.get("verified_source_fields")
    if not isinstance(proofs, dict):
        return False
    for field in ("application_start_at", "application_deadline"):
        proof = proofs.get(field)
        if (not isinstance(proof, dict) or proof.get("source_system") != row.source_system
                or proof.get("external_id") != row.external_id or proof.get("sha256") != prior["sha256"]
                or proof.get("value") != verification_value(getattr(row, field))
                or proof.get("source_url") != prior.get("detail_url")
                or not proof.get("source_url")):
            return False
    return True
