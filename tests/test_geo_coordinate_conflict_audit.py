import hashlib
import json

import pytest

from bankrotai.services.geo_coordinate_conflict_audit import audit

CUT = "2027-01-01T12:00:00+00:00"
CHECKED = "2026-12-30T12:00:00+00:00"
KN = "76:23:010101:1"
SHA = "a"*64


def row(pid, point, **changes):
    return {
        "processed_id":pid,"source_lot_id":pid+1000,"source_system":"torgi.gov.ru",
        "external_id_sha256":f"{pid:064x}","cadastral_number":KN,"source_cadastral_number":KN,
        "cadastral_numbers":[KN],"region_code":"76","source_region_code":"76","address_region_code":"76",
        "source_identity_proven":True,"source_identity_evidence_sha256":SHA,
        "role":"parcel","role_proven":True,"role_evidence_sha256":SHA,
        "active":True,"source_active":True,"source_archived":False,
        "point":point,"crs":"EPSG:4326","snapshot_id":pid+500,"current_snapshot_bound":True,
        "observed_at":CHECKED,"source_checked_at":CHECKED,"provider":"nspd","method":"cadastral",
        "geo_cadastral_number":KN,"geo_precision":"parcel","needs_geo_check":False,
        "input_sha256":SHA,"stored_geo_input_sha256":SHA,**changes,
    }


def run(rows):
    return audit(rows,cutoff=CUT,group_counts={KN:len(rows)})


def point_pair(a,b):
    report=run([a,b])
    assert report["unique_cadastral_groups"]==1 and report["unique_publications"]==2
    assert report["replacement_points_selected"]==report["deleted_publications"]==0
    return report["groups"][0]["pairs"][0]


def test_same_cadastre_is_not_same_publication_and_distance_not_truth():
    a=row(1,[57.6,39.8]); b=row(2,[57.601,39.8])
    pair=point_pair(a,b)
    assert pair["status"]=="different_points_same_identity"
    assert pair["same_publication_identity"] is False and 100<pair["distance_m"]<120
    assert point_pair(a,row(2,[57.6,39.8]))["status"]=="same_point_consistent_not_truth"


def test_same_publication_binding_counted_once_not_deleted():
    a=row(1,[57.6,39.8]); b=row(2,[57.6,39.8],external_id_sha256=a["external_id_sha256"])
    result=run([a,b])
    assert result["projection_count"]==2 and result["unique_publications"]==1
    assert result["groups"][0]["pairs"][0]["same_publication_identity"]


