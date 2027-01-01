"""Auction dates belong to an exact publication, not to its shared asset."""
from datetime import datetime, timezone
import re

from bankrotai.services.linked_timing import evidence
from bankrotai.services.roseltorg_dates import confirmed_day
from bankrotai.business_time import MOSCOW, to_moscow_datetime
from bankrotai.connectors.lot_online_dates import rad_minimum_price_form
from bankrotai.services.source_verification_metadata import verification_value
from bankrotai.services.torgi_gov_normalization import GIS_NO_AUCTION_KINDS, GIS_SOURCE, gis_form_kind, gis_timing_receipt

AUCTION_DATE_FIELDS = ("application_start_at", "application_deadline", "auction_at")
TIMING_FORM_RECEIPT = "map_auction_timing_form_v1"


def exact_timing_form_receipt(source, raw: dict) -> dict:
    """A later transport/error or one sparse read cannot erase an observed form."""
    external_id = getattr(source, "external_id", None)
    if not isinstance(external_id, str) or not external_id:
        return {}
    for key in (TIMING_FORM_RECEIPT, "map_auction_dates_refresh"):
        receipt = raw.get(key)
        if (isinstance(receipt, dict) and receipt.get("source_system") == source.source_system
                and receipt.get("external_id") == external_id
                and receipt.get("status") in {"completed", "no_date_found"}
                and re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("sha256", "")))
                and isinstance(receipt.get("observed_auction_type"), str)
                and receipt["observed_auction_type"].strip()):
            return receipt
    return {}


def _application_only(source, raw, original, receipt):
    if source.source_system not in {"bidexpert.ru", GIS_SOURCE, "m-ets.ru"}:
        return None
    start = to_moscow_datetime(getattr(source, "application_start_at", None))
    end = to_moscow_datetime(getattr(source, "application_deadline", None))
    if (not start or not end or start >= end or getattr(source, "auction_at", None)
            or raw.get("date_conflicts") or receipt.get("conflicting_date_fields")):
        return None
    form = receipt.get("observed_auction_type") or getattr(source, "auction_type", None)
    if source.source_system == GIS_SOURCE:
        from bankrotai.services.torgi_gov_normalization import torgi_gov_root_identity, torgi_gov_schedule
        external_id = getattr(source, "external_id", None)
        if (not external_id or torgi_gov_root_identity(original) != external_id.removeprefix("torgi_gov:")
                or not isinstance(original.get("biddForm"), dict) or original["biddForm"].get("code") != "EK"):
            return None
        dates, _, conflicts = torgi_gov_schedule(original, external_id=external_id)
        receipt = gis_timing_receipt(GIS_SOURCE, external_id, raw)
        for field, expected in (("application_start_at", start), ("application_deadline", end)):
            observed = to_moscow_datetime(receipt.get("fields", {}).get(field))
            if (dates[field] or observed) != expected or (observed and observed != expected):
                return None
        if conflicts or dates["auction_at"] or receipt.get("conflicts") or receipt.get("fields", {}).get("auction_at"):
            return None
        form = original["biddForm"].get("name")
    if form == "Электронный конкурс" and source.source_system in {"bidexpert.ru", GIS_SOURCE}:
        return "competition"
    if source.source_system == "m-ets.ru" and form in {"Аукцион на повышение «Своя цена»", "Аукцион «Своя цена»"}:
        return "own_price"
    return None



