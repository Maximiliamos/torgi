"""Preserve positive facts from a verified card already read by the scheduled wave."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re

from sqlalchemy import select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import log_action
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.geo_cadastral_retention import retain_verified_cadastral_point
from bankrotai.services.property_address_evidence import property_address_precision
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
from bankrotai.services.sale_evidence import digest
from bankrotai.services.source_eligibility_evidence import FLAG, PROOF
from bankrotai.services.source_verification_metadata import verification_value


EXACT_PRICE_KIND = "bidexpert_exact_initial_price"
EXACT_LEASE_KIND = "bidexpert_exact_lease"
GIS_PRICE_KIND = "bidexpert_verified_gis_initial_price"
GALLERY = "bidexpert_gallery_v1"


def _is_newer_than_fetch(timestamp, fetched_at):
    return timestamp is not None and (timestamp if timestamp.tzinfo else timestamp.replace(
        tzinfo=timezone.utc)) > fetched_at


def _trusted_detail(detail):
    source = detail.source_system
    raw = detail.raw_data or {}
    match = re.fullmatch(r"bidexpert:([0-9]{1,20})", detail.external_id)
    if source != "bidexpert.ru" or not match or detail.detail_level != "detail":
        return False
    url = f"https://bidexpert.ru/bids/lot/?n={match[1]}"
    return (detail.source_url == url == detail.lot_url
            and raw.get("detail_identity_verified") is True
            and raw.get("detail_external_id") == detail.external_id
            and raw.get("source") == "bidexpert_detail_html")


def _official_price(session, source, projection, detail):
    """Only the same official auction may supply an absent initial price."""
    from bankrotai.services.bidexpert_gis_evidence import KEY, bidexpert_target, corroborated_gis_schedule

    target = bidexpert_target(source)
    raw = detail.raw_data or {}
    if (not target or raw.get(KEY) != (source.raw_data or {}).get(KEY)
            or raw.get("initial_price_state") not in {"zero", "absent"}
            or source.is_archived or projection.is_archived or source.start_price is not None
            or projection.start_price is not None):
        return None
    official = session.scalar(select(SourceLot).where(
        SourceLot.source_system == "torgi.gov.ru", SourceLot.external_id == target,
        SourceLot.is_active.is_(True), SourceLot.is_archived.is_(False)))
    if not official or not official.processed_lot_id or not official.start_price:
        return None
    peer = session.get(ProcessedLot, official.processed_lot_id)
    original = (official.raw_data or {}).get("raw")
    if (not peer or peer.external_id != target or peer.source_system != official.source_system
            or peer.start_price != official.start_price or not isinstance(original, dict)
            or original.get("typeTransaction") != "sale" or original.get("currency") not in (None, "RUB")
            or not corroborated_gis_schedule(source, official, bid_projection=projection, gis_projection=peer, for_price=True)):
        return None
    from decimal import InvalidOperation
    try:
        price = Decimal(str(original.get("priceMin")))
        if (not price.is_finite() or not 0 < price < 10**13 or price != official.start_price
                or price != price.quantize(Decimal("0.01"))
                or any(Decimal(str(original[k])) != price for k in ("initialPrice", "startPrice")
                       if original.get(k) is not None)):
            return None
    except InvalidOperation:
        return None
    return price, {"official_external_id": target, "official_url": official.source_url or official.lot_url,
                   "official_field": "priceMin", "evidence_kind": GIS_PRICE_KIND}


def apply_bidexpert_card_facts(session, *, source_id, detail, fetched_at, run_id):
    """Update narrowly scoped evidence; never infer closure or overwrite a pin."""
    if not _trusted_detail(detail) or fetched_at.tzinfo is None:
        return set()
    age = datetime.now(timezone.utc) - fetched_at
    if not -timedelta(seconds=5) <= age <= timedelta(hours=12):
        return set()
    source = session.scalar(select(SourceLot).where(SourceLot.id == source_id).with_for_update())
    if source is None or (source.source_system, source.external_id) != (detail.source_system, detail.external_id):
        return set()
    if (source.source_url or source.lot_url) != detail.source_url:
        return set()
    projection = session.scalar(select(ProcessedLot).where(
        ProcessedLot.id == source.processed_lot_id,
        ProcessedLot.source_system == source.source_system, ProcessedLot.external_id == source.external_id,
    ).with_for_update())
    if projection is None:
        return set()
    # A user decision is independent of the provider's price and sale type.
    # Preserve it and keep the existing protection for location.
    reviewed = projection.review_status is not None
    old = source.raw_data or {}
    if any(_is_newer_than_fetch(value, fetched_at) for value in (
        source.last_seen_at, parse_timestamp(old.get("ingestion_observed_at")),
    )):
        return set()
    raw = dict(old)
    detail_raw = detail.raw_data
    changes = {}
    evidence = {"source_system": source.source_system, "external_id": source.external_id,
                "source_url": detail.source_url, "checked_at_utc": fetched_at.isoformat()}
    forest = detail_raw.get("forest_use_only") is True
    fraction = re.match(
        r"^\s*(\d+)\s*/\s*(\d+)\s+дол(?:я|и|ей)\s+в\s+праве\s+общей\s+долевой\s+собственности\b",
        detail.title or "", re.I,
    )
    share = bool(fraction and 0 < int(fraction[1]) < int(fraction[2]) and not is_sale_real_estate_lot(detail))
    if detail_raw.get("typeTransaction") == "LEASE" or forest or share:
        reason = "bidexpert_forest_use" if forest else EXACT_LEASE_KIND
        if share and not forest and detail_raw.get("typeTransaction") != "LEASE":
            reason = "bidexpert_exact_share"
        previous = raw.get(PROOF) or {}
        if ((raw.get(FLAG) is not False or previous.get("reason") != reason)
                and not _is_newer_than_fetch(parse_timestamp(previous.get("checked_at_utc")), fetched_at)):
            proof = {**evidence, "reason": reason, "value": False}
            changes[FLAG] = {"before": raw.get(FLAG), "after": False}
            raw.update({FLAG: False, PROOF: {**proof, "sha256": digest(proof)}})
    elif is_sale_real_estate_lot(detail) and raw.get(FLAG) is not False:
        proofs = dict(raw.get("verified_source_fields") or {})
        previous_price = proofs.get("start_price") or {}
        observed = detail.start_price
        origin = {"evidence_kind": EXACT_PRICE_KIND}
        if observed is None and (fallback := _official_price(session, source, projection, detail)):
            observed, origin = fallback
        if observed is not None and not _is_newer_than_fetch(parse_timestamp(previous_price.get("checked_at_utc")), fetched_at):
            price = Decimal(str(observed))
            if (price.is_finite() and 0 < price < Decimal("10000000000000")
                    and projection.start_price in {None, price} and source.start_price in {None, price}
                    and (projection.start_price is None or source.start_price is None)):
                changes["start_price"] = {"before": verification_value(projection.start_price),
                                          "after": verification_value(price)}
                projection.start_price = source.start_price = price
                proof = {**evidence, **origin, "value": verification_value(price)}
                proofs["start_price"] = {**proof, "sha256": digest(proof)}
                raw["verified_source_fields"] = proofs
        # For an already located card, fill only a missing display address
        # corroborated by the same sole cadastral identity. Leave manual or
        # ambiguous assets and every existing coordinate untouched.
        cadastre = detail.cadastral_number
        address = detail.address
        if (not reviewed and property_address_precision(address) > 1 and cadastre and detail_raw.get("cadastral_numbers") == [cadastre]
                and projection.cadastral_number == source.cadastral_number == cadastre
                and set(projection.cadastral_numbers or [cadastre]) == {cadastre}
                and all(previous == address or property_address_precision(previous) <= 1
                        for previous in (projection.address, source.address))
                and (projection.address != address or source.address != address)
                and retain_verified_cadastral_point(session, projection, previous_cadastral_number=cadastre)):
            changes["address"] = {"before": projection.address, "after": address}
            projection.address = source.address = address
            projection.needs_geo_check = True
            projection.geo_input_hash = None
    # The validated gallery belongs to the exact publication even if the
    # detail contains too little property text to classify a price or address.
    if raw.get(FLAG) is not False:
        gallery = detail_raw.get(GALLERY)
        if isinstance(gallery, dict) and (gallery.get("source_system"), gallery.get("external_id")) == (
            source.source_system, source.external_id,
        ) and gallery.get("image_urls") and not (isinstance(raw.get(GALLERY), dict)
                and raw[GALLERY].get("image_urls")
                and raw[GALLERY].get("source_system") == source.source_system
                and raw[GALLERY].get("external_id") == source.external_id):
            raw[GALLERY] = {**gallery, "checked_at_utc": evidence["checked_at_utc"]}
            changes[GALLERY] = {"before": 0, "after": len(gallery["image_urls"])}
    if changes:
        source.raw_data = raw
        log_action(session, "system", "bidexpert_exact_card_facts", "lot", str(projection.id), {
            **evidence, "run_id": run_id, "changes": changes,
        })
        session.flush()
    return set(changes)


def retained_exact_initial_price(source, normalized):
    """A missing catalogue amount must not erase a verified exact price."""
    if (source is None or normalized.source_system != "bidexpert.ru" or normalized.detail_level == "detail"
            or source.source_system != normalized.source_system or source.external_id != normalized.external_id
            or source.start_price is None or normalized.start_price is not None
            or (source.source_url or source.lot_url) != (normalized.source_url or normalized.lot_url)):
        return None
    proof = ((source.raw_data or {}).get("verified_source_fields") or {}).get("start_price") or {}
    if (isinstance(proof, dict)
            and proof.get("sha256") == digest({key: value for key, value in proof.items() if key != "sha256"})
            and proof.get("evidence_kind") in {EXACT_PRICE_KIND, GIS_PRICE_KIND}
            and proof.get("source_system") == source.source_system
            and proof.get("external_id") == source.external_id
            and proof.get("source_url") == (source.source_url or source.lot_url)
            and proof.get("value") == verification_value(source.start_price)):
        return source.start_price
    return None
