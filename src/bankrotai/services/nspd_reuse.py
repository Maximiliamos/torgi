"""Reuse one recent cadastral observation across different address spellings."""
from collections import defaultdict
import re

from sqlalchemy import select

from bankrotai.db import GeoQueryCache
from bankrotai.geo import validate_geocoding_result
from bankrotai.regions import normalize_region_code, region_code_from_cadastral_number
from bankrotai.services.geo_cache_contract import CACHE_CONTRACT, cache_observed_at


def _single_number(item):
    number = item.cadastral_number
    if not number or not re.fullmatch(r"\d{2}:\d{2}:\d{6,7}:\d+", number):
        return None
    if any(n != number for n in item.cadastral_numbers or ()):
        return None
    region = region_code_from_cadastral_number(number)
    if not region or not item.region_code or region != normalize_region_code(item.region_code):
        return None
    return number


def reuse_nspd(session, groups, resolved, now, decode):
    pending: dict[str, list[str]] = defaultdict(list)
    for key, items in groups.items():
        if key in resolved or not items:
            continue
        number = _single_number(items[0])
        if number and all(_single_number(item) == number for item in items):
            pending[number].append(key)
    if not pending:
        return 0
    by_number: dict[str, list[GeoQueryCache]] = defaultdict(list)
    for entry in session.scalars(select(GeoQueryCache).where(
            GeoQueryCache.provider == "nspd", GeoQueryCache.expires_at > now,
            GeoQueryCache.result_json["cache_contract"].as_string() == CACHE_CONTRACT,
            GeoQueryCache.result_json["query"].as_string().in_(list(pending)))):
        by_number[entry.result_json["query"]].append(entry)
    hits = 0
    for number, rows in by_number.items():
        if len({(str(r.result_json.get("lat")), str(r.result_json.get("lon"))) for r in rows}) != 1:
            continue
        checked = [(cache_observed_at(row.result_json, now=now, expires_at=row.expires_at), row) for row in rows]
        fresh = [(stamp, row) for stamp, row in checked if stamp is not None]
        if not fresh:
            continue
        observed, row = max(fresh, key=lambda pair: pair[0])
        for key in pending[number]:
            try:
                value = decode(row.result_json)
            except (TypeError, ValueError):
                continue
            if (value.query != number or value.cadastral_number != number or value.source != "nspd"
                    or value.confidence != "high" or type(value.lat) not in (float, int)
                    or type(value.lon) not in (float, int)):
                continue
            if not all(validate_geocoding_result(value, cadastral_number=number, address=item.address,
                       region_code=item.region_code, region_name=item.region_name)[0] for item in groups[key]):
                continue
            value.cache_observed_at = observed
            value.cache_origin_key = row.cache_key
            value.attempts = [{"source": "nspd_cadastral", "valid": True, "reason": "exact_cache_match"}]
            resolved[key] = value
            row.hit_count += len(groups[key])
            hits += len(groups[key])
    return hits
