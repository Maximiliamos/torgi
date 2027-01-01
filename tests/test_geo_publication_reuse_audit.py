from copy import deepcopy
from datetime import datetime,timezone

from bankrotai.services.geo_publication_reuse_audit import assess_reuse

NOW=datetime(2027,1,1,12,tzinfo=timezone.utc)
N="76:23:010101:1"
H="a"*64


def sample():
    common=dict(primary_cadastre=N,cadastres=[N],source_cadastres=[N],active=True,
        archived=False,duplicate_of_id=None,source_active=True,source_archived=False,
        exact_source_identity=True,native_identity_verified=True,source_address_conflict=False,
        source_sale_eligible=True,region_code="76",source_region_code="76",
        source_role_receipts=[{"kn":N,"role":"land","evidence_fragment_sha256":H}])
    target={**deepcopy(common),"source_system":"a","current_point":None,
            "unique_point_flags":{"priority_same_region_unflagged_unique_point":True}}
    donor={**deepcopy(common),"source_system":"b","current_point":[57.6,39.8],
           "needs_geo_check":False,"current_geo_source":"nspd","current_geo_confidence":"high",
           "geo_input_hash_matches":True,"current_snapshot_match_count":1,
           "snapshot":{"source":"nspd","method":"cadastral","confidence":"high","cadastral_number":N,
              "query_is_exact_cadastre":True,"current_point_matches":True,"source_identity_matches":True,
              "source_lot_id_matches":True,"source_input_hash_matches":True,"point":[57.6,39.8],
              "current_source_field_matches":{"cadastral_number":True,"title":True},
              "type":"Polygon","has_boundary":True,"geometry_sha256":H}}
    cache={"kn":N,"contract":"exact-input-v3","source":"nspd","confidence":"high",
           "exact_returned_kn":True,"observed_at":"2027-01-01T10:00:00Z",
           "expires_at":"2027-01-01T13:00:00Z","point":[57.6,39.8],
           "geometry_type":"Polygon","geometry_sha256":H}
    return target,donor,[cache]


def test_exact_candidate_is_only_stock_replay_review():
    t,d,c=sample()
    assert assess_reuse(t,d,c,now=NOW)=="candidate_for_stock_cache_replay_with_independent_final_validation"


def test_same_number_and_point_are_not_proof():
    t,d,c=sample();d["native_identity_verified"]=False
    assert assess_reuse(t,d,c,now=NOW)=="publication_or_native_identity_unverified"
    t,d,c=sample();d["source_cadastres"].append("76:23:010101:2")
    assert assess_reuse(t,d,c,now=NOW)=="exact_single_asset_role_unverified"


def test_conflicting_group_or_stale_input_rejected():
    t,d,c=sample();t["conflict_kn"]=[N]
    assert assess_reuse(t,d,c,now=NOW)=="same_cadastre_conflicting_or_unproven_point_group"
    t,d,c=sample();d["geo_input_hash_matches"]=False
    assert assess_reuse(t,d,c,now=NOW)=="donor_current_point_unverified"


def test_old_snapshot_and_address_point_not_reused():
    t,d,c=sample();d["snapshot"]["current_point_matches"]=False
    assert assess_reuse(t,d,c,now=NOW)=="exact_current_snapshot_unverified"
    t,d,c=sample();d["snapshot"]["type"]="Point"
    assert assess_reuse(t,d,c,now=NOW)=="donor_exact_object_boundary_unproven"


def test_cache_expiry_and_conflict():
    t,d,c=sample();c[0]["expires_at"]="2027-01-01T11:00:00Z"
    assert assess_reuse(t,d,c,now=NOW)=="fresh_exact_stock_cache_missing"
    t,d,c=sample();other=deepcopy(c[0]);other["point"]=[57.7,39.8];c.append(other)
    assert assess_reuse(t,d,c,now=NOW)=="fresh_cache_point_or_boundary_conflict"
