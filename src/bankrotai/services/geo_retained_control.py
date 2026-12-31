"""Descriptive retained NSPD/Photon agreement, never independent accuracy."""
from collections import Counter, defaultdict

from bankrotai.services.geo_independent_benchmark import EXCLUDED, HASH, _point, polygon_state


def describe_retained_control(metadata, snapshots):
    """Only compare exact replay-linked polygon/point pairs, never adjudicate truth."""
    if len(metadata) > 500 or len(snapshots) > 40:
        raise ValueError("Control cohort limit exceeded")
    grouped: dict = defaultdict(list)
    for item in metadata:
        if item["source_system"] in EXCLUDED:
            raise ValueError("Excluded source in control cohort")
        grouped[item["id"]].append(item)
    if len(grouped) > 20 or len({s["id"] for s in snapshots}) != len(snapshots):
        raise ValueError("Control cohort limit or duplicate snapshot")
    indexed = {s["id"]: s for s in snapshots}
    results = []
    for lot_id, group in sorted(grouped.items()):
        ref = group[0]
        item = {"lot_id":lot_id, "source_system":ref["source_system"],
                "source_lot_id":ref["source_id"], "audit_id":ref["audit_id"],
                "recorded_at":ref["created_at"], "strict_judgement":"no_independent_truth"}
        state = "no_exact_source_binding"
        if all(x["source_id"] == ref["source_id"] and x["exact_source_cadastre"] is True for x in group):
            state = "no_paired_retained_polygon"
            polygons = [x for x in group if x["geo_source"] == "nspd"
                        and x["geometry_type"] in ("Polygon","MultiPolygon")
                        and isinstance(x["receipt_sha256"],str) and HASH.fullmatch(x["receipt_sha256"])
                        and x["receipt_sha256"] == x["snapshot_receipt_sha"]]
            photons = [x for x in group if x["geo_source"] == "photon"]
            if len(polygons) == len(photons) == 1:
                poly, photon = polygons[0], photons[0]
                item.update(polygon_snapshot_id=poly["snapshot_id"], photon_snapshot_id=photon["snapshot_id"],
                            receipt_sha256=poly["receipt_sha256"],
                            polygon_source_checked_at=poly.get("source_checked_at"),
                            photon_observed_at=photon.get("observed_at"),
                            comparison="address_point_vs_cadastral_contour")
                a,b = indexed.get(poly["snapshot_id"]),indexed.get(photon["snapshot_id"])
                state = "missing_exact_pair"
                if (a and b and a["lot_id"] == b["lot_id"] == lot_id and a["geo_source"] == "nspd"
                        and b["geo_source"] == "photon" and a["receipt_sha256"] == poly["receipt_sha256"]
                        and isinstance(a["geometry"],dict)):
                    point = _point([b["lat"],b["lon"]])
                    # LotGeoSnapshot stores the normalized WGS84 geometry from
                    # nspd_result_from_receipt; no transform or CRS guess here.
                    geometry = a["geometry"]
                    state = ("invalid" if point is None or geometry.get("crs","EPSG:4326") != "EPSG:4326"
                             else polygon_state(point,{**geometry,"crs":"EPSG:4326"}))
        item["agreement"] = state
        results.append(item)
    return {"control_publications":len(results), "agreement":dict(Counter(x["agreement"] for x in results)),
            "verified_judgements":0, "original_provider_responses_verified":0, "items":results}

