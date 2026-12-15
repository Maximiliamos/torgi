"""Recover missing real estate locators without changing sale terms or existing coordinates."""
from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from datetime import timedelta

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, or_, select

from bankrotai.db import ProcessedLot as L, SourceLot as S, utc_now
from bankrotai.regions import region_code_from_text, normalize_region_code
from bankrotai.services.geo_feature_precision import (
    expected_locality_name, property_number, property_street, whole_locality_match,
)
from bankrotai.services.lot_location_documents import BAD, CAD, asset_address, document_inputs
from bankrotai.services.map_auction_dates import _template, fetch_dates
from bankrotai.services.property_address_evidence import extract_asset_property_address
from bankrotai.services.sales_quality import (
    SOURCES, active_map_condition, map_property_eligible, map_property_evidence_columns,
    map_source_join_condition,
)
from bankrotai.services.source_detail_geo_repair import repair_source_details_for_geo

KEY = "location_probe_v1"


def candidates(now, limit, excluded=()):
    due = S.raw_data[KEY]["retry_after"].as_string()
    return (select(S, L.id.label("lid"), *map_property_evidence_columns())
            .join_from(S, L, map_source_join_condition())
            .where(S.source_system.in_(set(SOURCES) - set(excluded)), S.processed_lot_id == L.id,
                   L.duplicate_of_id.is_(None), active_map_condition(),
                   L.review_status.is_(None), L.current_geo_lat.is_(None), L.current_geo_lon.is_(None),
                   func.coalesce(L.address, "") == "", func.coalesce(L.cadastral_number, "") == "",
                   or_(due.is_(None), due <= now.isoformat()))
            .order_by(S.id).limit(limit))


def gis_id(row):
    raw = row.raw_data or {}
    if row.source_system == "torgi.gov.ru":
        key = row.external_id.removeprefix("torgi_gov:")
        return key if re.fullmatch(r"\d{10,25}_\d{1,6}", key) else None
    if row.source_system == "torgi-russia.ru" and raw.get("detail_identity_verified") is True \
            and raw.get("detail_external_id") == row.external_id:
        match = re.fullmatch(r"https://torgi\.gov\.ru/new/public/lots/lot/(\d{10,25}_\d{1,6})(?:/[^?#]*)?(?:\?.*)?",
                             str(raw.get("gis_torgi_url") or ""))
        return match[1] if match else None
    return None


def card_inputs(payload):
    nums = set()
    for item in payload.get("characteristics") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if re.fullmatch(r"Кадастровый номер(?: земельного участка| объекта(?: недвижимости)?| здания| помещения)?",
                        name.strip(), re.I):
            value = str(item.get("characteristicValue") or "").strip()
            if CAD.fullmatch(value):
                nums.add(value)
    return nums, payload.get("estateAddress")


def clean_location(value):
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    value = re.split(
        r";|(?:,|\.)?\s+(?:вид собственности|по предварительному|подведены|иные характеристики|"
        r"телефон|тел\.|контакт|порядок ознакомления|ознакомление|классификатор|кадастровый номер|"
        r"общей площадью|начальная цена|площадью|обременени|расположено на|дополнительн\w* сведения)\b",
        value, maxsplit=1, flags=re.I,
    )[0].strip(" ,.;")
    if re.search(r"@|(?:\d[\s()–-]*){10,}|https?://|кабинет|времени визита|при[её]м заяв|посещени", value, re.I):
        return None
    return value or None


def useful(address):
    if not isinstance(address, str) or not 5 <= len(address) <= 460 or BAD.search(address):
        return False
    return bool((property_street(address) or property_number(address) or re.search(r"вблизи пос\.", address, re.I))
                and (expected_locality_name(address) or region_code_from_text(address)))


