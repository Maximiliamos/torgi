"""Exact, independently attributable timing evidence for Torgi Russia."""
from __future__ import annotations

import re
from decimal import Decimal
from datetime import datetime, timedelta, timezone

from bankrotai.business_time import to_moscow_datetime

GIS = re.compile(r"https://torgi[.]gov[.]ru/new/public/lots/lot/([0-9]{20})_([1-9][0-9]*)(?:/[(]lotInfo:info[)])?/?(?:[?]fromRec=(?:false|true))?")
CDT = re.compile(r"https://torgi[.]cdtrf[.]ru/trades/([1-9][0-9]{0,11})/?")
KEY = "linked_timing_v1"
GIS_PROOF = "native_gis_timing_proof"
_GIS_FIELDS = ("application_start_at", "application_deadline", "auction_at")
_GIS_EVIDENCE_KINDS = frozenset({"exact_gis_receipt", "exact_gis_raw_reparse"})


def _offer_window_matches(row, price):
    """Roseltorg exposes a procedure time even when GIS has only a bid window."""
    receipt = row.raw_data.get("map_auction_dates_refresh") or {}
    local = getattr(row, "start_price", None)
    procedure = to_moscow_datetime(row.auction_at)
    end = to_moscow_datetime(row.application_deadline)
    if not isinstance(price, str) or not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,2})?", price):
        return False
    return bool(isinstance(local, (int, float, Decimal)) and local > 0 and Decimal(str(local)) == Decimal(price)
                and procedure and end and procedure >= end
                and receipt.get("observed_auction_type") == "Продажа посредством публичного предложения"
                and "auction_at" in (receipt.get("observed_fields") or []))


def _same_asset(row, cadastre, price):
    local = getattr(row, "start_price", None)
    return bool(isinstance(cadastre, str) and re.fullmatch(r"\d{2}:\d{2}:\d{6,7}:\d+", cadastre)
                and cadastre == getattr(row, "cadastral_number", None)
                and isinstance(local, (int, float, Decimal)) and local > 0
                and isinstance(price, str) and re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,2})?", price)
                and Decimal(str(local)) == Decimal(price))


def target(row):
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    if row.source_system == "roseltorg.ru":
        match = re.fullmatch(r"roseltorg[.]ru:([0-9]{20})-([1-9][0-9]{0,5})", row.external_id or "")
        if (not match or raw.get("individual_lot_identity_verified") is not True or raw.get("date_conflicts")
                or not row.application_deadline):
            return None
        url = f"https://www.roseltorg.ru/procedure/{match[1]}/{match[2]}"
        receipt = raw.get("map_auction_dates_refresh")
        if (not isinstance(receipt, dict) or receipt.get("external_id") != row.external_id
                or receipt.get("source_system") != row.source_system or receipt.get("status") != "completed"
                or receipt.get("detail_url") != url or receipt.get("source_url") != url
                or "application_deadline" not in (receipt.get("observed_fields") or [])
                or receipt.get("conflicting_date_fields")
                or not re.fullmatch("[a-f0-9]{64}", str(receipt.get("sha256", "")))):
            return None
        identity = "_".join(match.groups())
        return ("torgi.gov.ru", "torgi_gov:" + identity, "https://torgi.gov.ru/new/public/lots/lot/" + identity)
    links = raw.get("verified_timing_links")
    if isinstance(links, dict):
        raw = links
    if (row.source_system != "torgi-russia.ru" or raw.get("detail_identity_verified") is not True
            or raw.get("detail_external_id") != row.external_id
            or not isinstance(raw.get("detail_enrichment_version"), int)
            or raw["detail_enrichment_version"] < 7
            or raw.get("date_conflicts")):
        return None
    gis = GIS.fullmatch(str(raw.get("gis_torgi_url")))
    if gis:
        return ("torgi.gov.ru", "torgi_gov:" + "_".join(gis.groups()), gis[0])
    cdt = CDT.fullmatch(str(raw.get("etp_url")))
    if cdt:
        return ("cdtrf.ru", cdt[1], cdt[0])
    return None


