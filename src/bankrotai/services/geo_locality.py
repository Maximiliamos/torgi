"""Approximate settlement markers for lots with no property locator."""
from __future__ import annotations

import re
import time

import requests
from sqlalchemy import select

from bankrotai.db import SourceLot
from bankrotai.regions import normalize_region_code, region_code_from_text, region_label
from bankrotai.services.geo_feature_precision import (
    expected_locality_name, property_number, property_street,
)
from bankrotai.services.geo_resilience import (
    GeoProviderUnavailable, classify_transport_exception, record_provider_failure,
    record_provider_success, require_provider,
)

SOURCE = "photon_locality"
_DETAIL = re.compile(
    r"\d{1,2}\s*:\s*\d{1,2}\s*:\s*\d{4,}\s*:\s*\d+|"
    r"\b(?:дом|д|стр|вл|здание|участок|уч|кв|квартира|корпус)\.?\s*№?\s*\d|"
    r"\b(?:ул\.|улица\b|переулок\b|проспект\b|шоссе\b|проезд\b|набережная\b)|"
    r"\b(?:снт|днт|днп|гск|территория)\b|(?:\d+\s*(?:метр\w*|км|м)\s+от\b)", re.I)
_DISTRICT = re.compile(r"\b(?:муниципальный|городской|округ|район|м\.\s*р-н|р-н|м\.о|г\.о)\b", re.I)


def _normal(value):
    return " ".join((value or "").casefold().replace("ё", "е").split())


def _districts(value):
    return {_normal(_DISTRICT.sub("", part).strip(" .-")) for part in value.split(",")
            if _DISTRICT.search(part)} - {""}


_STREET = re.compile(r"(?<!\w)(?:ул\.|улица\s+)\s*([а-яё-]+(?: [а-яё-]+){0,3})(?=\s*(?:[,;]|\.$|$))", re.I)
_LOCATOR = re.compile(
    r"\b(?:з/у|владение|гараж|бокс|земельный участок|строение)\s*№?\s*\d|"
    r"\d{2}\s*:\s*\d{2}\s*:\s*\d{4,}\s*:\s*(?:зу|з/у)|"
    r"\b(?:снт|гск|а/я|делянка|лесничество)\b", re.I)


def _has_detail(address, text):
    """Only disregard the same unnumbered street repeated in a property card."""
    if not text:
        return False
    if _LOCATOR.search(text) or property_number(text) or re.search(r"[,;]\s*№\s*\d", text):
        return True
    street = property_street(address)
    if street and street[0] == "улица" and not property_number(address):
        def omit(match):
            return "" if _normal(match[1]) == street[1] else match[0]
        text = _STREET.sub(omit, text)
    return bool(_DETAIL.search(text))


def _coarse_address(address):
    """A street without a building or parcel is still only a settlement hint."""
    if not address or re.search(r"\b(?:вблизи|ориентир\w*|около|относительно|напротив|почтовый|осмотр|организатор)\b|а/я", address, re.I):
        return ""
    coarse = re.sub(r"(?:\bкадастровый квартал\s*)?(?<!\d)\d{2}:\d{2}:\d{6,7}(?![\d:])", "", address, flags=re.I)
    if _LOCATOR.search(coarse):
        return ""
    coarse = re.sub(r"(?i)[,;]\s*\(по заявлению [pр]\d{3}-\d+-\d+\)\s*$", "", coarse)
    coarse = re.sub(r"(?i)[,;]\s*(?:ориентировочной )?площадь(?:ю)? \d+\s*кв\.?\s*м\.?\s*(?=[,;]|$)", "", coarse)
    if property_number(coarse) or re.search(r"\d", coarse):
        return ""
    street = property_street(coarse)
    if street:
        if not re.fullmatch(r"[а-яё -]{2,65}", street[1]):
            return ""
        # Remove only the single confirmed unnumbered field. All other
        # structured and free-text hints keep their original strict checks.
        parts = coarse.split(",")
        fields = [i for i, value in enumerate(parts) if property_street(value)]
        if len(fields) != 1:
            return ""
        parts.pop(fields[0])
        coarse = ",".join(parts)
    coarse = re.sub(r"(?i)(^|,\s*)р\.\s*п\.\s*", r"\1поселок ", coarse)
    return re.sub(r"(?i)(?<=[а-яё])с разрешенным использованием\b.*$", "", coarse)


