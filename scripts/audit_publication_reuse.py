"""Evaluate bounded publication reuse candidates from one externally SHA-bound snapshot."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path

from bankrotai.services.geo_publication_reuse_audit import assess_reuse

READY = "candidate_for_stock_cache_replay_with_independent_final_validation"


def audit(path: Path, expected_sha256: str) -> dict:
    if path.stat().st_size > 100_000_000:
        raise ValueError("Snapshot exceeds size cap")
    digest = hashlib.sha256()
    targets: dict[int, dict] = {}
    donors: dict[int, dict] = {}
    cache = defaultdict(list)
    kn_groups: dict[str, list[int]] = {}
    manifest = None
    with path.open("rb") as handle:
        for line in handle:
            digest.update(line)
            row = json.loads(line)
            kind = row.get("kind")
            if kind == "manifest":
                if manifest is not None:
                    raise ValueError("Duplicate manifest")
                manifest = row
            elif kind in {"target", "donor"}:
                bucket = targets if kind == "target" else donors
                identifier = row["processed_id"]
                if identifier in bucket:
                    raise ValueError("Duplicate publication in snapshot")
                bucket[identifier] = row
            elif kind == "nspd_cache":
                cache[row["kn"]].append(row)
            elif kind == "kn_group":
                number = row["kn"]
                ids = row["donor_ids"]
                if number in kn_groups or not isinstance(ids, list) or len(set(ids)) != len(ids):
                    raise ValueError("Invalid or repeated KN group")
                kn_groups[number] = ids
            elif kind != "conflict_group":
                raise ValueError("Unknown snapshot row type")
    if digest.hexdigest() != expected_sha256.lower():
        raise ValueError("Snapshot digest mismatch")
    if (not manifest or manifest.get("schema") not in {"consolidated_geo_proof_v2", "consolidated_geo_proof_v3"}
            or manifest.get("target_count") != len(targets)
            or manifest.get("matched_donor_count") != len(donors)):
        raise ValueError("Incomplete snapshot")
    compact = manifest["schema"] == "consolidated_geo_proof_v3"
    if compact and manifest.get("kn_group_count") != len(kn_groups):
        raise ValueError("Incomplete KN groups")
    if compact:
        for number, ids in kn_groups.items():
            if not ids or any(donor_id not in donors or number not in donors[donor_id].get("cadastres", []) for donor_id in ids):
                raise ValueError("Broken KN group donor membership")
    now = datetime.fromisoformat(manifest["as_of"].replace("Z", "+00:00"))
    pair_reasons: Counter[str] = Counter()
    publication_reasons: Counter[str] = Counter()
    candidate_publications = []
    kn = set()
    scoped = 0
    for target in targets.values():
        if compact:
            number = target.get("primary_cadastre")
            all_scalar = [i for i in (kn_groups.get(number, []) if isinstance(number, str) else []) if donors[i].get("primary_cadastre") == number]
            cross = [i for i in all_scalar if donors[i].get("source_system") != target.get("source_system")]
            donor_ids = [i for i in cross if target.get("region_code") and donors[i].get("region_code") == target.get("region_code")
                         and not donors[i].get("needs_geo_check")]
            active = [i for i in donor_ids if donors[i].get("active") and donors[i].get("duplicate_of_id") is None]
            for key, size in (("scalar_candidate_donor_count", len(all_scalar)), ("cross_source_scalar_donor_count", len(cross)),
                              ("priority_same_region_unflagged_donor_count", len(donor_ids)), ("priority_active_same_region_unflagged_donor_count", len(active))):
                if target.get(key) != size:
                    raise ValueError("Inconsistent compact donor counts")
        else:
            donor_ids = target.get("priority_same_region_unflagged_donors", [])
        if not donor_ids:
            continue
        scoped += 1
        reasons = set()
        candidates = []
        for donor_id in donor_ids:
            if donor_id not in donors:
                raise ValueError("Broken donor link")
            reason = assess_reuse(target, donors[donor_id], cache[target.get("primary_cadastre")], now=now)
            pair_reasons[reason] += 1
            reasons.add(reason)
            if reason == READY:
                candidates.append(donor_id)
        for reason in reasons:
            publication_reasons[reason] += 1
        if candidates:
            kn.add(target["primary_cadastre"])
            # List all qualifying donor IDs, not a first selected point.
            candidate_publications.append({"processed_id": target["processed_id"], "candidate_donor_ids": sorted(set(candidates))})
    return {"snapshot_sha256": digest.hexdigest(), "as_of": manifest["as_of"],
            "priority_candidate_publications_screened": scoped,
            "pair_reasons": dict(pair_reasons), "publication_reasons_nonexclusive": dict(publication_reasons),
            "candidate_publications": len(candidate_publications), "distinct_matched_kn": len(kn),
            "candidate_local_ids": candidate_publications, "points_written": 0,
            "queue_tasks_created": 0, "notes": "Read-only candidates only; source-asset and stock save validation remain mandatory."}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--expected-sha256", required=True)
    args = parser.parse_args()
    print(json.dumps(audit(args.snapshot, args.expected_sha256), ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