def recover(row, *, allow_gis=True, docs=None):
    from bankrotai.connectors.registry import connector_registry
    from bankrotai.scrapers import TorgiGovClient

    detail = _template(row)
    if row.source_system == "torgi-russia.ru":
        from bankrotai.torgi_russia_address import property_location
        stored_location = property_location(row.description) or property_location(row.title)
        if stored_location and useful(stored_location):
            detail.address = stored_location
    number = gis_id(row)
    raw = row.raw_data or {}
    payload: dict = {}
    evidence = {"source": row.source_system, "external_id": row.external_id}
    if row.source_system == "torgi.gov.ru":
        stored = raw.get("raw") or {}
        if number and f"{stored.get('noticeNumber')}_{stored.get('lotNumber')}" == number:
            payload = stored
    elif not number and not (row.source_system == "torgi-russia.ru"
                             and raw.get("detail_identity_verified") is True
                             and raw.get("detail_external_id") == row.external_id):
        detail = asyncio.run(fetch_dates(connector_registry.create(row.source_system), row))
        if row.source_system == "bidexpert.ru":
            number = (detail.raw_data or {}).get("geo_gis_lot_id")
    nums, address = card_inputs(payload)
    if number and allow_gis and not nums:
        official = TorgiGovClient().fetch_lot_detail("torgi_gov:" + number)
        payload = official.raw_data["raw"]
        if f"{payload.get('noticeNumber')}_{payload.get('lotNumber')}" != number:
            raise ValueError("GIS identity mismatch")
        nums, address = card_inputs(payload)
        evidence["gis_id"] = number
    if detail.cadastral_number and CAD.fullmatch(detail.cadastral_number):
        nums.add(detail.cadastral_number)
    for value in (detail.raw_data or {}).get("cadastral_numbers") or []:
        if isinstance(value, str) and CAD.fullmatch(value):
            nums.add(value)
    title = detail.title or row.title or ""
    description = detail.description or row.description or ""
    if not BAD.search(description) and not re.search(r"соседн|исходн\w* участ|образуем\w* из", description, re.I):
        nums.update(CAD.findall(description))
    scoped = None if BAD.search(title + " " + description) else extract_asset_property_address(
        title=title, description=description)
    addresses = [a for a in map(clean_location, (address, detail.address, asset_address(description), scoped))
                 if useful(a)]
    if not addresses and not BAD.search(description + " " + title):
        # Some exact descriptions contain a postal address without an "Адрес" label.
        for value in [description, title]:
            if re.search(r"ознакомлени|посещени|визита|при[её]м заяв|подач[аи] заяв", value, re.I):
                continue
            m = re.search(r"(?:^|[,;:]\s*)((?:[А-ЯЁа-яё-]+\s+(?:область|край),\s*)?"
                          r"(?:город|деревня|село|поселок|г\.|д\.|с\.)\s*[А-ЯЁа-яё-]+,[^;\n]{4,170})", value)
            matched = clean_location(m[1]) if m else None
            if matched and useful(matched) and property_number(matched) and property_street(matched):
                addresses.append(matched)
    if docs is not None and not nums and not any(property_number(a) for a in addresses) and payload and allow_gis:
        for doc_nums, doc_address, proof in docs(payload):
            nums.update(doc_nums)
            doc_address = clean_location(doc_address)
            if useful(doc_address) and property_number(doc_address):
                city = expected_locality_name(address)
                if (not city or whole_locality_match(city, doc_address)) and (
                    proof["format"] != "ocr" or city and property_street(address) == property_street(doc_address)
                ):
                    addresses.insert(0, doc_address)
            evidence.setdefault("documents", []).append(proof)
            if nums or any(property_number(a) for a in addresses):
                break
    if len(nums) > 1:
        raise ValueError("multiple property numbers")
    region = normalize_region_code(row.region_code)
    locators = {(property_street(a), property_number(a)) for a in addresses
                if property_street(a) and property_number(a)}
    if len(locators) > 1:
        raise ValueError("conflicting addresses")
    addr = max(addresses, key=lambda a: (bool(property_number(a)), bool(property_street(a))), default=None)
    if addr and region and region_code_from_text(addr) not in (None, region):
        raise ValueError("address region mismatch")
    detail.address = addr
    detail.cadastral_number = next(iter(nums), None)
    detail.raw_data = {"detail_identity_verified": True, KEY: evidence}
    return detail


