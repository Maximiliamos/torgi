"""Prepare honest normalized-only observations from the shared GEO cohort.

Inputs are operator-local sample.jsonl, its manifest.json, and a read-only
metadata export of exactly the retained snapshot IDs. No target coordinates
or raw responses are required; this cannot establish independent truth.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def utc(value):
    observed = datetime.fromisoformat(value)
    return (observed if observed.tzinfo else observed.replace(tzinfo=timezone.utc)).isoformat()


def settlement_type(address):
    # Only explicit unambiguous full settlement words or city abbreviation.
    # 'д.' is also house, so do not infer village from that token.
    text = address.casefold()
    rural = bool(re.search(r"\b(?:село|деревня|хутор|аул|станица)\s+", text))
    city = bool(re.search(r"\b(?:город\s+|г\.\s*)[а-яё]", text))
    return "rural_explicit" if rural and not city else "city_explicit" if city and not rural else "unknown"


def prepare(sample, metadata, manifest):
    by_id = {r["id"]: r for r in metadata}
    if len(by_id) != len(metadata):
        raise ValueError("Duplicate snapshot metadata IDs")
    expected = {r["id"] for item in sample for r in item["stored_snapshots"]}
    if set(by_id) != expected:
        raise ValueError("Metadata snapshot IDs do not match frozen sample")
    result = []
    for item in sample:
        if item["independent_truth"] != "not_established":
            raise ValueError("Use a separate independently reviewed truth manifest, not automatic promotion")
        # Publication-bound candidate key. No physical-object deduplication
        # merely because coordinates, addresses or cadastral fields coincide.
        key = digest([item["source"], item["external_id"], item["source_lot_id"], "unresolved-object-slot"])
        inp = digest([item["asset_address"], item["source_cadastres"], item["processed_cadastres"], item["source_region"]])
        answers = {}
        for flag in sorted(item["stored_snapshots"], key=lambda r: (r["observed_at"],r["id"]), reverse=True):
            data = by_id[flag["id"]]
            if (data["lot_id"] != item["processed_lot_id"] or data["geo_source"] != flag["provider"]
                    or utc(data["observed_at"]) != utc(flag["observed_at"])):
                raise ValueError("Snapshot identity or observation time changed")
            method = data["geo_source"] + ":" + data["geo_method"]
            answers.setdefault(method,{"state":"stored_selected","object_key":key,"checked_at":utc(data["observed_at"]),
                "evidence_sha256":digest(data),"snapshot_id":data["id"],"raw_response_retained":False})
        result.append({"object_key":key,"object_identity_verified":False,"input_sha256":inp,
            "observed_at":manifest["snapshot_at_utc"],"publications":[{"source_system":item["source"],
            "external_id":item["external_id"],"source_lot_id":item["source_lot_id"],"processed_id":item["processed_lot_id"]}],
            "region":item["region"] or "unknown","settlement_type":settlement_type(item["asset_address"] or ""),
            "asset_type":item["category"],"truth":None,"answers":answers})
    return result


def read(path):
    if path.stat().st_size > 4*1024*1024:
        raise ValueError("Bounded sample exceeds 4 MiB")
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample",type=Path)
    parser.add_argument("metadata",type=Path)
    parser.add_argument("manifest",type=Path)
    args=parser.parse_args()
    if args.manifest.stat().st_size > 1024*1024:
        raise ValueError("Manifest too large")
    manifest=json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    for row in prepare(read(args.sample),read(args.metadata),manifest):
        print(json.dumps(row,ensure_ascii=False))


if __name__=="__main__":
    main()
