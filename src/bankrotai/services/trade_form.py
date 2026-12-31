"""Normalize explicit native trade-form observations; do not infer from clocks."""
from __future__ import annotations

from datetime import datetime
import re

from bankrotai.business_time import to_moscow_datetime
from bankrotai.services.source_auction_facts import exact_timing_form_receipt, source_auction_date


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
    elif name in {"auction open", "open auction"} or re.match(r"^открытый аукцион(?:$| на повышени| с (?:открытой|закрытой) формой)", name):
        kind, participation = "AUCTION_OPEN", "OPEN"
    elif name in {"auction closed", "closed auction"} or re.match(r"^закрытый аукцион(?:$| на повышени| с (?:открытой|закрытой) формой)", name):
        kind, participation = "AUCTION_CLOSED", "CLOSED"
    else:
        kind = "UNKNOWN"
    return kind, direction, submission, participation


def trade_form_payload(source) -> dict:
    """Additive API contract backed by the exact publication, not asset siblings."""
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    receipt = exact_timing_form_receipt(source, raw)
    original = receipt.get("observed_auction_type") or getattr(source, "auction_type", None)
    kind, direction, submission, participation = classify_trade_form(original)
    checked_at = receipt.get("checked_at_utc")
    try:
        checked_at = datetime.fromisoformat(checked_at.replace("Z", "+00:00")) if isinstance(checked_at, str) else None
    except ValueError:
        checked_at = None
    verified = bool(receipt and kind != "UNKNOWN" and checked_at and checked_at.tzinfo)
    end_at = None
    # A date alone is never an exact end time. No inference from application
    # deadline or result time. Use only the matching, successful form receipt.
    if verified and kind in {"AUCTION_OPEN", "AUCTION_CLOSED"} and not raw.get("date_conflicts") and not receipt.get("conflicting_date_fields"):
        value = receipt.get("auction_end_at")
        if isinstance(value, str) and ":" in value:
            start = to_moscow_datetime(source_auction_date(source, "auction_at"))
            observed_end = to_moscow_datetime(value)
            if start is not None and observed_end is not None and observed_end >= start:
                end_at = observed_end
    return {
        "trade_type": kind,
        "trade_type_original": original,
        "trade_type_source": "exact_native_receipt" if receipt else "stored_native_label" if original else None,
        "trade_type_verified": verified,
        "trade_type_checked_at": checked_at if verified else None,
        "bidding_direction": direction,
        "price_submission_type": submission,
        "participation_type": participation,
        "auction_end_at": end_at,
    }