def _utpl_verified_public_offer(source, raw: dict) -> bool:
    """Recover a missing form only from an exact, previously parsed native lot.

    A UTPL public-offer URL is a first-party typed endpoint. Require the exact
    start and end receipt and both value-bound proofs, not a title or a
    guessed missing auction time.
    """
    if (source.source_system != "utpl.ru" or getattr(source, "auction_at", None) is not None
            or not raw.get("individual_lot_identity_verified") or not raw.get("detail_identity_verified")
            or raw.get("date_conflicts")):
        return False
    external_id = getattr(source, "external_id", None)
    if not isinstance(external_id, str) or not re.fullmatch(r"utpl\.ru:public-offers-\d+", external_id):
        return False
    receipt = raw.get("map_auction_dates_refresh")
    if (not isinstance(receipt, dict) or receipt.get("source_system") != "utpl.ru"
            or receipt.get("external_id") != external_id or receipt.get("status") != "completed"
            or receipt.get("conflicting_date_fields")
            or not re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("sha256", "")))
            or not isinstance(receipt.get("observed_fields"), list)
            or not {"application_start_at", "application_deadline"}.issubset(receipt["observed_fields"])):
        return False
    proofs = raw.get("verified_source_fields")
    if not isinstance(proofs, dict):
        return False
    from bankrotai.connectors.etp_sources.utpl_contract import canonical_detail_identity, UtplLotSchemaError
    for field in ("application_start_at", "application_deadline"):
        value = getattr(source, field, None)
        proof = proofs.get(field)
        if (value is None or not isinstance(proof, dict) or proof.get("source_system") != "utpl.ru"
                or proof.get("external_id") != external_id or proof.get("sha256") != receipt["sha256"]
                or proof.get("value") != verification_value(value) or not isinstance(proof.get("source_url"), str)):
            return False
        try:
            sale_type, _, canonical = canonical_detail_identity(proof["source_url"])
        except (UtplLotSchemaError, ValueError):
            return False
        if sale_type != "public-offers" or canonical != external_id:
            return False
    start = to_moscow_datetime(getattr(source, "application_start_at", None))
    end = to_moscow_datetime(getattr(source, "application_deadline", None))
    return start is not None and end is not None and start <= end


def auction_timing_kind(source) -> str:
    if source is None:
        return "unknown"
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    original_value = raw.get("raw")
    original = original_value if isinstance(original_value, dict) else {}
    linked = evidence(source).get("kind") if source.source_system != "roseltorg.ru" else None
    if linked in {"sealed_bids", "minimum_price", "public_offer", "auction", "notice", "competition"}:
        return linked
    external_id = getattr(source, "external_id", None)
    form_receipt = exact_timing_form_receipt(source, raw)
    if source.source_system == "akosta.info" and (form_receipt.get("observed_auction_type") or getattr(source, "auction_type", None)) == "sealed_bids":
        from bankrotai.connectors.etp_sources.akosta import sealed_form
        proof = raw.get("akosta_sealed_timing_v1")
        identity = re.fullmatch(r"akosta\.info:(\d+-ОАЗФ):(\d+):[0-9A-Fa-f]{24,128}", external_id or "")
        start = to_moscow_datetime(getattr(source, "application_start_at", None))
        end = to_moscow_datetime(getattr(source, "application_deadline", None))
        if (identity and isinstance(proof, dict) and proof.get("external_id") == external_id
                and proof.get("native_notice") == identity[1] and proof.get("native_lot") == int(identity[2])
                and sealed_form(str(proof.get("lot_form"))) and sealed_form(str(proof.get("notice_form")))
                and not getattr(source, "auction_at", None) and not raw.get("date_conflicts")
                and start and end and start < end
                and start == to_moscow_datetime(proof.get("start"))
                and end == to_moscow_datetime(proof.get("deadline"))):
            result = to_moscow_datetime(proof.get("result_at"))
            if result and result >= end:
                return "sealed_bids"
        return "unknown"
    if kind := _application_only(source, raw, original, form_receipt):
        return kind
    if source.source_system == GIS_SOURCE:
        official_kind = gis_timing_receipt(source.source_system, external_id, raw).get("kind")
        if official_kind in GIS_NO_AUCTION_KINDS or official_kind == "auction":
            return official_kind
        official_kind = gis_form_kind(original.get("biddForm"))
        if official_kind is not None:
            return official_kind
    from bankrotai.services.direct_sale import direct_sale
    refreshed_type = form_receipt.get("observed_auction_type")
    if direct_sale(source, raw, original, refreshed_type):
        return "direct_sale"
    if source.source_system == "lot-online.ru" and (
        rad_minimum_price_form(refreshed_type)
        or (not refreshed_type and _scoped_identity(source, raw, 4)
            and rad_minimum_price_form(raw.get("auction_type")))
    ):
        return "minimum_price"
    values = ((refreshed_type,) if refreshed_type else
              (source.auction_type, raw.get("trade_form"), raw.get("source_auction_process"), original.get("biddForm")))
    names: list[str] = []
    for value in values:
        if isinstance(value, dict):
            names.extend(str(value.get(key) or "") for key in ("code", "name", "title"))
        elif value:
            names.append(str(value))
    text = " ".join(names).casefold()
    # This exact official sale form is an application notice, not an
    # auction. Mirrors may publish only the name, without the GIS IPS code.
    if any(re.fullmatch(r"сообщение\s+о\s+предоставлении\s*\(реализации\)", name.strip(), re.I)
           for name in names):
        return "notice"
    if any(re.fullmatch(r"продажа\s+по\s+минимально\s+допустимой\s+цене", name.strip(), re.I)
           for name in names):
        return "minimum_price"
    compact = re.sub(r"[\s_-]", "", text)
    if (re.search(r"публичн\w*\s+предлож", text)
            or any(term in compact for term in ("publicoffer", "publicproposal", "pubproposal"))):
        return "public_offer"
    if not text.strip() and _utpl_verified_public_offer(source, raw):
        return "public_offer"
    return "auction" if "аукцион" in text or "auction" in compact or "конкурс" in text else "unknown"