def evidence(row):
    if row is not None and row.source_system in {"cdtrf.ru", "m-ets.ru"} and not getattr(row, "auction_at", None):
        raw = row.raw_data if isinstance(row.raw_data, dict) else {}
        proof = raw.get("map_auction_timing_form_v1")
        if (isinstance(proof, dict) and proof.get("source_system") == row.source_system
                and proof.get("external_id") == row.external_id and proof.get("status") == "completed"
                and proof.get("sealed_result_at") and row.application_deadline
                and re.fullmatch("[a-f0-9]{64}", str(proof.get("sha256", "")))
                and to_moscow_datetime(proof.get("sealed_deadline")) == to_moscow_datetime(row.application_deadline)):
            result = to_moscow_datetime(proof["sealed_result_at"])
            end = to_moscow_datetime(row.application_deadline)
            if result and end and result >= end:
                return {"kind": "sealed_bids", "result_at": result.isoformat()}
        return {}
    if row is None or row.source_system not in {"torgi-russia.ru", "roseltorg.ru"}:
        return {}
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    item = raw.get(KEY)
    if not isinstance(item, dict) or item.get("external_id") != row.external_id:
        return {}
    key = target(row)
    if not key or key[2] != item.get("url"):
        return {}
    if key[0] == "torgi.gov.ru":
        # Old overlay versions could mirror a bare stored clock. Do not keep
        # publishing it after moving to exact native proof.
        proof = item.get(GIS_PROOF)
        if (not isinstance(proof, dict) or type(proof.get("version")) is not int or proof["version"] != 1
                or proof.get("external_id") != key[1] or proof.get("kind") != item.get("kind")
                or not isinstance(proof.get("provenance"), str)
                or proof["provenance"] not in _GIS_EVIDENCE_KINDS
                or not isinstance(proof.get("fields"), dict)):
            return {}
        clocks = {field: item[field] for field in _GIS_FIELDS if item.get(field)}
        if not clocks or clocks != proof["fields"]:
            return {}
        if "schedule_status" in proof and not _same_asset(row, proof.get("cadastre"), proof.get("price")):
            return {}
        if item.get("kind") == "competition" and (
            proof.get("form_code") != "EK" or row.auction_at or set(clocks) != set(_GIS_FIELDS[:2])
            or any(not getattr(row, field, None) for field in _GIS_FIELDS[:2])
        ):
            return {}
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(item["checked"])
    except (ValueError, KeyError, TypeError):
        return {}
    if not timedelta(0) <= age <= timedelta(days=3):
        return {}
    for field in ("application_start_at", "application_deadline", "auction_at"):
        existing = to_moscow_datetime(getattr(row, field, None))
        if existing and item.get(field) and existing != to_moscow_datetime(item[field]):
            return {}
    if row.source_system == "roseltorg.ru" and (
        not item.get("application_start_at") or not item.get("application_deadline")
        or to_moscow_datetime(row.application_deadline) != to_moscow_datetime(item["application_deadline"])
        or (row.auction_at and not item.get("auction_at") and (
            item.get("kind") != "public_offer" or not _offer_window_matches(row, item.get("offer_price"))))
    ):
        return {}
    if item.get("kind") == "sealed_bids" and (
        "закрытой формой представления предложений" not in str(raw.get("trade_form")).casefold()
        or not item.get("result_at") or not getattr(row, "application_deadline", None)
    ):
        return {}
    return item


def form_kind(form):
    if not isinstance(form, dict):
        return None
    name = str(form.get("name") or "").casefold()
    if form.get("code") == "IPS" and name == "сообщение о предоставлении (реализации)":
        return "notice"
    if form.get("code") == "SMP" or name == "продажа по минимально допустимой цене":
        return "minimum_price"
    if "публичное предложение" in name or "посредством публичного предложения" in name:
        return "public_offer"
    if "аукцион" in name:
        return "auction"
    return None


def _native_gis_observation(official, identity, raw):
    from bankrotai.services.source_auction_facts import source_auction_date
    from bankrotai.services.torgi_gov_normalization import (
        GIS_TIMING_KEY, gis_form_kind, gis_timing_receipt, parse_torgi_gov_clock,
        torgi_gov_form, torgi_gov_root_identity, torgi_gov_schedule,
    )

    receipt = gis_timing_receipt(official.source_system, identity, raw)
    extra_conflicts = raw.get("date_conflicts") or []
    if not isinstance(extra_conflicts, (list, tuple, set)):
        return None
    if receipt:
        clocks = {field: parse_torgi_gov_clock(receipt["fields"].get(field)) for field in _GIS_FIELDS}
        conflicts = receipt["conflicts"]
        kind = receipt.get("kind")
        provenance = "exact_gis_receipt"
    else:
        # A conflicting/foreign receipt is not the same as a legacy row with
        # no receipt. Do not silently override it with an older payload.
        if GIS_TIMING_KEY in raw:
            return None
        payload = raw.get("raw")
        if (not isinstance(payload, dict)
                or torgi_gov_root_identity(payload) != identity.removeprefix("torgi_gov:")):
            return None
        clocks, _, conflicts = torgi_gov_schedule(payload, external_id=identity)
        kind = gis_form_kind(torgi_gov_form(payload, identity))
        provenance = "exact_gis_raw_reparse"
    confirmed = {}
    for field in _GIS_FIELDS:
        if field in conflicts or field in extra_conflicts:
            continue
        clock = clocks.get(field)
        if clock is not None and clock == source_auction_date(official, field):
            confirmed[field] = clock
    if not confirmed:
        return None
    if not isinstance(kind, str) or kind not in {"auction", "minimum_price", "public_offer", "notice"}:
        kind = None
    return confirmed, kind, provenance


