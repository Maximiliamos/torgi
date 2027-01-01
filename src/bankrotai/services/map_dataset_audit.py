"""Compare exact retained map memberships; describe today's eligibility evidence.

No map promotion, archival, repair or storage mutation. The DB state used for
reasons is the audit snapshot, NOT a proof of why an older map omitted a lot.
Run as ``python -m bankrotai.services.map_dataset_audit OLD_VERSION NEW_VERSION``.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from math import isfinite

from sqlalchemy import select, text

from bankrotai.db import MapDataset, MapTile, ProcessedLot, SessionLocal, SourceLot
from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason
from bankrotai.regions import normalize_region_code
from bankrotai.services.map_builder import MAX_WEB_MERCATOR_LAT, POINT_ZOOM
from bankrotai.services.geo_building_projection import public_geo_projection_condition
from bankrotai.services.map_bundle_store import normalize_map_region_code
from bankrotai.services.map_lifecycle import terminal_status_condition
from bankrotai.services.map_property_eligibility import (
    map_property_rejection_reason, map_property_evidence_columns, map_source_join_condition,
)

MAX_POINTS = 250_000
BATCH_SIZE = 500


def dataset_membership(session, dataset):
    """Reject partial/preflight-only manifests rather than reporting false losses."""
    if dataset.status not in {"ready", "rejected", "failed"}:
        raise ValueError(f"Dataset {dataset.version} is not immutable: {dataset.status}")
    if not 0 <= dataset.point_count <= MAX_POINTS or not 0 < dataset.tile_count <= 15 * MAX_POINTS:
        raise ValueError(f"Dataset {dataset.version} has unavailable or out-of-bounds tile metadata")
    ids: set[int] = set()
    rows = session.scalars(select(MapTile.payload_json).where(
        MapTile.dataset_id == dataset.id, MapTile.z == POINT_ZOOM,
    ).execution_options(yield_per=200))
    for tile_number, payload in enumerate(rows, start=1):
        if tile_number > min(dataset.tile_count, MAX_POINTS):
            raise ValueError(f"Dataset {dataset.version} has too many point tiles")
        if (not isinstance(payload, dict) or not isinstance(payload.get("features"), list)
                or not payload["features"]):
            raise ValueError(f"Dataset {dataset.version} contains malformed point tiles")
        for feature in payload["features"]:
            if (not isinstance(feature, dict) or feature.get("kind") != "lot"
                    or type(feature.get("id")) is not int or feature["id"] <= 0):
                raise ValueError(f"Dataset {dataset.version} contains an invalid point identity")
            lot_id = feature["id"]
            if lot_id in ids or len(ids) >= MAX_POINTS:
                raise ValueError(f"Dataset {dataset.version} contains duplicate or excessive identities")
            ids.add(lot_id)
    if len(ids) != dataset.point_count:
        raise ValueError(f"Dataset {dataset.version} membership incomplete: declared {dataset.point_count}, read {len(ids)}")
    return ids


def current_exclusion_reason(row):
    if row is None:
        return "processed_row_missing"
    if row["duplicate_of_id"] is not None:
        return "duplicate_projection"
    if row["processed_terminal"] or row["source_terminal"]:
        return "terminal_status_in_db"
    if row["is_archived"] or row["primary_source_archived"] or row["primary_source_active"] is False:
        return "archived_or_inactive_in_db"
    if row.get("public_geo_projection_available") is False:
        return "building_precision_unverified"
    lat, lon = row["centroid_lat"], row["centroid_lon"]
    if lat is None or lon is None:
        return "missing_current_coordinates"
    if not (isfinite(lat) and isfinite(lon) and -MAX_WEB_MERCATOR_LAT <= lat <= MAX_WEB_MERCATOR_LAT and -180 <= lon <= 180):
        return "coordinates_outside_map_bounds"
    rejection = map_property_rejection_reason(row)
    if rejection:
        return rejection
    from bankrotai.services.geo_parking_precision import parking_map_point_rejection
    if rejection := parking_map_point_rejection(row):
        return rejection
    raw_region = row["region_code"]
    if coordinate_region_sanity_rejection_reason(lat, lon, raw_region) == "unsupported_region_code":
        return "unsupported_region_code"
    bundle_region = normalize_map_region_code(raw_region, row["cadastral_number"])
    rejection = coordinate_region_sanity_rejection_reason(lat, lon, bundle_region)
    if rejection:
        return "bundle_" + rejection
    region = normalize_region_code(bundle_region) or normalize_region_code(raw_region) or raw_region
    rejection = coordinate_region_sanity_rejection_reason(lat, lon, region)
    if rejection:
        return rejection
    return "no_current_exclusion_found_requires_historical_check"


def _details(session, ids, change):
    result = []
    ids = sorted(ids)
    for offset in range(0, len(ids), BATCH_SIZE):
        chunk = ids[offset:offset + BATCH_SIZE]
        rows = session.execute(select(
            ProcessedLot.id, ProcessedLot.region_code, ProcessedLot.cadastral_number,
            ProcessedLot.duplicate_of_id, ProcessedLot.is_archived,
            ProcessedLot.current_geo_lat.label("centroid_lat"),
            ProcessedLot.current_geo_lon.label("centroid_lon"),
            public_geo_projection_condition().is_(True).label("public_geo_projection_available"),
            terminal_status_condition(ProcessedLot.auction_status).label("processed_terminal"),
            terminal_status_condition(SourceLot.source_status).label("source_terminal"),
            *map_property_evidence_columns(),
        ).select_from(ProcessedLot).outerjoin(SourceLot, map_source_join_condition()).where(
            ProcessedLot.id.in_(chunk),
        )).mappings()
        by_id = {row["id"]: row for row in rows}
        for lot_id in chunk:
            row = by_id.get(lot_id)
            result.append({
                "processed_lot_id": lot_id,
                "change": change,
                "source_system": (row["identity_source_system"] or "unknown") if row else "unknown",
                "region_code": (row["region_code"] or "unknown") if row else "unknown",
                "current_evidence": current_exclusion_reason(row) if change == "removed" else "added_membership",
            })
    return result


def _group(records, key):
    counts = Counter((r[key], r["change"], r["current_evidence"]) for r in records)
    return [{key: group, "change": change, "current_evidence": evidence, "count": count}
            for (group, change, evidence), count in sorted(counts.items())]


def compare(session, old_version, new_version):
    if old_version == new_version:
        raise ValueError("Choose two different retained dataset versions")
    def find(version):
        dataset = session.scalar(select(MapDataset).where(MapDataset.version == version))
        if dataset is None:
            raise ValueError(f"Dataset not retained: {version}")
        return dataset
    old, new = find(old_version), find(new_version)
    old_ids, new_ids = dataset_membership(session, old), dataset_membership(session, new)
    removed, added = old_ids - new_ids, new_ids - old_ids
    records = _details(session, removed, "removed") + _details(session, added, "added")
    return {
        "audited_at_utc": datetime.now(timezone.utc).isoformat(),
        "evidence_semantics": "exact_dataset_membership_current_db_evidence_not_historical_causation",
        "old_version": old_version, "new_version": new_version,
        "old_status": old.status, "new_status": new.status,
        "old_is_current": old.is_current, "new_is_current": new.is_current,
        "old_points": len(old_ids), "new_points": len(new_ids),
        "removed": len(removed), "added": len(added), "retained": len(old_ids & new_ids),
        "by_source": _group(records, "source_system"), "by_region": _group(records, "region_code"),
        "lots": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_version")
    parser.add_argument("new_version")
    args = parser.parse_args()
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '20s'"))
        print(json.dumps(compare(session, args.old_version, args.new_version), ensure_ascii=False))


if __name__ == "__main__":
    main()
