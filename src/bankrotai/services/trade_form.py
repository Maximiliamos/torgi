"""Normalize explicit native trade-form observations; do not infer from clocks."""
from __future__ import annotations

from datetime import datetime, timezone
import re

from bankrotai.business_time import to_moscow_datetime
from bankrotai.services.source_auction_facts import exact_timing_form_receipt, source_auction_date
from bankrotai.services.source_verification_metadata import verification_value


def _label(value: object) -> str:
    return " ".join(str(value or "").casefold().replace("ё", "е").replace("_", " ").split())


def classify_trade_form(value: object) -> tuple[str, str | None, str | None, str | None]:
    """Form, direction, submission, participation. Unknown axes stay unknown."""
    name = _label(value)
    if not name:
        return "UNKNOWN", None, None, None
    # These axes are independent: an open auction can have sealed prices.
    submission = None
    participation = None
    direction = None
    if re.search(r"закрыт\w* форм\w* подач\w* (?:предложен\w* )?(?:о )?цен", name):
        submission = "CLOSED"
    elif re.search(r"открыт\w* форм\w* подач\w* (?:предложен\w* )?(?:о )?цен", name):
        submission = "OPEN"
    if re.search(r"\bна повышени\w*\b", name):
        direction = "ASCENDING"
    elif re.search(r"\bна снижени\w*\b", name):
        direction = "DESCENDING"
    if name in {"own price", "своя цена"} or "своя цена" in name and "аукцион" in name:
        kind = "OWN_PRICE"
    elif name in {"auction dutch", "dutch auction"} or re.fullmatch(r"(?:публичный )?голландский аукцион", name):
        kind, direction = "AUCTION_DUTCH", "DESCENDING"
    elif name in {"minimum price", "продажа по минимально допустимой цене"}:
        kind = "MINIMUM_PRICE"
    elif name in {"direct sale", "прямая продажа"}:
        kind = "DIRECT_SALE"
    elif name in {"notice", "сообщение о предоставлении (реализации)", "сообщение о предоставлении имущества"}:
        kind = "NOTICE"
    elif name in {"sealed bids", "закрытая форма подачи предложений", "закрытая форма подачи предложений о цене"}:
        kind, submission = "SEALED_BIDS", "CLOSED"
    elif name in {"public offer closed", "closed public offer", "закрытое публичное предложение"}:
        kind = "PUBLIC_OFFER_CLOSED"
    elif name in {"public offer", "public proposal", "публичное предложение", "продажа посредством публичного предложения", "открытое публичное предложение", "публичное предложение продавца"}:
        kind = "PUBLIC_OFFER"
    elif name in {"competition", "конкурс", "электронный конкурс", "открытый конкурс", "закрытый конкурс"}:
        kind = "COMPETITION"
    elif name in {"электронный аукцион", "аукцион в электронной форме",
                  "аукцион на повышение", "аукцион на снижение",
                  "аукцион с открытой формой представления цены",
                  "аукцион с открытой формой подачи предложений",
                  "аукцион с закрытой формой подачи предложений"}:
        kind = "AUCTION"
        if name.endswith("подачи предложений"):
            submission = "CLOSED" if "закрытой" in name else "OPEN"
    elif name in {"открытые торги посредством публичного предложения",
                  "открытые торги посредством публичного предложения (банкротство)",
                  "публичное предложение (зк рф)"}:
        kind = "PUBLIC_OFFER"
    elif name == "закрытые торги посредством публичного предложения":
        kind = "PUBLIC_OFFER_CLOSED"
    elif name in {"auction open", "open auction"} or re.match(r"^открытый аукцион(?:$| на повышени| с (?:открытой|закрытой) формой)", name):
        kind, participation = "AUCTION_OPEN", "OPEN"
    elif name in {"auction closed", "closed auction"} or re.match(r"^закрытый аукцион(?:$| на повышени| с (?:открытой|закрытой) формой)", name):
        kind, participation = "AUCTION_CLOSED", "CLOSED"
    else:
        kind = "UNKNOWN"
    return kind, direction, submission, participation


# These connectors bind the sale type to the individual native route and ID.
# Distinct routes exist for contests and public offers; no generic listing proof.
TYPED_AUCTION_HOSTS = {
    "centerr.ru": "bankrupt.centerr.ru",
    "arbbitlot.ru": "torgi.arbbitlot.ru",
    "etpu.ru": "bankrupt.etpu.ru",
}
TYPED_AUCTION_RAW_FIELDS = (
    "detail_identity_verified", "individual_lot_identity_verified",
    "detail_enrichment_status", "detail_external_id", "sale_type",
    "trade_form", "auction_type", "source_auction_process",
)