def test_two_retained_points_inside_same_boundary_are_compatible_not_replacement():
    poly={"type":"Polygon","crs":"EPSG:4326","coordinates":[[[39.7,57.5],[39.9,57.5],[39.9,57.7],[39.7,57.7],[39.7,57.5]]]}
    geo={"geometry":poly,"geometry_bound":True,
         "geometry_sha256":hashlib.sha256(json.dumps(poly,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()}
    a=row(1,[57.6,39.8],**geo); b=row(2,[57.61,39.81],**geo)
    assert point_pair(a,b)["status"]=="different_points_compatible_retained_contours"
    bad=row(2,[57.8,39.81],**geo)
    report=run([a,bad])
    assert report["groups"][0]["pairs"][0]["status"]=="different_points_contour_disagreement"
    assert report["review_hold_candidates"]==1
    assert report["groups"][0]["publications"][1]["raw_proof_verified"] is False


@pytest.mark.parametrize("change,expected",[
    ({"source_region_code":"77"},"region_conflict"),
    ({"role":"building","geo_precision":"building"},"distinct_or_unproven_asset_scope"),
    ({"cadastral_numbers":[KN,"76:23:010101:2"]},"distinct_or_unproven_asset_scope"),
    ({"native_identity_verified":True,"source_identity_evidence_sha256":None},"identity_or_geo_provenance_unproven"),
    ({"needs_geo_check":True},"identity_or_geo_provenance_unproven"),
    ({"crs":"EPSG:3857"},"identity_or_geo_provenance_unproven"),
    ({"geo_precision":"building"},"identity_or_geo_provenance_unproven"),
    ({"observed_at":"2027-01-02T00:00:00+00:00"},"identity_or_geo_provenance_unproven"),
    ({"source_checked_at":None},"identity_or_geo_provenance_unproven"),
])
def test_unproven_identity_not_a_point_conflict(change,expected):
    assert point_pair(row(1,[57.6,39.8]),row(2,[57.61,39.81],**change))["status"]==expected


def test_count_incomplete_or_excluded_fails_closed():
    a=row(1,[57.6,39.8]); b=row(2,[57.61,39.8])
    with pytest.raises(ValueError,match="Incomplete"):
        audit([a,b],cutoff=CUT,group_counts={KN:3})
    with pytest.raises(ValueError,match="publication"):
        run([a,{**b,"source_system":"fedresurs.ru"}])
    with pytest.raises(ValueError,match="publication"):
        run([a,a])


def test_multi_group_membership_not_double_counted():
    a=row(1,[57.6,39.8]); b=row(2,[57.61,39.8])
    kn2="76:23:010101:2"
    another={**a,"cadastral_number":kn2,"cadastral_numbers":[KN,kn2]}
    c=row(3,[57.61,39.8],cadastral_number=kn2,source_cadastral_number=kn2,cadastral_numbers=[kn2])
    report=audit([a,b,another,c],cutoff=CUT,group_counts={KN:2,kn2:2})
    assert report["projection_count"]==3 and report["unique_publications"]==3 and report["group_memberships"]==4

def test_shared_adapter_preserves_unknown_evidence_and_exact_denominator(tmp_path):
    from scripts.prepare_shared_coordinate_conflicts import prepare, select_conflicts

    def donor(pid):
        return {"kind":"donor","processed_id":pid,"source_id":pid+1000,"source_system":"torgi.gov.ru",
                "external_id_sha256":f"{pid:064x}","cadastres":[KN],"source_cadastres":[KN],
                "current_point":[57.6,39.8],"current_point_crs":"EPSG:4326","native_role":"land",
                "native_identity_verified":True,"native_role_proven":True,"snapshot":{"id":pid+500,
                "current_point_matches":True},"active":True,"source_active":True,"source_archived":False}
    values=[{"kind":"manifest","schema":"consolidated_geo_proof_v3","as_of":CUT,"active_current_conflict_kn_groups":1,
             "active_current_conflict_publications":2},donor(1),donor(2),
            {"kind":"conflict_group","kn":KN,"active_conflict_ids":[1,2]}]
    path=tmp_path/"shared.jsonl"
    raw="".join(json.dumps(x)+"\n" for x in values).encode()
    path.write_bytes(raw)
    shared,membership,meta=select_conflicts(path,hashlib.sha256(raw).hexdigest())
    rows=prepare(shared,membership)
    report=audit(rows,cutoff=meta["as_of"],group_counts={KN:2})
    assert report["unique_publications"]==2
    assert report["groups"][0]["pairs"][0]["point_relation"]=="identical"
    assert report["groups"][0]["pairs"][0]["status"]=="identity_or_geo_provenance_unproven"
    assert "native_identity_unproven" in report["groups"][0]["publications"][0]["reasons"]
    with pytest.raises(ValueError,match="changed"):
        select_conflicts(path,"b"*64)

def test_source_semantic_review_not_coordinate_error_and_digest_only():
    a=row(1,[57.6,39.8],source_sale_eligible=False,retained_geometry_type="Polygon",
          retained_geometry_digest="a"*32,building_key=SHA,source_asset_address_corroborated=True)
    b=row(2,[57.61,39.8],source_address_conflict=True,retained_geometry_type="Polygon",
          retained_geometry_digest="b"*32,building_key=SHA,source_asset_address_corroborated=True)
    report=run([a,b])
    assert report["source_semantic_review_publications"]==2
    assert report["source_semantic_review_by_reason"]=={"source_sale_flag_false":1,"source_address_conflict":1}
    assert report["review_hold_candidates"]==0
    pair=report["groups"][0]["pairs"][0]
    assert pair["retained_contour_digest_relation"]=="different_polygon_digest"
    assert pair["left_contains_right"] is None and pair["right_contains_left"] is None
    assert pair["same_building_key"] and pair["both_source_asset_address_corroborated"]
    assert point_pair(a,{**b,"retained_geometry_type":None})["retained_contour_digest_relation"]=="polygon_vs_point_or_absent"