def locator(item):
    address = item.address or ""
    if not address or item.cadastral_number or item.cadastral_numbers:
        return None
    # A cadastral quarter identifies an area, not an individual parcel.
    coarse = _coarse_address(address)
    if not coarse or _DETAIL.search(coarse) or any(_has_detail(address, s) for s in (item.title, item.description)):
        return None
    name = _normal(expected_locality_name(coarse))
    code = normalize_region_code(item.region_code) or region_code_from_text(item.region_name)
    if not code or code in {"77", "78", "92"} or not re.fullmatch("[а-я -]{2,65}", name):
        return None
    if region_code_from_text(address) not in {None, code}:
        return None
    districts = _districts(address)
    if len(districts) > 1:
        return None
    return name, code, next(iter(districts), "")


def unique_place(features, target, *, limit=40):
    name, code, district = target
    matches = {}
    if len(features) >= limit:
        return None
    for f in features:
        props = f.get("properties") or {}
        geom = f.get("geometry") or {}
        if (props.get("osm_key") != "place" or props.get("countrycode") != "RU"
                or props.get("osm_value") not in {"town", "village", "hamlet"}
                or not props.get("osm_id") or geom.get("type") != "Point"
                or _normal(props.get("name")) != name
                or region_code_from_text(props.get("state")) != code
                or district and district not in _districts(props.get("county") or "")):
            continue
        coords = geom.get("coordinates")
        if isinstance(coords, list) and len(coords) == 2 and all(type(v) in (float, int) for v in coords):
            matches[props.get("osm_type"), props["osm_id"]] = f
    # A settlement may be indexed as both its OSM label node and boundary.
    # Never collapse two nodes or two different settlement boundaries.
    if len(matches) == 2 and district:
        by_kind = {key[0]: value for key, value in matches.items()}
        if set(by_kind) == {"N", "R"}:
            node, boundary = by_kind["N"], by_kind["R"]
            info = boundary["properties"]
            extent = info.get("extent")
            lon, lat = node["geometry"]["coordinates"]
            if (node["properties"]["osm_value"] == info["osm_value"]
                    and node["properties"].get("county") == info.get("county")
                    and isinstance(extent, list) and len(extent) == 4
                    and all(type(v) in (float, int) for v in extent)
                    and extent[0] < lon < extent[2] and extent[3] < lat < extent[1]
                    and extent[2] - extent[0] < 0.2 and extent[1] - extent[3] < 0.15):
                return node
    return next(iter(matches.values())) if len(matches) == 1 else None


def resolve_with_locality(resolve, item):
    from bankrotai.geo import CadastralObjectResult, PHOTON_GEOCODER, _PHOTON_SLOTS

    target = locator(item)
    if not target or not PHOTON_GEOCODER.base_url:
        return resolve(item.cadastral_number, item.address, cadastral_numbers=item.cadastral_numbers,
                       title=item.title, description=item.description, region_name=item.region_name,
                       region_code=item.region_code, bulk=True,
                       property_category=getattr(item, "category", None))
    # There is no house or cadastre in this input. Do not spend the Photon
    # timeout budget on a street search before asking for a named place.
    from bankrotai.services.photon_search import region_bbox
    query = f"{target[0].title()}, {region_label(target[1]).split(' — ')[-1]}"
    try:
        with _PHOTON_SLOTS:
            require_provider("photon", external=False)
            started = time.monotonic()
            response = requests.get(f"{PHOTON_GEOCODER.base_url}/api",
                                    params={"q": query, "lang": "ru", "limit": 100,
                                            "countrycode": "RU", "osm_tag": "place", **region_bbox(target[1])}, timeout=(2, 5))
            response.raise_for_status()
            feature = unique_place(response.json()["features"], target, limit=100)
            record_provider_success("photon", latency_ms=(time.monotonic() - started) * 1000)
    except GeoProviderUnavailable:
        raise
    except requests.RequestException as exc:
        category = classify_transport_exception(exc)
        record_provider_failure("photon", category)
        raise GeoProviderUnavailable("photon", category) from exc
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise GeoProviderUnavailable("photon", "provider_protocol") from exc
    if not feature:
        return CadastralObjectResult(query=query, source=SOURCE, attempts=[
            {"source": SOURCE, "reason": "no_unique_settlement", "valid": False}])
    lon, lat = feature["geometry"]["coordinates"]
    return CadastralObjectResult(query=query, source=SOURCE, confidence="locality", lat=lat, lon=lon,
                                 info={"precision": "settlement", "osm_id": feature["properties"]["osm_id"]},
                                 raw=feature)


