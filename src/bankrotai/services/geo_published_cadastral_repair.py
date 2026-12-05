"""Restore an unchanged cadastral point already served by the current map."""
import hashlib
import json

from sqlalchemy import select

from bankrotai.db import LotGeoSnapshot, MapDataset, ProcessedLot, SourceLot
from bankrotai.logic import log_action, normalize_status
from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason
from bankrotai.services.geographic_source_identity import geographic_source_identity_available
from bankrotai.services.map_property_eligibility import map_property_eligible
from bankrotai.services.reported_lot_repair import _state


def restore_published_cadastral_points(session, *, dataset_id, snapshot_ids,
                                      apply=False, expected_plan_sha256=None):
    """Preview first; retain original observation times, source facts and history.

    This is an exact projection repair, not fallback geocoding. A legacy registry
    result can be reused only at the identical point currently served publicly,
    for an owned, eligible individual lot with the same primary cadastral number.
    Address-only points, newer conflicting results and existing GEO are excluded.
    """
    from bankrotai.services.map_builder import _dataset_lot_points

    ids = list(snapshot_ids)
    if (not ids or len(ids) > 1000 or len(set(ids)) != len(ids)
            or any(not isinstance(i, int) or isinstance(i, bool) or i < 1 for i in ids)):
        raise ValueError("Expected 1..1000 exact snapshot IDs")
    query = select(MapDataset).where(MapDataset.id == dataset_id)
    dataset = session.scalar(query.with_for_update() if apply else query)
    if dataset is None or not dataset.is_current or dataset.published_at is None:
        raise ValueError("Expected the current published dataset")
    points = _dataset_lot_points(session, dataset.id)
    query = select(LotGeoSnapshot).where(LotGeoSnapshot.id.in_(ids)).order_by(LotGeoSnapshot.id)
    snapshots = list(session.scalars(query.with_for_update() if apply else query))
    if len(snapshots) != len(ids) or len({g.lot_id for g in snapshots}) != len(ids):
        raise ValueError("Expected one existing snapshot per lot")
    items, planned = [], []
    for snapshot in snapshots:
        query = select(ProcessedLot).where(ProcessedLot.id == snapshot.lot_id)
        lot = session.scalar(query.with_for_update() if apply else query)
        query = select(SourceLot).where(
            SourceLot.processed_lot_id == snapshot.lot_id,
            SourceLot.source_system == lot.source_system,
            SourceLot.external_id == lot.external_id,
        ) if lot is not None else select(SourceLot).where(SourceLot.id == -1)
        source = session.scalar(query.with_for_update() if apply else query)
        metadata = snapshot.metadata_json or {}
        cadastre = metadata.get("cadastral_number")
        query = select(LotGeoSnapshot).where(
            LotGeoSnapshot.lot_id == snapshot.lot_id,
            LotGeoSnapshot.geo_source == "nspd",
            LotGeoSnapshot.metadata_json["cadastral_number"].as_string() == cadastre,
        ).order_by(LotGeoSnapshot.observed_at.desc(), LotGeoSnapshot.id.desc()).limit(1)
        latest = session.scalar(query.with_for_update() if apply else query)
        point = points.get(snapshot.lot_id) or {}
        reason = None
        if lot is None or source is None:
            reason = "missing_exact_source_owner"
        elif lot.current_geo_lat is not None or lot.current_geo_lon is not None:
            reason = "current_point_present"
        elif (lot.is_archived or source.is_archived or lot.duplicate_of_id is not None
                or lot.auction_status not in {"active", "scheduled"}
                or normalize_status(source.source_status or "") == "closed"):
            reason = "lot_not_current"
        elif (snapshot.geo_source != "nspd" or snapshot.geo_method != "cadastral"
                or snapshot.geo_confidence != "high" or not cadastre
                or cadastre != lot.cadastral_number or cadastre != source.cadastral_number
                or metadata.get("query") != cadastre or metadata.get("source") != "nspd"
                or metadata.get("status") != "GEOCODED" or metadata.get("error")
                or (metadata.get("info") or {}).get("Кадастровый номер") != cadastre):
            reason = "registry_identity_not_proven"
        elif (snapshot.observed_at > dataset.published_at
                or point.get("_ambiguous_geometry")
                or snapshot.centroid_lat != point.get("lat")
                or snapshot.centroid_lon != point.get("lon")):
            reason = "not_the_published_point"
        elif latest is None or (latest.centroid_lat, latest.centroid_lon) != (
                snapshot.centroid_lat, snapshot.centroid_lon):
            reason = "newer_registry_point_differs"
        elif (coordinate_region_sanity_rejection_reason(
                snapshot.centroid_lat, snapshot.centroid_lon, lot.region_code)
                or not geographic_source_identity_available(session, lot)):
            reason = "source_or_region_not_verified"
        else:
            raw = source.raw_data or {}
            evidence = dict(identity_source_system=lot.source_system, identity_external_id=lot.external_id,
                title=lot.title, description=lot.description, category=lot.category, address=lot.address,
                cadastral_number=lot.cadastral_number, auction_type=source.auction_type,
                source_transaction=raw.get("typeTransaction"),
                official_transaction=(raw.get("raw") or {}).get("typeTransaction"),
                source_sale_eligible=raw.get("source_sale_eligibility"))
            if not map_property_eligible(evidence):
                reason = "not_eligible_property_sale"
        item = dict(lot_id=snapshot.lot_id, snapshot_id=snapshot.id, restorable=reason is None,
            reason=reason, snapshot_state_sha256=_state(snapshot, None),
            source_state_sha256=_state(lot, source), latest_state_sha256=_state(latest, None),
            original_observed_at=snapshot.observed_at.isoformat(), source_fact_changes=0,
            historical_snapshots_deleted=0)
        items.append(item)
        planned.append((lot, snapshot, item))
    digest = hashlib.sha256(json.dumps([_state(dataset, None), items], sort_keys=True).encode()).hexdigest()
    if apply and digest != expected_plan_sha256:
        raise ValueError("Published cadastral repair preview is stale")
    if apply:
        for lot, snapshot, item in planned:
            if not item["restorable"]:
                continue
            lot.current_geo_lat, lot.current_geo_lon = snapshot.centroid_lat, snapshot.centroid_lon
            lot.current_geo_source, lot.current_geo_confidence = snapshot.geo_source, snapshot.geo_confidence
            lot.current_geo_observed_at = snapshot.observed_at
            lot.needs_geo_check, lot.geo_input_hash = True, None
            log_action(session, "operator", "published_cadastral_projection_restore", "lot", str(lot.id),
                {**item, "dataset_id": dataset.id, "dataset_version": dataset.version})
        session.flush()
    return dict(selected=len(items), restorable=sum(i["restorable"] for i in items),
        plan_sha256=digest, items=items, source_fact_changes=0, historical_snapshots_deleted=0)
