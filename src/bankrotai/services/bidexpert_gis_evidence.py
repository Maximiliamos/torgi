"""Display-only links between exact BidExpert and official GIS publications."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from bankrotai.business_time import MOSCOW, to_moscow_datetime
from bankrotai.services.linked_timing import GIS, form_kind

KEY = "bidexpert_gis_publication_v1"
NAVIGATION_KEY = "bidexpert_gis_navigation_v1"
_FIELDS = ("application_start_at", "application_deadline", "auction_at")
_BID_ID = re.compile(r"bidexpert:[0-9]{1,20}")
_GIS_ID = re.compile(r"torgi_gov:([0-9]{20})_([1-9][0-9]{0,5})")
_CAD = re.compile(r"[0-9]{1,2}:[0-9]{1,2}:[0-9]{4,10}:[0-9]+")
_EXPLICIT_TIME = re.compile(r"(?:Z|[+-][0-9]{2}:?[0-9]{2}|\(МСК(?:[+-][0-9]{1,2})?\))$", re.I)


def _raw(row) -> dict:
    return row.raw_data if isinstance(row.raw_data, dict) else {}


def gis_identity(external_id: Any) -> tuple[str, str] | None:
    match = _GIS_ID.fullmatch(external_id) if isinstance(external_id, str) else None
    return (match[1], match[2]) if match else None


def _assets(values: Any) -> frozenset[str]:
    if not isinstance(values, list) or not values or len(values) > 100:
        return frozenset()
    if any(not isinstance(value, str) or not _CAD.fullmatch(value) for value in values):
        return frozenset()
    return frozenset(values)


def make_bidexpert_gis_receipt(
    bidexpert_id: str, gis_native_id: str | None, cadastres: list[str],
    clocks: dict[str, datetime | None], *, conflicts: set[str], auction_type: str | None,
    declared_zone: str | None,
) -> dict | None:
    """Called only for a card-scoped provider link on an exact detail page."""
    target = f"torgi_gov:{gis_native_id}"
    assets = _assets(cadastres)
    if (not _BID_ID.fullmatch(bidexpert_id) or not gis_identity(target) or not assets or conflicts
            or declared_zone not in {None, "moscow", "utc"}
            or not auction_type or form_kind({"name": auction_type}) != "auction"
            or not all(clocks.get(field) is not None for field in _FIELDS)):
        return None
    return {
        "bidexpert_id": bidexpert_id, "gis_id": target, "cadastral_numbers": sorted(assets),
        "wall_clocks": {field: value.isoformat() for field, value in clocks.items() if value is not None},
        "declared_zone": declared_zone,
    }


def bidexpert_gis_notice(raw: dict, source_system: str, external_id: str) -> str | None:
    """Indexed reverse lookup key; not evidence of a match by itself."""
    receipt = raw.get(KEY)
    if (source_system != "bidexpert.ru" or not isinstance(receipt, dict)
            or receipt.get("bidexpert_id") != external_id or not _BID_ID.fullmatch(external_id)):
        return None
    target = gis_identity(receipt.get("gis_id"))
    return target[0] if target else None


def preserve_bidexpert_notice(
    explicit: str | None, raw: dict, source_system: str, external_id: str, previous,
) -> str | None:
    """A mirror link must not overwrite another independently observed notice."""
    if explicit or source_system != "bidexpert.ru":
        return explicit
    if previous is not None and previous.notice_number and previous.notice_number != bidexpert_gis_notice(
        _raw(previous), source_system, external_id,
    ):
        return previous.notice_number
    return bidexpert_gis_notice(raw, source_system, external_id)


def bidexpert_target(row) -> str | None:
    raw = _raw(row)
    notice = bidexpert_gis_notice(raw, row.source_system, row.external_id)
    # The index must reflect this same observation, never an independent,
    # contradictory notice value already present in the source row.
    if notice and row.notice_number == notice:
        return raw[KEY]["gis_id"]
    return None


def native_navigation_observation(raw: dict, external_id: str | None = None) -> tuple[bool, dict | None]:
    """Read only the exact card's navigation reference, not its sale facts."""
    if raw.get("source") != "bidexpert_detail_html" or raw.get("detail_enrichment_status") != "success":
        return False, None
    endpoint = raw.get("raw_endpoint")
    match = re.fullmatch(r"https://bidexpert[.]ru/bids/lot/[?]n=([0-9]{1,20})", endpoint) if isinstance(endpoint, str) else None
    if not match:
        return False, None
    exact_id = f"bidexpert:{match[1]}"
    if external_id is not None and external_id != exact_id:
        return False, None
    target = f"torgi_gov:{raw.get('geo_gis_lot_id')}"
    return True, ({"bidexpert_id": exact_id, "gis_id": target} if gis_identity(target) else None)


