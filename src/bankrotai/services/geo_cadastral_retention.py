"""Keep an already trusted registry point through non-spatial source edits."""
from datetime import datetime, timezone
import re
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from bankrotai.db import LotGeoSnapshot, ProcessedLot
from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason
from bankrotai.regions import normalize_region_code


def same_region_value(previous, current):
    """Equal raw values or two recognized labels for the same canonical subject.

    An unknown new label or conflicting recognized region is not evidence of
    equivalence. Do not guess from the cadastral number or a partial name.
    """
    if previous == current:
        return True
    previous_code = normalize_region_code(previous)
    return previous_code is not None and previous_code == normalize_region_code(current)


def source_geo_input(lot, cadastral_numbers):
    return (lot.address, lot.cadastral_number, frozenset(cadastral_numbers),
            lot.title, lot.description, lot.region_name, lot.region_code)


def _mark_for_revalidation(lot):
    lot.needs_geo_check = True
    lot.geo_input_hash = None


def _clear_current_point(lot):
    lot.current_geo_lat = lot.current_geo_lon = None
    lot.current_geo_source = lot.current_geo_confidence = None
    lot.current_geo_observed_at = None


def refresh_geo_for_source_changes(session, lot, previous, current):
    if previous == current:
        return
    _mark_for_revalidation(lot)
    same_region = all(same_region_value(before, after)
                      for before, after in zip(previous[-2:], current[-2:]))
    # Only a regional label alias changed: no point's identity was changed.
    if same_region and previous[:-2] == current[:-2]:
        return
    same_asset = same_region and previous[1:3] == current[1:3]
    if not same_asset or not retain_verified_cadastral_point(
            session, lot, previous_cadastral_number=previous[1]):
        _clear_current_point(lot)


def refresh_geo_for_linked_region_change(lot, previous_region):
    """Source linking may update the region after source facts are persisted."""
    if lot.region_code != previous_region:
        _mark_for_revalidation(lot)
        if not same_region_value(previous_region, lot.region_code):
            _clear_current_point(lot)


def retain_verified_cadastral_point(session, lot, *, previous_cadastral_number):
    """Never recover missing GEO or treat a historical observation as a new one.

    Text/address edits still request revalidation. Only an unchanged primary
    cadastre, exact current snapshot and primary registry provenance preserve
    the existing point while that revalidation is pending.
    """
    cadastre = lot.cadastral_number
    if (not cadastre or cadastre != previous_cadastral_number
            or lot.current_geo_source != "nspd"
            or lot.current_geo_lat is None or lot.current_geo_lon is None
            or lot.current_geo_observed_at is None):
        return False
    snapshot = session.scalar(select(LotGeoSnapshot).where(
        LotGeoSnapshot.lot_id == lot.id,
        LotGeoSnapshot.geo_source == "nspd",
        LotGeoSnapshot.centroid_lat == lot.current_geo_lat,
        LotGeoSnapshot.centroid_lon == lot.current_geo_lon,
        LotGeoSnapshot.observed_at == lot.current_geo_observed_at,
    ).order_by(LotGeoSnapshot.id.desc()).limit(1))
    return _verified_snapshot(lot, snapshot)


def retained_batch_ids(session, values, existing):
    """Lock and verify only current NSPD projections, in one query per batch."""
    incoming = {item["external_id"]: item for item in values}
    ids = [row.id for key, row in existing.items()
           if key in incoming and row.current_geo_source == "nspd"
           and row.cadastral_number and row.cadastral_number == incoming[key]["cadastral_number"]]
    if not ids:
        return set()
    query = (
        select(ProcessedLot, LotGeoSnapshot)
        .join(LotGeoSnapshot, LotGeoSnapshot.lot_id == ProcessedLot.id)
        .where(
            ProcessedLot.id.in_(ids),
            ProcessedLot.current_geo_source == "nspd",
            LotGeoSnapshot.geo_source == "nspd",
            LotGeoSnapshot.centroid_lat == ProcessedLot.current_geo_lat,
            LotGeoSnapshot.centroid_lon == ProcessedLot.current_geo_lon,
            LotGeoSnapshot.observed_at == ProcessedLot.current_geo_observed_at,
        )
        .order_by(ProcessedLot.id, LotGeoSnapshot.id.desc())
        .with_for_update(of=ProcessedLot)
        .execution_options(populate_existing=True)
    )
    seen, retained = set(), set()
    for lot, snapshot in session.execute(query):
        if lot.id in seen:
            continue
        seen.add(lot.id)
        item = incoming.get(lot.external_id)
        if (item and lot.cadastral_number and lot.cadastral_number == item["cadastral_number"]
                and same_region_value(lot.region_code, item["region_code"])
                and same_region_value(lot.region_name, item["region_name"])
                and lot.cadastral_numbers == item["cadastral_numbers"]
                and _verified_snapshot(lot, snapshot)):
            retained.add(lot.id)
    return retained


def _verified_snapshot(lot, snapshot):
    cadastre = lot.cadastral_number
    if snapshot is None or snapshot.geo_confidence != "high":
        return False
    metadata = snapshot.metadata_json or {}
    if (metadata.get("cadastral_number") != cadastre
            or metadata.get("query") != cadastre
            or metadata.get("error")
            or coordinate_region_sanity_rejection_reason(
                lot.current_geo_lat, lot.current_geo_lon, lot.region_code)):
        return False
    # Older trusted current projections predate response hashing. They still
    # require the registry's own cadastral identity in the stored response.
    # This branch never creates a projection from history.
    if not metadata.get("verified_response_sha256"):
        return (metadata.get("source") == "nspd" and metadata.get("status") == "GEOCODED"
                and (metadata.get("info") or {}).get("Кадастровый номер") == cadastre)
    if not re.fullmatch(r"[a-fA-F0-9]{64}", str(metadata["verified_response_sha256"])):
        return False
    try:
        url = urlsplit(metadata.get("primary_source_url", ""))
        checked = datetime.fromisoformat(metadata.get("primary_checked_at_utc", ""))
    except (ValueError, TypeError):
        return False
    observed = snapshot.observed_at
    observed = observed.replace(tzinfo=timezone.utc) if observed.tzinfo is None else observed
    if (url.scheme != "https" or url.hostname != "nspd.gov.ru" or url.username or url.password
            or url.path != "/api/geoportal/v2/search/geoportal"
            or parse_qs(url.query).get("query") != [cadastre]
            or checked.tzinfo is None or checked > observed):
        return False
    return True