def _typed_auction_verified(source, raw: dict, receipt: dict) -> bool:
    host = TYPED_AUCTION_HOSTS.get(source.source_system)
    if not host:
        return False
    external_id = getattr(source, "external_id", "")
    match = re.fullmatch(re.escape(source.source_system) + r":auctions-([1-9][0-9]*)", external_id)
    if not match:
        return False
    url = f"https://{host}/public/auctions/lots/view/{match.group(1)}/"
    # Require exact canonical URL and matching prior/current observations. In
    # particular, a later failed, redirected or stale read cannot supply proof.
    latest = raw.get("map_auction_dates_refresh")
    if (not isinstance(latest, dict) or latest != receipt
            or receipt.get("version") != 1 or receipt.get("source_lot_id") != getattr(source, "id", None)
            or receipt.get("source_lot_id") is None
            or receipt.get("status") != "completed" or receipt.get("outcome") != "completed"
            or receipt.get("sales_deferred") is not False
            or receipt.get("conflicting_date_fields")
            or getattr(source, "lot_url", None) != url
            or any(receipt.get(key) != url for key in ("source_url", "detail_url", "requested_url"))
            or raw.get("detail_identity_verified") is not True
            or raw.get("individual_lot_identity_verified") is not True
            or raw.get("detail_enrichment_status") != "success"
            or raw.get("detail_external_id") not in (None, external_id)
            or raw.get("sale_type") not in (None, "auctions")):
        return False
    expected = "\u0430\u0443\u043a\u0446\u0438\u043e\u043d" if source.source_system != "etpu.ru" else "auction"
    if (_label(receipt.get("observed_auction_type")) != expected
            or _label(getattr(source, "auction_type", None)) != expected
            or any(raw.get(key) not in (None, "") and _label(raw[key]) != expected
                   for key in ("trade_form", "auction_type", "source_auction_process"))):
        return False
    try:
        observed = datetime.fromisoformat(receipt["checked_at_utc"])
    except (KeyError, TypeError, ValueError):
        return False
    return observed.tzinfo is not None and observed <= datetime.now(timezone.utc)


def trade_form_payload(source, *, include_auction_end: bool = True) -> dict:
    """Additive API contract backed by the exact publication, not asset siblings."""
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    receipt = exact_timing_form_receipt(source, raw)
    original = receipt.get("observed_auction_type") or getattr(source, "auction_type", None)
    kind, direction, submission, participation = classify_trade_form(original)
    if kind == "UNKNOWN" and _typed_auction_verified(source, raw, receipt):
        kind, direction, submission, participation = "AUCTION", None, None, None
    stored = getattr(source, "auction_type", None)
    stored_kind, *stored_axes = classify_trade_form(stored)
    # An older exact receipt cannot silently override an incompatible explicit
    # stored observation. Generic labels and a more specific public offer
    # subtype are not contradictions; missing axes are not negative facts.
    compatible_public_offer = {kind, stored_kind} <= {"PUBLIC_OFFER", "PUBLIC_OFFER_CLOSED"}
    compatible_auction = "AUCTION" in {kind, stored_kind} and {kind, stored_kind} <= {"AUCTION", "AUCTION_OPEN", "AUCTION_CLOSED", "AUCTION_DUTCH"}
    conflicting = bool(receipt and (
        kind != "UNKNOWN" and stored_kind != "UNKNOWN"
        and kind != stored_kind and not compatible_public_offer and not compatible_auction
        or any(a and b and a != b for a, b in zip(
            (direction, submission, participation), stored_axes
        ))
    ))
    if conflicting:
        kind, direction, submission, participation = "UNKNOWN", None, None, None
        original = stored
    checked_at = receipt.get("checked_at_utc")
    try:
        checked_at = datetime.fromisoformat(checked_at.replace("Z", "+00:00")) if isinstance(checked_at, str) else None
    except ValueError:
        checked_at = None
    verified = bool(receipt and kind != "UNKNOWN" and checked_at and checked_at.tzinfo)
    end_at = None
    # A date alone is never an exact end time. No inference from application
    # deadline or result time. Use only the matching, successful form receipt.
    if include_auction_end and verified and kind in {"AUCTION_OPEN", "AUCTION_CLOSED"} and not raw.get("date_conflicts") and not receipt.get("conflicting_date_fields"):
        value = receipt.get("auction_end_at")
        if isinstance(value, str) and ":" in value:
            start = to_moscow_datetime(source_auction_date(source, "auction_at"))
            observed_end = to_moscow_datetime(value)
            proofs = raw.get("verified_source_fields")
            proof = proofs.get("auction_at") if isinstance(proofs, dict) else None
            start_is_same_observation = bool(
                isinstance(proof, dict)
                and proof.get("sha256") == receipt["sha256"]
                and proof.get("checked_at_utc") == receipt["checked_at_utc"]
                and proof.get("source_system") == source.source_system
                and proof.get("external_id") == source.external_id
                and proof.get("value") == verification_value(getattr(source, "auction_at", None))
            )
            if start_is_same_observation and start is not None and observed_end is not None and observed_end >= start:
                end_at = observed_end
    return {
        "trade_type": kind,
        "trade_type_original": original,
        "trade_type_source": "conflicting_native_forms" if conflicting else "exact_native_receipt" if receipt else "stored_native_label" if original else None,
        "trade_type_verified": verified,
        "trade_type_checked_at": checked_at if verified else None,
        "bidding_direction": direction,
        "price_submission_type": submission,
        "participation_type": participation,
        "auction_end_at": end_at,
    }