def bidexpert_official_source_url(row) -> str | None:
    """Expose the exact source reference without certifying a sale merge."""
    if row.source_system != "bidexpert.ru" or not _BID_ID.fullmatch(row.external_id or ""):
        return None
    bid_url = f"https://bidexpert.ru/bids/lot/?n={row.external_id.split(':')[1]}"
    if (row.source_url or row.lot_url) != bid_url:
        return None
    raw = _raw(row)
    if NAVIGATION_KEY in raw:
        nav = raw[NAVIGATION_KEY]
    elif raw.get("source") == "bidexpert_detail_html":
        # Compatibility for exact detail rows stored before navigation had
        # its own typed receipt. Never use a catalogue or an attachment URL.
        _, nav = native_navigation_observation(raw, row.external_id)
    else:
        nav = {"bidexpert_id": row.external_id, "gis_id": bidexpert_target(row)}
    identity = gis_identity(nav.get("gis_id")) if isinstance(nav, dict) and nav.get("bidexpert_id") == row.external_id else None
    if not identity:
        return None
    return f"https://torgi.gov.ru/new/public/lots/lot/{identity[0]}_{identity[1]}/(lotInfo:info)?fromRec=false"


def _exact_gis_price_clock(gis, raw, field, value):
    """Use a bound detail receipt only for omitted catalogue timestamps."""
    receipt = raw.get("map_auction_dates_refresh")
    proofs = raw.get("verified_source_fields")
    proof = proofs.get(field) if isinstance(proofs, dict) else None
    if not isinstance(receipt, dict) or not isinstance(proof, dict) or not isinstance(value, datetime):
        return False
    url = gis.source_url or gis.lot_url
    return (receipt.get("status") == "completed" and not receipt.get("conflicting_date_fields")
            and receipt.get("source_lot_id") == gis.id and receipt.get("processed_lot_id") == gis.processed_lot_id
            and receipt.get("detail_url") == url and field in (receipt.get("observed_fields") or ())
            and proof.get("evidence_kind") == "parsed_exact_source_dates"
            and proof.get("value") == value.isoformat() and bool(receipt.get("checked_at_utc"))
            and proof.get("checked_at_utc") == receipt.get("checked_at_utc")
            and bool(re.fullmatch(r"[a-f0-9]{64}", str(proof.get("sha256"))))
            and proof.get("sha256") == receipt.get("sha256")
            and all(item.get("source_system") == gis.source_system and item.get("external_id") == gis.external_id
                    and item.get("source_url") == url for item in (receipt, proof)))