def linked_observation(row, official, now):
    key = target(row)
    if not key:
        return None
    provider, identity, url = key
    result = None
    gis_proof = None
    if provider == "torgi.gov.ru":
        if (official.source_system != provider or official.external_id != identity
                or official.is_archived or not official.lot_url):
            return None
        match = GIS.fullmatch(official.lot_url)
        if not match or "torgi_gov:" + "_".join(match.groups()) != identity:
            return None
        data = official.raw_data if isinstance(official.raw_data, dict) else {}
        observed = data.get("ingestion_observed_at")
        if observed:
            try:
                if not timedelta(0) <= now - datetime.fromisoformat(observed) <= timedelta(days=7):
                    return None
            except (TypeError, ValueError):
                return None
        if data.get("notice_number") and str(data["notice_number"]) != match[1]:
            return None
        if data.get("lot_number") and str(data["lot_number"]) != match[2]:
            return None
        native = _native_gis_observation(official, identity, data)
        if not native:
            return None
        clocks, kind, provenance = native
        start, end, clock = (clocks.get(field) for field in _GIS_FIELDS)
        if (row.source_system == "torgi-russia.ru" and not row.auction_at and not clock
                and start and end and start == to_moscow_datetime(row.application_start_at)
                and end == to_moscow_datetime(row.application_deadline)):
            from bankrotai.services.source_auction_facts import auction_timing_kind
            if auction_timing_kind(official) == "competition":
                kind = "competition"
        if row.source_system == "roseltorg.ru":
            if (not start or not end or end != to_moscow_datetime(row.application_deadline)
                    or getattr(official, "is_active", False) is not True
                    or not observed or row.application_start_at is not None):
                return None
            if row.auction_at and kind == "public_offer" and clock is None:
                # Both exact forms, lot identity, price and deadline must agree.
                if (getattr(official, "auction_at", None) is not None
                        or not _offer_window_matches(row, str(getattr(official, "start_price", None)))):
                    return None
            elif row.auction_at and (kind != "auction" or clock != to_moscow_datetime(row.auction_at)):
                return None
        gis_proof = {"version": 1, "external_id": identity, "kind": kind, "provenance": provenance,
                     "fields": {field: clock.isoformat() for field, clock in clocks.items()}}
        if kind == "competition":
            gis_proof["form_code"] = "EK"
        if status := getattr(official, "schedule_status", None):
            # A later stage can confirm a historical bid window. It cannot
            # establish the aggregator's lifecycle or override its clocks.
            if (row.source_system != "torgi-russia.ru" or kind != "auction"
                    or not start or not end or not clock or not start < end <= clock
                    or not _same_asset(row, official.cadastral_number, str(official.start_price))):
                return None
            gis_proof.update(schedule_status=status, cadastre=official.cadastral_number, price=str(official.start_price))
    else:
        if not official.get("verified_detail") or official.get("trade_id") != identity:
            return None
        from bankrotai.services.etp_cdtrf_canary import _official_moscow_time
        start, end, clock, result = (to_moscow_datetime(_official_moscow_time(official.get(field)))
                                    for field in ("application_start", "application_end", "auction_start", "result_time"))
        kind = form_kind({"name": official.get("trade_type")})
        # The URL identifies a procedure. Require an independent schedule match.
        if not end or end != to_moscow_datetime(row.application_deadline):
            return None
        if (kind == "auction" and not clock and result and result >= end
                and "закрытой формой представления предложений" in str(row.raw_data.get("trade_form")).casefold()):
            kind = "sealed_bids"
    if (start and end and start > end) or (end and clock and clock < end and kind == "auction"):
        return None
    if result and end and result < end:
        return None
    item = {"url": url, "external_id": row.external_id, "checked": now.isoformat(), "kind": kind}
    for field, value in (("application_start_at", start), ("application_deadline", end),
                         ("auction_at", clock), ("result_at", result)):
        if value:
            current = to_moscow_datetime(getattr(row, field, None))
            if current and current != value:
                return None
            item[field] = value.isoformat()
    if gis_proof:
        item[GIS_PROOF] = gis_proof
        if row.source_system == "roseltorg.ru" and row.auction_at and kind == "public_offer":
            item["offer_price"] = str(official.start_price)
    effective_start = start or to_moscow_datetime(row.application_start_at)
    effective_end = end or to_moscow_datetime(row.application_deadline)
    if effective_start and effective_end and effective_start > effective_end:
        return None
    return item
