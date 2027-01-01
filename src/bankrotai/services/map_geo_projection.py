"""Use the current GEO projection; snapshots are historical evidence."""
from bankrotai.services.geo_cache_contract import utc_datetime
from bankrotai.db import LotGeoSnapshot


def current_map_geo(lot, snapshot: LotGeoSnapshot | None) -> LotGeoSnapshot | None:
    if lot.current_geo_lat is None or lot.current_geo_lon is None:
        return None
    if (snapshot is not None
            and snapshot.centroid_lat == lot.current_geo_lat
            and snapshot.centroid_lon == lot.current_geo_lon
            and (lot.current_geo_observed_at is None or utc_datetime(snapshot.observed_at) == utc_datetime(lot.current_geo_observed_at))):
        if lot.current_geo_confidence == "building":
            from sqlalchemy import select
            from sqlalchemy.orm import object_session
            from bankrotai.db import ProcessedLot
            from bankrotai.services.geo_building_projection import building_projection_condition

            session = object_session(lot)
            if (session is None or snapshot.id is None or not session.scalar(select(ProcessedLot.id).where(
                    ProcessedLot.id == lot.id, building_projection_condition(snapshot_id=snapshot.id)))):
                return None
        return snapshot
    if lot.current_geo_confidence == 'building':
        return None  # No explicit building marker without its matching evidence snapshot.
    # A current point may exist without a matching historical geometry. Never
    # attach an old shape or old metadata to that point. This object is a view,
    # is not attached to a session and is never inserted into the database.
    return LotGeoSnapshot(lot_id=lot.id, centroid_lat=lot.current_geo_lat,
                          centroid_lon=lot.current_geo_lon, geo_source=lot.current_geo_source or "unknown",
                          geo_confidence=lot.current_geo_confidence or "unknown",
                          observed_at=lot.current_geo_observed_at)
