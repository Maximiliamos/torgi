import hashlib
import json

import pytest

from bankrotai.services.geo_independent_benchmark import compare, evaluate, polygon_state, read_rows

NOW = "2026-12-01T09:00:00+00:00"


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def row(key="parcel", external="p1", level="parcel"):
    o, inp, identity = sha(key), sha(key+"input"), sha(key+"identity")
    polygon = {"type":"Polygon","crs":"EPSG:4326","coordinates":[[[39,57],[40,57],[40,58],[39,58],[39,57]],
               [[39.4,57.4],[39.6,57.4],[39.6,57.6],[39.4,57.6],[39.4,57.4]]]}
    return {"object_key":o,"input_sha256":inp,"observed_at":NOW,"publications":[
        {"source_system":"test.ru","external_id":external,"processed_id":1}],
        "region":"76","settlement_type":"rural","asset_type":"land",
        "truth":{"kind":"official_publication","origin":"official_publication","reviewed":True,
                 "object_key":o,"checked_at":NOW,"evidence_sha256":sha("truth"),"identity_sha256":identity,
                 "street_sha256":sha("street"),"locality_sha256":sha("town"),"level":level,"geometry":polygon},
        "answers":{}}


def answer(r, **changes):
    return {"state":"single","raw_response_retained":True,"object_key":r["object_key"],"input_sha256":r["input_sha256"],
            "checked_at":NOW,"evidence_sha256":sha("response"),"point":[57.2,39.2],
            "identity_sha256":r["truth"]["identity_sha256"],"street_sha256":sha("street"),
            "locality_sha256":sha("town"),"level":r["truth"]["level"],**changes}


@pytest.mark.parametrize("changes,expected", [
    ({},("correct","inside_independent_polygon_exact_identity")),
    ({"point":[39.2,57.2]},("false","lat_lon_swapped")),
    ({"point":[57.5,39.5]},("false","outside_independent_polygon")),
    ({"point":[57,39.5]},("ambiguous","boundary_or_invalid_independent_geometry")),
    ({"street_sha256":sha("wrong")},("false","street_mismatch")),
    ({"level":"locality"},("false","locality_center_not_object")),
    ({"level":"building"},("ambiguous","result_object_type_differs")),
    ({"input_sha256":sha("other")},("ambiguous","retained_observation_unbound")),
    ({"state":"no_match"},("missing","explicit_no_match_receipt")),
])
def test_evidence_outcomes(changes,expected):
    r=row(); r["answers"]["photon:address"]=answer(r,**changes)
    assert evaluate(r,"photon:address")[:2]==expected


def test_not_provider_own_or_same_underlying_dataset_truth():
    r=row(); r["truth"].update(kind="verified_primary_receipt",origin="nspd")
    r["answers"]={m:answer(r) for m in ("nspd:cadastral","nspdmps:cadastral","photon:address")}
    assert evaluate(r,"nspd:cadastral")[0]=="no_independent_truth"
    assert evaluate(r,"nspdmps:cadastral")[0]=="no_independent_truth"
    assert evaluate(r,"photon:address")[0]=="correct"
    assert evaluate(r,"nominatim:address")[0]=="missing_saved_response"


def test_units_same_building_remain_unique_and_gains_same_objects(tmp_path):
    a,b=row("unit1","1","premise"),row("unit2","2","premise")
    a["answers"]["photon:address"]=answer(a,level="building")
    a["answers"]["nspd:cadastral"]=answer(a)
    b["answers"]["photon:address"]=answer(b)
    f=tmp_path/"snapshot.jsonl"; f.write_text("\n".join(json.dumps(r) for r in (a,b)),encoding="utf-8")
    report=compare(read_rows(f),["photon:address","nspd:cadastral"])
    assert report["objects"]==report["publications"]==2
    assert [m["incremental_verified_correct"] for m in report["methods"]]==[1,1]
    assert report["methods"][1]["missing_saved_response"]==1
    assert len(report["decisions"])==4
    assert "point" not in json.dumps(report)
    with pytest.raises(ValueError,match="Duplicate object"):
        compare([a,a],["photon:address"])


