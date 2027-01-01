import base64
import hashlib
import json
from copy import deepcopy
from datetime import datetime,timezone

from bankrotai.services.geo_publication_reuse_audit import assess_reuse,plan_native_parcel_handoff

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

def native_handoff_sample():
    t,d,c=sample()
    for index,row in enumerate((t,d),1):
        row.update(processed_id=index,source_id=index+10,source_input_sha256=H,
                   geo_input_hash=H,recomputed_geo_input_hash=H,geo_input_hash_matches=True,
                   external_id_sha256=str(index)*64)
    feature={"type":"Feature","properties":{"categoryName":"\u0417\u0435\u043c\u0435\u043b\u044c\u043d\u044b\u0439 \u0443\u0447\u0430\u0441\u0442\u043e\u043a","options":{"cad_num":N}},
             "geometry":{"type":"Polygon","coordinates":[[[39.7,57.5],[39.9,57.5],[39.9,57.7],[39.7,57.7],[39.7,57.5]]]}}
    body=json.dumps({"features":[feature]}).encode()
    receipt={"provider":"nspd","http_status":200,"cadastral_number":N,
             "checked_at_utc":"2027-01-01T10:00:00+00:00",
             "source_url":f"https://nspd.gov.ru/api/geoportal/v2/search/geoportal?query={N}&thematicSearchId=1",
             "response_sha256":hashlib.sha256(body).hexdigest(),"response_base64":base64.b64encode(body).decode()}
    d["snapshot"].update(id=100,source_input_sha256=d["source_input_sha256"],verified_response_sha256=receipt["response_sha256"],
                         primary_checked_at_utc=receipt["checked_at_utc"],primary_source_url=receipt["source_url"])
    c[0]["cache_key_sha256"]="b"*64
    return t,d,c,receipt,feature


def test_handoff_only_binds_receipt_never_allows_save():
    t,d,c,r,_=native_handoff_sample()
    out=plan_native_parcel_handoff(t,d,c,r,now=NOW)
    assert out["status"]=="native_receipt_bound_pending_independent_validation"
    assert "independent_parcel_geometry_crs_and_interior_point" in out["required_validations"]
    assert "independent_exact_source_single_asset_scope" in out["required_validations"]
    assert out["points_written"]==out["network_requests"]==out["queue_tasks_created"]==0
    assert "point" not in out and "response_base64" not in json.dumps(out)
    assert len(out["binding_sha256"])==64


def test_handoff_legacy_missing_digest_or_body_cannot_synthesize_receipt():
    t,d,c,r,_=native_handoff_sample()
    assert plan_native_parcel_handoff(t,d,c,None,now=NOW)["reason"]=="native_response_receipt_missing"
    del d["snapshot"]["verified_response_sha256"]
    assert plan_native_parcel_handoff(t,d,c,r,now=NOW)["reason"]=="native_response_digest_not_bound_to_donor"


def test_handoff_rejects_wrong_endpoint_and_frozen_input_drift():
    t,d,c,r,_=native_handoff_sample()
    r["source_url"]=d["snapshot"]["primary_source_url"]="https://example.invalid/other"
    assert plan_native_parcel_handoff(t,d,c,r,now=NOW)["reason"]=="native_response_endpoint_mismatch"
    t,d,c,r,_=native_handoff_sample()
    t["recomputed_geo_input_hash"]="c"*64
    assert plan_native_parcel_handoff(t,d,c,r,now=NOW)["reason"]=="frozen_source_or_projection_identity_missing"


def test_handoff_rejects_tampered_or_duplicate_provider_response():
    t,d,c,r,feature=native_handoff_sample()
    r["response_base64"]=base64.b64encode(b"{}").decode()
    assert plan_native_parcel_handoff(t,d,c,r,now=NOW)["reason"]=="receipt_digest_or_size_invalid"
    body=json.dumps({"features":[feature,feature]}).encode()
    r["response_base64"]=base64.b64encode(body).decode()
    r["response_sha256"]=d["snapshot"]["verified_response_sha256"]=hashlib.sha256(body).hexdigest()
    assert plan_native_parcel_handoff(t,d,c,r,now=NOW)["reason"]=="exact_feature_missing_or_multiple"


def test_handoff_rejects_expired_raw_receipt_even_fresh_cache():
    t,d,c,r,_=native_handoff_sample()
    r["checked_at_utc"]=d["snapshot"]["primary_checked_at_utc"]="2026-12-30T12:00:00+00:00"
    assert plan_native_parcel_handoff(t,d,c,r,now=NOW)["reason"]=="receipt_older_than_24h"

def test_handoff_cache_recycled_key_invalidates_fingerprint():
    t,d,c,r,_=native_handoff_sample()
    before=plan_native_parcel_handoff(t,d,c,r,now=NOW)
    c[0]["expires_at"]="2027-01-01T14:00:00Z"
    after=plan_native_parcel_handoff(t,d,c,r,now=NOW)
    assert after["binding_sha256"]!=before["binding_sha256"]
    del c[0]["cache_key_sha256"]
    assert plan_native_parcel_handoff(t,d,c,r,now=NOW)["reason"]=="cache_identity_not_retained"