def update_akosta_sealed_timing(row, detail, detail_raw, observed, raw):
    if row.source_system == "akosta.info":
        # The result meeting is a separate native fact, not an auction clock.
        # Retain only the fresh exact-publication proof bound to stored dates.
        if (auction_timing_kind(detail) == "sealed_bids" and not row.auction_at
                and to_moscow_datetime(row.application_start_at) == observed.get("application_start_at")
                and to_moscow_datetime(row.application_deadline) == observed.get("application_deadline")):
            raw["akosta_sealed_timing_v1"] = detail_raw["akosta_sealed_timing_v1"]
        else:
            raw.pop("akosta_sealed_timing_v1", None)


def source_price_checked_at(source, field, displayed_value):
    """A date/status refresh is not a new independent price observation."""
    if source is None or field not in {"start_price", "current_price"} or displayed_value is None:
        return None
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    proof = (raw.get("verified_source_fields") or {}).get(field) or {}
    if (not re.fullmatch(r"[a-f0-9]{64}", str(proof.get("sha256", "")))
            or "value" not in proof or proof["value"] != verification_value(getattr(source, field))
            or proof["value"] != verification_value(displayed_value)):
        return None
    try:
        checked = datetime.fromisoformat(proof.get("checked_at_utc", ""))
    except (TypeError, ValueError):
        return None
    return checked.astimezone(timezone.utc) if checked.tzinfo is not None else None


def _scoped_identity(source, raw, minimum_version):
    version = raw.get("detail_enrichment_version")
    return (isinstance(version, int) and version >= minimum_version
            and raw.get("detail_identity_verified") is True
            and raw.get("detail_external_id") == source.external_id)


def trusted_preview_raw(source) -> dict:
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    if source.source_system == "torgi-russia.ru" and not _scoped_identity(source, raw, 7):
        # Older enrichment globally scanned recommendations for preview links
        # and images. Keep that history, but do not show it as this lot's media.
        return {}
    if source.source_system == "bidexpert.ru":
        gallery = raw.get("bidexpert_gallery_v1")
        if isinstance(gallery, dict):
            if gallery.get("source_system") != source.source_system or gallery.get("external_id") != source.external_id:
                return {key: value for key, value in raw.items() if key != "image_urls"}
            urls = gallery.get("image_urls")
            if isinstance(urls, list) and all(isinstance(url, str) for url in urls):
                return {**raw, "image_urls": urls}
    return raw