def _gis_schedule(gis, *, for_price=False) -> dict[str, datetime] | None:
    from bankrotai.services.source_auction_facts import source_auction_date
    from bankrotai.services.torgi_gov_normalization import torgi_gov_schedule

    identifier = gis_identity(gis.external_id)
    raw = _raw(gis)
    original = raw.get("raw")
    if (gis.source_system != "torgi.gov.ru" or not identifier or not isinstance(original, dict)
            or raw.get("source") not in {"torgi_gov_json", "torgi_gov_detail_json"}
            or raw.get("date_conflicts")):
        return None
    url = GIS.fullmatch(gis.source_url or gis.lot_url or "")
    if not url or url.groups() != identifier:
        return None
    notice, lot = identifier
    official_id = original.get("id") or original.get("lotCardId") or original.get("lotId")
    if (official_id is not None and str(official_id) != f"{notice}_{lot}"
            or str(original.get("noticeNumber") or "") != notice
            or str(original.get("lotNumber") or "") != lot
            or (gis.notice_number and gis.notice_number != notice)):
        return None
    nested = original.get("notice")
    bound_form = (nested.get("biddForm") if isinstance(nested, dict)
                  and str(nested.get("noticeNumber")) == notice else None)
    if form_kind(original.get("biddForm") or bound_form) != "auction":
        return None
    dates, literals, conflicts = torgi_gov_schedule(original, external_id=gis.external_id)
    if conflicts:
        return None
    clock: dict[str, datetime] = {}
    for field in _FIELDS:
        value = dates.get(field)
        literal = literals.get(field)
        if for_price and value is None and literal is None:
            checked = source_auction_date(gis, field)
            if isinstance(checked, datetime) and _exact_gis_price_clock(gis, raw, field, checked):
                clock[field] = checked
                continue
        if (not isinstance(value, datetime) or not isinstance(literal, str)
                or not _EXPLICIT_TIME.search(literal.strip())
                or source_auction_date(gis, field) != value):
            return None
        clock[field] = value
    return clock


def corroborated_gis_schedule(bid, gis, *, bid_projection, gis_projection, for_price=False) -> dict[str, datetime] | None:
    """Return GIS times only when independently verified clocks corroborate the entire event."""
    from bankrotai.logic import _processed_lot_cadastral_numbers, normalize_status

    if bidexpert_target(bid) != gis.external_id:
        return None
    if (bid.is_archived != gis.is_archived or bid_projection.is_archived != gis_projection.is_archived
            or normalize_status(bid.source_status) != normalize_status(gis.source_status)
            or normalize_status(bid.source_status) not in {"active", "scheduled", "closed"}):
        return None
    bid_raw = _raw(bid)
    receipt = bid_raw[KEY]
    assets = _assets(receipt.get("cadastral_numbers"))
    official_assets = _assets(_raw(gis).get("cadastral_numbers"))
    if (not assets or assets != official_assets
            or assets != _processed_lot_cadastral_numbers(bid_projection)
            or assets != _processed_lot_cadastral_numbers(gis_projection)):
        return None
    bid_url = f"https://bidexpert.ru/bids/lot/?n={bid.external_id.split(':')[1]}"
    if (bid.source_url or bid.lot_url) != bid_url or bid_raw.get("date_conflicts"):
        return None
    if bid.start_price is not None and gis.start_price is not None and bid.start_price != gis.start_price:
        return None
    official = _gis_schedule(gis, for_price=for_price)
    wall = receipt.get("wall_clocks")
    if not official or not isinstance(wall, dict) or set(wall) != set(_FIELDS):
        return None
    clocks = {field: to_moscow_datetime(wall[field]) for field in _FIELDS}
    if any(clocks[field] != to_moscow_datetime(getattr(bid, field)) for field in _FIELDS):
        return None
    # This is corroboration against a complete independently identified GIS
    # timeline, never a correction applied to a provider's other timestamps.
    # All fields must match a single interpretation, local or UTC.
    official_utc_wall = {field: value.replace(tzinfo=MOSCOW).astimezone(timezone.utc).replace(tzinfo=None)
                         for field, value in official.items()}
    zone = receipt.get("declared_zone")
    if zone not in {None, "moscow", "utc"}:
        return None
    agrees = ((zone != "utc" and clocks == official) or (zone != "moscow" and clocks == official_utc_wall))
    return official if agrees else None