def run_batch(factory, *, limit=15, seconds=60, blocked=lambda key: False, resolver=recover, excluded=()):
    started = time.monotonic()
    stats: Counter[str] = Counter()
    with factory() as db:
        rows = [(r[0], r.lid, map_property_eligible(r._mapping))
                for r in db.execute(candidates(utc_now(), limit * 3, excluded))]
        db.expunge_all()
    for row, lid, eligible in rows:
        if time.monotonic() - started > seconds or stats["checked"] >= limit:
            break
        if blocked(row.source_system):
            continue
        stats["checked"] += 1
        detail = None
        status = "no_input" if eligible else "not_sale"
        try:
            if eligible:
                detail = resolver(row, allow_gis=not blocked("torgi.gov.ru"))
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            if getattr(getattr(exc, "response", None), "status_code", None) == 429:
                stats["rate_limited"] += 1
                break
            status = type(exc).__name__
        with factory() as db:
            current = db.scalar(select(L).where(L.id == lid).with_for_update())
            source = db.scalar(select(S).where(S.id == row.id).with_for_update())
            if (not current or not source or source.processed_lot_id != lid or current.address
                    or current.cadastral_number or current.is_archived or current.review_status is not None
                    or current.current_geo_lat is not None or current.current_geo_lon is not None
                    or (source.source_system, source.external_id, source.source_url, source.lot_url)
                    != (row.source_system, row.external_id, row.source_url, row.lot_url)
                    or (current.source_system, current.external_id) != (row.source_system, row.external_id)
                    or (source.address, source.cadastral_number, source.title, source.description)
                    != (row.address, row.cadastral_number, row.title, row.description)
                    or source.raw_data != row.raw_data):
                stats["changed"] += 1
                continue
            if detail and (detail.cadastral_number or detail.address):
                result = repair_source_details_for_geo(db, details=[(lid, detail)], apply=True)
                status = "updated" if result["updated"] else "rejected"
                for key in ("addresses_filled", "cadastres_filled", "geo_requeued"):
                    stats[key] += result[key]
            stats[status] += 1
            now = utc_now()
            wait = 168 if status in {"no_input", "not_sale", "updated"} else 6
            proof = detail.raw_data.get(KEY, {}) if detail else {}
            source.raw_data = {**(source.raw_data or {}), KEY: {
                **proof, "status": status, "at": now.isoformat(),
                "retry_after": (now + timedelta(hours=wait)).isoformat()}}
            db.commit()
        if eligible:
            time.sleep(0.6)
    return dict(stats)

def automatic_resolver(factory):
    from functools import partial
    from bankrotai.db import AppSetting

    with factory() as db:
        paused = db.scalar(select(AppSetting.value).where(AppSetting.key == "document_review_paused"))
    # File requests require an explicit opt-in. Card recovery remains independent.
    return partial(recover, docs=document_inputs if paused == "false" else None)


def scheduled_recovery(factory, redis_url, unavailable, blocked):
    import os
    from redis import Redis
    from bankrotai.services.map_publication_job import map_needs_geo_pause

    if os.getenv("GEO_LOCATION_RECOVERY") != "true":
        return {"status": "disabled"}
    if unavailable() or map_needs_geo_pause(redis_url):
        return {"status": "deferred"}
    with Redis.from_url(redis_url, socket_connect_timeout=3, socket_timeout=3) as client:
        lock = client.lock("bankrotai:location-recovery", timeout=240, blocking_timeout=0)
        if not lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            paused = {key for key in SOURCES if blocked(key)}
            if len(paused) == len(SOURCES):
                return {"status": "paused"}
            return run_batch(factory, blocked=paused.__contains__, excluded=paused,
                             resolver=automatic_resolver(factory))
        finally:
            lock.release()
