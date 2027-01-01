"""Offline QA of conflicting retained points; never changes or chooses coordinates."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from itertools import combinations
import hashlib
import json
import math
from pathlib import Path
import re

from bankrotai.regions import normalize_region_code, region_code_from_cadastral_number
from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason
from bankrotai.services.geo_independent_benchmark import (
    EXCLUDED, _hash, _invalid_constant, _observed_by, _point, _time, _unique_fields, polygon_state,
)

KN = re.compile(r"\d{2}:\d{2}:\d{6,7}:\d{1,10}")
ROLES = {"parcel", "building", "premise"}
MAX_ROWS, MAX_GROUP, MAX_LINE, MAX_BYTES = 5000, 50, 512 * 1024, 64 * 1024 * 1024


def normalized_kn(value):
    if not isinstance(value, str):
        return None
    value = re.sub(r"\s+", "", value)
    return value if KN.fullmatch(value) else None


def _distance(a, b):
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    h = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return round(2*6371000*math.asin(math.sqrt(min(1.0, max(0.0, h)))), 3)


def _inspect(row, cutoff):
    kn = normalized_kn(row["cadastral_number"])
    expected = region_code_from_cadastral_number(kn)
    regions = {normalize_region_code(row.get(k)) for k in
               ("region_code", "source_region_code", "address_region_code") if row.get(k)}
    reasons = []
    if not expected or not regions or None in regions:
        reasons.append("region_unproven")
    elif regions != {expected}:
        reasons.append("source_cadastral_region_conflict")
    if (row.get("active") is not True or row.get("source_active") is not True
            or row.get("source_archived") is not False):
        reasons.append("publication_activity_unproven")
    if (type(row.get("source_lot_id")) is not int or row["source_lot_id"]<1
            or row.get("source_identity_proven") is not True or not _hash(row.get("source_identity_evidence_sha256"))
            or normalized_kn(row.get("source_cadastral_number")) != kn):
        reasons.append("native_identity_unproven")
    numbers = row.get("cadastral_numbers")
    if (not isinstance(numbers, list) or not numbers
            or any(normalized_kn(k) != kn for k in numbers)):
        reasons.append("asset_scope_unproven_or_multiple")
    role = row.get("role")
    if role not in ROLES or row.get("role_proven") is not True or not _hash(row.get("role_evidence_sha256")):
        reasons.append("asset_role_unproven")
    if (row.get("needs_geo_check") is not False or not _hash(row.get("input_sha256"))
            or row.get("input_sha256") != row.get("stored_geo_input_sha256")):
        reasons.append("current_geo_input_stale_or_unproven")
    point = _point(row.get("point"))
    if point is None:
        reasons.append("point_missing" if row.get("point") is None else "point_invalid")
    elif row.get("crs") != "EPSG:4326":
        reasons.append("crs_unproven")
        point = None
    elif expected and coordinate_region_sanity_rejection_reason(point[0], point[1], expected) == "region_bounds_mismatch":
        reasons.append("point_outside_region_envelope")
    if (type(row.get("snapshot_id")) is not int or row["snapshot_id"] < 1
            or row.get("current_snapshot_bound") is not True
            or not _observed_by(row.get("observed_at"), cutoff)
            or not _observed_by(row.get("source_checked_at"), cutoff)
            or not isinstance(row.get("provider"), str) or not row["provider"]
            or not isinstance(row.get("method"), str) or not row["method"]
            or normalized_kn(row.get("geo_cadastral_number")) != kn or row.get("geo_precision") != role):
        reasons.append("point_provenance_or_precision_unproven")
    age = None
    if _observed_by(row.get("source_checked_at"), cutoff):
        age = round((datetime.fromisoformat(cutoff)-datetime.fromisoformat(row["source_checked_at"])).total_seconds()/86400, 2)
    geometry = row.get("geometry")
    own = polygon_state(point, geometry) if point and geometry is not None else None
    # Geometry is a retained observation, not independent truth. Explicitly
    # flag provenance; raw-verified is never inferred from confidence/approval.
    geometry_digest = hashlib.sha256(json.dumps(geometry,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    geometry_bound = bool(own in {"inside", "outside", "boundary"}
                          and row.get("geometry_bound") is True and row.get("geometry_sha256")==geometry_digest)
    return {"reasons":reasons, "point":point, "role":role, "age_days":age, "geometry":geometry,
            "geometry_bound":geometry_bound, "own_containment":own,
            "raw_proof_verified":row.get("raw_response_verified") is True and _hash(row.get("raw_response_sha256"))}


def _semantic_reasons(row):
    return [reason for reason,condition in (("source_sale_flag_false",row.get("source_sale_eligible") is False),
            ("source_address_conflict",row.get("source_address_conflict") is True),
            ("primary_asset_conflict",row.get("primary_asset_conflict") is True)) if condition]

def _contour_relation(a,b):
    kinds={"Polygon","MultiPolygon"}
    poly_a=a.get("retained_geometry_type") in kinds
    poly_b=b.get("retained_geometry_type") in kinds
    if poly_a!=poly_b:return "polygon_vs_point_or_absent"
    x,y=a.get("retained_geometry_digest"),b.get("retained_geometry_digest")
    if not (poly_a and poly_b and isinstance(x,str) and isinstance(y,str) and len(x)==len(y)
            and re.fullmatch(r"(?:[a-f0-9]{32}|[a-f0-9]{64})",x) and re.fullmatch(r"(?:[a-f0-9]{32}|[a-f0-9]{64})",y)):
        return "no_two_polygon_proofs"
    return "same_polygon_digest" if x==y else "different_polygon_digest"

def _pair(a, b, left, right):
    p, q = left["point"], right["point"]
    distance = _distance(p,q) if p and q else None
    a_contains_b = polygon_state(q,left["geometry"]) if q and left["geometry_bound"] else None
    b_contains_a = polygon_state(p,right["geometry"]) if p and right["geometry_bound"] else None
    if any("source_cadastral_region_conflict" in x["reasons"] for x in (left,right)):
        status = "region_conflict"
    elif any("asset_scope_unproven_or_multiple" in x["reasons"] for x in (left,right)) or (
            left["role"] in ROLES and right["role"] in ROLES and left["role"] != right["role"]):
        status = "distinct_or_unproven_asset_scope"
    elif left["reasons"] or right["reasons"]:
        status = "identity_or_geo_provenance_unproven"
    elif p == q:
        status = "same_point_consistent_not_truth"
    elif (left["own_containment"] == "inside" and right["own_containment"] == "inside"
          and a_contains_b == b_contains_a == "inside"):
        status = "different_points_compatible_retained_contours"
    elif a_contains_b == "outside" or b_contains_a == "outside":
        status = "different_points_contour_disagreement"
    else:
        status = "different_points_same_identity"
    # Exact same native publication identity is not established by cadastre,
    # canonical ID, or duplicate_of alone. A distinct supply sale stays distinct.
    duplicate = a["source_system"] == b["source_system"] and a["external_id_sha256"] == b["external_id_sha256"]
    return {"left":a["processed_id"], "right":b["processed_id"], "status":status,
            "same_publication_identity":duplicate, "distance_m":distance,
            "point_relation":"unavailable" if p is None or q is None else "identical" if p==q else "different",
            "left_contains_right":a_contains_b, "right_contains_left":b_contains_a,
            "same_provider":a.get("provider")==b.get("provider"),
            "same_building_key":_hash(a.get("building_key")) and a.get("building_key")==b.get("building_key"),
            "both_source_asset_address_corroborated":a.get("source_asset_address_corroborated") is True and b.get("source_asset_address_corroborated") is True,
            "retained_contour_digest_relation":_contour_relation(a,b),
            "same_geometry_sha256":_hash(a.get("geometry_sha256")) and a.get("geometry_sha256")==b.get("geometry_sha256")}


def audit(rows, *, cutoff, group_counts):
    if not _time(cutoff) or not isinstance(group_counts,dict) or len(rows)>MAX_ROWS:
        raise ValueError("Invalid snapshot boundary")
    groups: dict = defaultdict(list)
    ids: set = set()
    for row in rows:
        kn = normalized_kn(row.get("cadastral_number"))
        if (not kn or row.get("source_system") in EXCLUDED
                or not isinstance(row.get("source_system"),str) or not _hash(row.get("external_id_sha256"))
                or type(row.get("processed_id")) is not int or row["processed_id"]<1 or (kn,row["processed_id"]) in ids
                or (row.get("source_lot_id") is not None and (type(row["source_lot_id"]) is not int or row["source_lot_id"]<1))):
            raise ValueError("Invalid or repeated publication binding")
        ids.add((kn,row["processed_id"]))
        groups[kn].append(row)
    actual = {kn:len(group) for kn,group in groups.items()}
    if actual != group_counts or any(not 2<=len(group)<=MAX_GROUP for group in groups.values()):
        raise ValueError("Incomplete or oversized conflict cohort")
    pub_keys = set()
    counts: Counter = Counter()
    projection_ids: set[int] = set()
    result = []
    for kn, group in sorted(groups.items()):
        group = sorted(group,key=lambda row:row["processed_id"])
        inspected = [_inspect(row,cutoff) for row in group]
        pairs = [_pair(group[i],group[j],inspected[i],inspected[j]) for i,j in combinations(range(len(group)),2)]
        pub = {(row["source_system"],row["external_id_sha256"]) for row in group}
        pub_keys |= pub
        projection_ids.update(row["processed_id"] for row in group)
        pair_counts = Counter(pair["status"] for pair in pairs)
        counts.update(pair_counts)
        hard = {"source_cadastral_region_conflict","point_invalid","point_outside_region_envelope"}
        candidates = []
        for row, info in zip(group,inspected,strict=True):
            reasons = info["reasons"]
            # These are QA review-hold candidates, not deletion or proof of a
            # replacement. An envelope mismatch alone is not exact boundary proof.
            candidates.append({"processed_id":row["processed_id"],"source_lot_id":row["source_lot_id"],
                               "source_system":row["source_system"],"external_id_sha256":row["external_id_sha256"],
                               "snapshot_id":row.get("snapshot_id"),"provider":row.get("provider"),"method":row.get("method"),
                               "role":row.get("role"),"geo_precision":row.get("geo_precision"),"source_checked_at":row.get("source_checked_at"),
                               "input_sha256":row.get("input_sha256"),"reasons":reasons,"source_semantic_review_reasons":_semantic_reasons(row),"age_days":info["age_days"],
                               "own_containment":info["own_containment"],"raw_proof_verified":info["raw_proof_verified"],
                               "review_hold_candidate":bool(hard.intersection(reasons)) or (
                                    info["geometry_bound"] and info["own_containment"]=="outside")})
        result.append({"cadastral_number":kn,"projection_count":len(group),"unique_publications":len(pub),
                       "unique_valid_points":len({info["point"] for info in inspected if info["point"]}),
                       "pair_counts":dict(pair_counts),"review_required":any(pair["status"]!="same_point_consistent_not_truth" for pair in pairs),
                       "pair_point_relations":dict(Counter(p["point_relation"] for p in pairs)),"max_distance_m":max((p["distance_m"] for p in pairs if p["distance_m"] is not None),default=None),
                       "pairs":pairs,"publications":candidates})
    semantic: dict = defaultdict(set)
    for group in result:
        for item in group["publications"]:
            for reason in item["source_semantic_review_reasons"]:semantic[reason].add(item["processed_id"])
    semantic_ids={pid for values in semantic.values() for pid in values}
    return {"snapshot_at":cutoff,"unique_cadastral_groups":len(groups),"projection_count":len(projection_ids),"group_memberships":len(rows),
            "unique_publications":len(pub_keys),"pair_counts":dict(counts),"groups":result,
            "manual_review_groups":sum(group["review_required"] for group in result),
            "review_hold_candidates":len({item["processed_id"] for group in result for item in group["publications"] if item["review_hold_candidate"]}),
            "source_semantic_review_publications":len(semantic_ids),
            "source_semantic_review_by_reason":{reason:len(pids) for reason,pids in semantic.items()},
            "source_semantic_review_groups":sum(any(item["source_semantic_review_reasons"] for item in group["publications"]) for group in result),
            "replacement_points_selected":0,"deleted_publications":0,"semantics":"descriptive_conflict_review_not_accuracy_or_automatic_quarantine"}


def read_snapshot(path):
    rows: list[dict] = []
    total = 0
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for line in iter(lambda:handle.readline(MAX_LINE+1),b""):
            total += len(line)
            if len(rows)>=MAX_ROWS or len(line)>MAX_LINE or total>MAX_BYTES:
                raise ValueError("Snapshot exceeds audit budget")
            row = json.loads(line,object_pairs_hook=_unique_fields,parse_constant=_invalid_constant)
            if not isinstance(row,dict):raise ValueError("Invalid row")
            rows.append(row)
            digest.update(line)
    return rows,digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot",type=Path)
    parser.add_argument("manifest",type=Path)
    args = parser.parse_args()
    if args.manifest.stat().st_size>512*1024:raise ValueError("Manifest exceeds budget")
    meta = json.loads(args.manifest.read_text(encoding="utf-8"),object_pairs_hook=_unique_fields,parse_constant=_invalid_constant)
    rows,sha = read_snapshot(args.snapshot)
    if meta.get("schema_version")!=1 or meta.get("complete_group_scope") is not True or meta.get("snapshot_sha256")!=sha:
        raise ValueError("Unproven or changed conflict cohort")
    report = audit(rows,cutoff=meta["snapshot_at"],group_counts=meta["group_counts"])
    print(json.dumps({**report,"snapshot_sha256":sha,"scalar_group_counts":meta.get("scalar_group_counts"),
                      "scalar_publications":meta.get("scalar_publications")},ensure_ascii=True))


if __name__=="__main__":
    main()
