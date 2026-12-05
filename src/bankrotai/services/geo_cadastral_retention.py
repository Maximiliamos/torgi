"""Keep an already trusted registry point through non-spatial source edits."""
from datetime import datetime, timezone
import re
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from bankrotai.db import LotGeoSnapshot
from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason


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