def test_geometry_no_projection_guess():
    r=row(); g=r["truth"]["geometry"]
    assert polygon_state((57.2,39.2),g)=="inside"
    assert polygon_state((57.5,39.5),g)=="outside"
    assert polygon_state((57.2,39.2),{**g,"crs":"EPSG:3857"})=="invalid"


def test_retained_normalized_snapshot_does_not_establish_truth_or_gain():
    r=row(); r["truth"]=None
    r["answers"]["photon:address"]={"state":"stored_selected","object_key":r["object_key"],
        "checked_at":NOW,"evidence_sha256":sha("stored_snapshot")}
    result=compare([r],["photon:address"])["methods"][0]
    assert result["no_independent_truth"]==result["retained_normalized_only"]==result["raw_response_missing"]==1
    assert result["correct"]==result["verified_judgements"]==0


def test_shared_sample_adapter_refuses_changed_receipt_and_keeps_redacted_identity():
    from scripts.prepare_geo_independent_sample import prepare
    sample=[{"source":"akosta.info","source_lot_id":7,"processed_lot_id":2,"external_id":None,
        "asset_address":"", "source_cadastres":[],"processed_cadastres":[],"source_region":"76",
        "region":"76","category":"land","independent_truth":"not_established",
        "stored_snapshots":[{"id":44,"provider":"nspd","observed_at":NOW}]}]
    metadata=[{"id":44,"lot_id":2,"geo_source":"nspd","geo_method":"cadastral","observed_at":NOW}]
    result=prepare(sample,metadata,{"snapshot_at_utc":NOW})
    assert result[0]["truth"] is None and result[0]["publications"][0]["external_id"] is None
    assert compare(result,["nspd:cadastral"])["methods"][0]["retained_normalized_only"]==1
    metadata[0]["lot_id"]=99
    with pytest.raises(ValueError, match="changed"):
        prepare(sample,metadata,{"snapshot_at_utc":NOW})

def test_retained_control_descriptive_only():
    from bankrotai.services.geo_retained_control import describe_retained_control

    sha = "a"*64
    base = {"id":1,"source_id":2,"source_system":"torgi.gov.ru","audit_id":3,
            "created_at":"2026-11-20T00:28:33","exact_source_cadastre":True,
            "receipt_sha256":sha}
    metadata = [{**base,"snapshot_id":4,"geo_source":"nspd","geometry_type":"Polygon","snapshot_receipt_sha":sha},
                {**base,"snapshot_id":5,"geo_source":"photon","geometry_type":None,"snapshot_receipt_sha":None}]
    poly = {"id":4,"lot_id":1,"geo_source":"nspd","receipt_sha256":sha,
            "geometry":{"type":"Polygon","coordinates":[[[39,57],[40,57],[40,58],[39,58],[39,57]]]}}
    point = {"id":5,"lot_id":1,"geo_source":"photon","lat":57.5,"lon":39.5}
    report = describe_retained_control(metadata,[poly,point])
    assert report["agreement"] == {"inside":1}
    assert report["verified_judgements"] == report["original_provider_responses_verified"] == 0
    assert describe_retained_control(metadata,[poly,{**point,"lat":59}])["agreement"] == {"outside":1}
    assert describe_retained_control(metadata,[poly,{**point,"lat":57}])["agreement"] == {"boundary":1}
    assert describe_retained_control(metadata,[{**poly,"receipt_sha256":"b"*64},point])["agreement"] == {"missing_exact_pair":1}
    assert describe_retained_control([{**metadata[0],"exact_source_cadastre":False},metadata[1]],
                                     [poly,point])["agreement"] == {"no_exact_source_binding":1}