def _newer_timing_proof(raw: dict, field: str, value) -> bool:
    # A later independently verified repair can supersede a previous detail
    # conflict. An old proof or a proof without its exact value cannot.
    proofs = raw.get("verified_source_fields")
    proof = proofs.get(field) if isinstance(proofs, dict) else None
    if (value is None or not isinstance(proof, dict)
            or proof.get("value") != verification_value(value)
            or not re.fullmatch(r"[a-f0-9]{64}", str(proof.get("sha256", "")))):
        return False
    try:
        checked = datetime.fromisoformat(proof["checked_at_utc"])
        observed = datetime.fromisoformat(raw.get("detail_fetched_at") or raw["ingestion_observed_at"])
        return checked.tzinfo is not None and observed.tzinfo is not None and checked > observed
    except (KeyError, TypeError, ValueError):
        return False


def source_auction_date(source, field: str) -> datetime | None:
    if source is None:
        return None
    value = getattr(source, field, None)
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    receipt = exact_timing_form_receipt(source, raw)
    if source.source_system == "torgi-russia.ru" and _scoped_identity(source, raw, 8):
        blocked = field in (raw.get("date_conflicts") or []) or (
            field == "auction_at" and raw.get("auction_at_applicable") is False
        )
        if blocked and not _newer_timing_proof(raw, field, value):
            return None
    external_id = getattr(source, "external_id", None)
    if source.source_system == GIS_SOURCE:
        exact = gis_timing_receipt(source.source_system, external_id, raw)
        if field in (exact.get("conflicts") or ()):
            # A contradictory exact-source clock is not a verified observation
            # even if a legacy non-null value remains in storage for review.
            return None
        if field == "auction_at" and auction_timing_kind(source) in GIS_NO_AUCTION_KINDS:
            return None
        if field == "auction_at" and value is None and not raw.get("date_conflicts"):
            from bankrotai.services.torgi_gov_normalization import torgi_gov_root_identity, torgi_gov_schedule
            payload = raw.get("raw")
            if (isinstance(payload, dict) and isinstance(payload.get("biddForm"), dict)
                    and payload["biddForm"].get("code") == "EK" and external_id
                    and torgi_gov_root_identity(payload) == external_id.removeprefix("torgi_gov:")):
                clocks, _, conflicts = torgi_gov_schedule(payload, external_id=external_id)
                end = to_moscow_datetime(getattr(source, "application_deadline", None))
                if not conflicts and end and end == clocks["application_deadline"]:
                    value = clocks[field]
    if field == "auction_at" and auction_timing_kind(source) == "notice":
        return None
    if (field == "auction_at" and source.source_system == "lot-online.ru"
            and auction_timing_kind(source) == "minimum_price"):
        return None
    if (field == "auction_at" and source.source_system == "torgi-russia.ru"
            and auction_timing_kind(source) == "public_offer"):
        return None
    if (field == "auction_at" and isinstance(receipt, dict)
            and receipt.get("source_system") == source.source_system
            and isinstance(external_id, str) and external_id
            and receipt.get("external_id") == external_id
            and receipt.get("status") in {"completed", "no_date_found"}
            and receipt.get("auction_at_applicable") is False
            and auction_timing_kind(source) in {"public_offer", "minimum_price", "sealed_bids", "notice"}):
        return None
    if source.source_system in {"lot-online.ru", "torgi-russia.ru"} and value is not None:
        raw = source.raw_data if isinstance(source.raw_data, dict) else {}
        proofs = raw.get("verified_source_fields")
        proof = proofs.get(field) if isinstance(proofs, dict) else {}
        proven = bool(isinstance(proof, dict) and re.fullmatch(r"[a-f0-9]{64}", str(proof.get("sha256", "")))
                      and proof.get("checked_at_utc")
                      and ("value" not in proof or proof["value"] == verification_value(value)))
        if source.source_system == "lot-online.ru":
            scoped = _scoped_identity(source, raw, 4) and field in (raw.get("detail_observed_fields") or [])
        else:
            local_value = to_moscow_datetime(value)
            exact_detail = (_scoped_identity(source, raw, 7)
                            and isinstance(raw.get(field), str))
            detail_clock = to_moscow_datetime(raw.get(field)) if exact_detail else None
            catalogue = raw.get("catalogue_date_evidence")
            catalogue_fields = catalogue.get("fields") if isinstance(catalogue, dict) else None
            catalogue_clock = to_moscow_datetime(catalogue_fields.get(field)) if (
                isinstance(catalogue, dict) and isinstance(catalogue_fields, dict) and catalogue.get("version") == 1
                and catalogue.get("external_id") == source.external_id
            ) else None
            # A scoped catalogue row can fill a genuine gap without waiting
            # for detail. Disagreement remains a review case, not a new fact.
            scoped = (local_value is not None and local_value in {detail_clock, catalogue_clock}
                      and (detail_clock is None or catalogue_clock is None or detail_clock == catalogue_clock))
        if not proven and not scoped:
            # Legacy enrichment could read recommendation timelines. Keep
            # historical values in storage, but do not present them as facts.
            return None
    clock = to_moscow_datetime(value) or to_moscow_datetime(evidence(source).get(field))
    if not clock and source.source_system == "torgi-russia.ru":
        from bankrotai.services.direct_sale import verified_vtb_clock
        return to_moscow_datetime(verified_vtb_clock(source, field))
    return clock