def can_save_center(session, lot, result):
    """Recheck live source data and evidence before storing a non-property point."""
    target = locator(lot)
    if (not target or lot.current_geo_lat is not None or lot.current_geo_lon is not None
            or result.confidence != "locality" or result.geometry_json or result.address
            or not result.raw or not unique_place([result.raw], target)
            or result.raw["geometry"]["coordinates"] != [result.lon, result.lat]):
        return False
    source = session.scalar(select(SourceLot).where(
        SourceLot.processed_lot_id == lot.id, SourceLot.external_id == lot.external_id,
        SourceLot.source_system == lot.source_system, SourceLot.is_active.is_(True),
        SourceLot.is_archived.is_(False)))
    if not source or source.address != lot.address or source.cadastral_number:
        return False
    # Use only the stored property card. Never query attachment metadata or read a file.
    from bankrotai.services.lot_location_recovery import card_inputs

    raw = source.raw_data or {}
    payload = raw.get("raw") or {}
    if not isinstance(payload, dict):
        return False
    for card in (raw, payload):
        if any(card.get(k) for k in ("cadastral_numbers", "cadastral_number", "cadastralNumber", "cadNumber")):
            return False
        numbers, address = card_inputs(card)
        if numbers or (address and (property_number(address) or (property_street(address) and address != lot.address))):
            return False
    return not any(_has_detail(lot.address, s) for s in (source.title, source.description))


def requeue_localities_once(session):
    from bankrotai.core import utc_now
    from bankrotai.db import AppSetting, GeoFailure, ProcessedLot as Lot
    from bankrotai.services.map_lifecycle import active_map_condition

    key = "geo_locality_center_v3"
    if session.scalar(select(AppSetting.id).where(AppSetting.key == key)):
        return 0
    prior_version = session.scalar(select(AppSetting.id).where(AppSetting.key == "geo_locality_center_v2"))
    query = (select(GeoFailure, Lot.address, Lot.cadastral_number, Lot.cadastral_numbers,
                    Lot.title, Lot.description, Lot.region_name, Lot.region_code)
             .join(Lot, Lot.id == GeoFailure.lot_id)
             .where(GeoFailure.status.in_(("deferred_no_match", "deferred_validation")),
                    Lot.current_geo_lat.is_(None), Lot.current_geo_lon.is_(None),
                    Lot.duplicate_of_id.is_(None), Lot.cadastral_number.is_(None),
                    Lot.address.is_not(None), active_map_condition()))
    count = 0
    for row in session.execute(query):
        if (locator(row) and (not prior_version or property_street(row.address)
                or re.search(r"м\.\s*р-н|р\.\s*п\.|[а-яё]с разрешенным использованием", row.address, re.I))):
            failure = row[0]
            failure.status = "queued"
            failure.next_retry_at = utc_now()
            failure.attempt_count = 0
            count += 1
    session.add(AppSetting(key=key, value=str(count)))
    session.commit()
    return count


def requeue_locality_repairs(session):
    """Recheck only earlier name mismatches affected by address boundary changes."""
    from bankrotai.core import utc_now
    from bankrotai.db import AppSetting, GeoFailure, ProcessedLot as Lot
    from bankrotai.services.geo_feature_precision import locality_context
    from bankrotai.services.map_lifecycle import active_map_condition

    key = "geo_locality_context_v2"
    if session.scalar(select(AppSetting.id).where(AppSetting.key == key)):
        return 0
    query = (select(GeoFailure, Lot.address).join(Lot, Lot.id == GeoFailure.lot_id)
             .where(GeoFailure.status == "deferred_validation",
                    GeoFailure.error_message.contains("locality_name_mismatch"),
                    Lot.current_geo_lat.is_(None), Lot.current_geo_lon.is_(None),
                    Lot.duplicate_of_id.is_(None), Lot.cadastral_number.is_not(None),
                    Lot.address.is_not(None), active_map_condition()))
    count = 0
    for failure, address in session.execute(query):
        if address and locality_context(address) != address and expected_locality_name(address):
            failure.status = "queued"
            failure.next_retry_at = utc_now()
            failure.attempt_count = 0
            count += 1
    session.add(AppSetting(key=key, value=str(count)))
    session.commit()
    return count
