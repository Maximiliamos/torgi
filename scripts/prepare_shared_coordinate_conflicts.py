"""Adapt one shared sanitized GEO snapshot to the strict conflict audit schema."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from bankrotai.services.geo_coordinate_conflict_audit import MAX_ROWS, normalized_kn
from bankrotai.services.geo_independent_benchmark import _invalid_constant, _unique_fields

ROLES = {"land":"parcel","parcel":"parcel","building":"building","apartment":"premise","premise":"premise"}


def _utc(value):
    # The selected PostgreSQL timestamps are explicitly UTC-naive in DB.
    if not isinstance(value,str):return value
    try:
        parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
        return parsed.replace(tzinfo=timezone.utc).isoformat() if parsed.tzinfo is None else parsed.isoformat()
    except ValueError:return value


def prepare(rows, membership):
    if not isinstance(membership,dict):
        raise ValueError("Expected exact KN membership mapping")
    indexed = {row["processed_id"]:row for row in rows}
    if len(indexed)!=len(rows):raise ValueError("Duplicate shared projection")
    if set(indexed)!={pid for members in membership.values() for pid in members}:
        raise ValueError("Shared rows do not equal manifest members")
    output = []
    for kn, members in sorted(membership.items()):
        if normalized_kn(kn)!=kn or len(members)!=len(set(members)) or not 2<=len(members)<=50:
            raise ValueError("Invalid group membership")
        for pid in sorted(members):
            row = indexed[pid]
            cadastral_numbers = row.get("cadastres") or []
            source_numbers = row.get("source_cadastres") or []
            if kn not in {normalized_kn(x) for x in cadastral_numbers}:
                raise ValueError("Group absent from publication's actual cadastral numbers")
            source_kn = normalized_kn(source_numbers[0]) if len(source_numbers)==1 else None
            snap = row.get("snapshot") or {}
            receipts=[r for r in row.get("source_role_receipts",[]) if r.get("kn")==kn]
            role=ROLES.get(str(receipts[0].get("role")),"unknown") if len(receipts)==1 else "unknown"
            role_sha=receipts[0].get("evidence_fragment_sha256") if len(receipts)==1 else None
            proof=(row.get("source_field_proofs") or {}).get("cadastral_number") or {}
            identity_sha=proof.get("field_evidence_sha256") if proof.get("value_matches") is True else None
            precision = ROLES.get(str(snap.get("geo_precision") or ""),"unknown")
            output.append({
                "processed_id":pid,"source_lot_id":row.get("source_id"),"source_system":row.get("source_system"),
                "external_id_sha256":row.get("external_id_sha256"),"cadastral_number":kn,
                "source_cadastral_number":source_kn,"cadastral_numbers":cadastral_numbers,
                "region_code":row.get("region_code"),"source_region_code":row.get("source_region_code"),
                "address_region_code":row.get("address_region_code"),"active":row.get("active"),
                "source_active":row.get("source_active"),"source_archived":row.get("source_archived"),
                "source_identity_proven":row.get("native_identity_verified") is True and row.get("exact_source_identity") is True,
                "source_identity_evidence_sha256":identity_sha,
                "role":role,"role_proven":len(receipts)==1 and row.get("primary_asset_conflict") is False,
                "role_evidence_sha256":role_sha,
                "source_sale_eligible":row.get("source_sale_eligible"),"source_address_conflict":row.get("source_address_conflict"),
                "primary_asset_conflict":row.get("primary_asset_conflict"),
                "building_key":(row.get("address_precision") or {}).get("building_key"),
                "source_asset_address_corroborated":row.get("source_asset_address_corroborated"),
                "point":row.get("current_point"),"crs":"EPSG:4326" if row.get("current_point") is not None else None,
                "provider":row.get("current_geo_source"),"method":snap.get("method"),
                "geo_precision":precision,"geo_cadastral_number":snap.get("cadastral_number"),
                "snapshot_id":snap.get("id"),"snapshot_current_point_matches":snap.get("current_point_matches"),
                "snapshot_source_identity_matches":snap.get("source_identity_matches"),
                "snapshot_source_input_matches":snap.get("source_input_hash_matches"),
                "current_snapshot_bound":row.get("current_snapshot_match_count")==1 and all(snap.get(k) is True for k in ("current_point_matches","source_identity_matches","source_lot_id_matches","source_input_hash_matches")) and snap.get("source")==row.get("current_geo_source"),
                "observed_at":_utc(snap.get("observed_at")),"source_checked_at":_utc(snap.get("source_checked_at")),
                "needs_geo_check":row.get("needs_geo_check"),"input_sha256":row.get("recomputed_geo_input_hash"),
                "stored_geo_input_sha256":row.get("geo_input_hash"),
                "geometry":snap.get("geometry"),"geometry_bound":snap.get("current_point_matches") is True,
                "geometry_sha256":snap.get("geometry_sha256"),"retained_geometry_type":snap.get("type"),
                "retained_geometry_digest":snap.get("geometry_sql_md5") or snap.get("geometry_sha256"),
                "raw_response_verified":snap.get("raw_response_verified") is True,
                "raw_response_sha256":snap.get("verified_response_sha256"),
            })
    return output


def _stream(path):
    total = 0
    count = 0
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for line in iter(lambda:handle.readline(1024*1024+1),b""):
            total += len(line)
            count += 1
            if count>100_000 or len(line)>1024*1024 or total>256*1024*1024:
                raise ValueError("Shared snapshot exceeds adapter budget")
            digest.update(line)
            row=json.loads(line,object_pairs_hook=_unique_fields,parse_constant=_invalid_constant)
            if not isinstance(row,dict):
                raise ValueError("Invalid shared row")
            yield row,digest


def select_conflicts(path, expected_sha):
    meta = None
    membership = {}
    scalar_membership: dict = {}
    digest = None
    for row,digest in _stream(path):
        kind=row.get("kind")
        if kind=="manifest":
            if meta is not None:
                raise ValueError("Multiple shared manifests")
            meta=row
        elif kind=="conflict_group":
            members=row.get("active_conflict_ids")
            if members:
                kn=normalized_kn(row.get("kn"))
                if not kn or kn in membership:
                    raise ValueError("Invalid or repeated conflict group")
                membership[kn]=members
                scalars=row.get("active_scalar_conflict_ids") or []
                if scalars:
                    if not set(scalars)<=set(members):raise ValueError("Invalid scalar group subset")
                    scalar_membership[kn]=scalars
    if (meta is None or meta.get("schema")!="consolidated_geo_proof_v3" or digest is None or digest.hexdigest()!=expected_sha
            or meta.get("active_current_conflict_kn_groups")!=len(membership)):
        raise ValueError("Shared snapshot changed or group count mismatches")
    ids={pid for members in membership.values() for pid in members}
    if meta.get("active_current_conflict_publications")!=len(ids) or len(ids)>MAX_ROWS:
        raise ValueError("Shared publication count mismatches")
    by_id: dict = {}
    for row,digest in _stream(path):
        if row.get("kind") not in {"target","donor"} or row.get("processed_id") not in ids:
            continue
        pid=row["processed_id"]
        if pid in by_id:
            # Both target and donor roles can refer to one current projection;
            # the donor is the authoritative full group record, never mix fields.
            previous=by_id[pid]
            for key in ("source_id","source_system","external_id_sha256","current_point","cadastres"):
                if previous.get(key)!=row.get(key):
                    raise ValueError("Inconsistent repeated shared publication")
            if row["kind"]=="donor":
                by_id[pid]=row
        else:
            by_id[pid]=row
    if digest is None or digest.hexdigest()!=expected_sha or set(by_id)!=ids:
        raise ValueError("Shared snapshot changed or group rows missing")
    scalar_pub={pid for members in scalar_membership.values() for pid in members}
    if (meta.get("active_scalar_conflict_kn_groups",len(scalar_membership))!=len(scalar_membership)
            or meta.get("active_scalar_conflict_publications",len(scalar_pub))!=len(scalar_pub)):
        raise ValueError("Scalar membership denominator mismatches")
    return list(by_id.values()),membership,{**meta,"scalar_group_counts":{kn:len(pids) for kn,pids in scalar_membership.items()},"scalar_publications":len(scalar_pub)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shared_snapshot",type=Path)
    parser.add_argument("--expected-sha256",required=True)
    parser.add_argument("output_rows",type=Path)
    parser.add_argument("output_manifest",type=Path)
    args=parser.parse_args()
    shared,membership,meta=select_conflicts(args.shared_snapshot,args.expected_sha256)
    rows=prepare(shared,membership)
    encoded="".join(json.dumps(row,ensure_ascii=True,separators=(",",":"))+"\n" for row in rows).encode()
    args.output_rows.write_bytes(encoded)
    args.output_manifest.write_text(json.dumps({"schema_version":1,"complete_group_scope":True,
        "snapshot_at":_utc(meta["as_of"]),"snapshot_sha256":hashlib.sha256(encoded).hexdigest(),
        "group_counts":{kn:len(ids) for kn,ids in membership.items()},
        "shared_input_sha256":args.expected_sha256,"scalar_group_counts":meta["scalar_group_counts"],
        "scalar_publications":meta["scalar_publications"]},ensure_ascii=True),encoding="utf-8")


if __name__=="__main__":
    main()