def has_public_offer_period(source) -> bool:
    """Some confirmed procedures only publish an application period."""
    if auction_timing_kind(source) not in {"public_offer", "minimum_price", "sealed_bids", "notice", "competition", "own_price"}:
        return False
    start = source_auction_date(source, "application_start_at")
    deadline = source_auction_date(source, "application_deadline")
    return start is not None and deadline is not None and start <= deadline


def clock_outcome(detail, observed):
    if observed:
        return "completed"
    raw = detail.raw_data or {}
    if detail.source_system == "lot-online.ru" and raw.get("linked_date_outcome") == "sales_access_denied":
        return "source_access_error"
    return "no_date_found"


def required_gap(source):
    """Same required clocks as the active-sales dashboard, including linked proof."""
    kind = auction_timing_kind(source)
    if kind == "direct_sale":
        return False
    if source.source_system == "cdtrf.ru" and needs_date_refresh(source):
        return True
    return ((source_auction_date(source, "application_start_at") is None and not confirmed_day(source))
            or source_auction_date(source, "application_deadline") is None
            or (kind == "auction" and source_auction_date(source, "auction_at") is None))


def needs_date_refresh(source) -> bool:
    if auction_timing_kind(source) == "direct_sale":
        return False
    deadline = source_auction_date(source, "application_deadline")
    auction = source_auction_date(source, "auction_at")
    # A Dutch auction has separate starts for successive application periods.
    if (source.source_system == "cdtrf.ru" and auction and deadline and auction < deadline
            and (now := to_moscow_datetime(datetime.now(timezone.utc))) and auction < now):
        return True
    return (deadline is None or auction is None) and not has_public_offer_period(source)


def unverified_auction_fields(source) -> list[str]:
    return [field for field in AUCTION_DATE_FIELDS
            if source is not None and getattr(source, field, None) is not None
            and source_auction_date(source, field) is None]


def business_datetime_iso(value: datetime | None) -> str | None:
    local = to_moscow_datetime(value)
    return local.replace(tzinfo=MOSCOW).isoformat() if local is not None else None
