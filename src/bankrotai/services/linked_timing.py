"""Exact, independently attributable timing evidence for Torgi Russia."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from bankrotai.business_time import to_moscow_datetime

GIS = re.compile(r"https://torgi[.]gov[.]ru/new/public/lots/lot/([0-9]{20})_([1-9][0-9]*)(?:/[(]lotInfo:info[)])?/?(?:[?]fromRec=(?:false|true))?")
CDT = re.compile(r"https://torgi[.]cdtrf[.]ru/trades/([1-9][0-9]{0,11})/?")
KEY = "linked_timing_v1"


def target(row):
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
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
    if row is None or row.source_system != "torgi-russia.ru":
        return {}
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    item = raw.get(KEY)
    if not isinstance(item, dict) or item.get("external_id") != row.external_id:
        return {}
    key = target(row)
    if not key or key[2] != item.get("url"):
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


def linked_observation(row, official, now):
    key = target(row)
    if not key:
        return None
    provider, identity, url = key
    result = None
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
        original = data.get("raw")
        form = original.get("biddForm") if isinstance(original, dict) else None
        if data.get("notice_number") and str(data["notice_number"]) != match[1]:
            return None
        if data.get("lot_number") and str(data["lot_number"]) != match[2]:
            return None
        kind = form_kind(form)
        start, end, clock = (to_moscow_datetime(getattr(official, field)) for field in
                             ("application_start_at", "application_deadline", "auction_at"))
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
    effective_start = start or to_moscow_datetime(row.application_start_at)
    effective_end = end or to_moscow_datetime(row.application_deadline)
    if effective_start and effective_end and effective_start > effective_end:
        return None
    return item
