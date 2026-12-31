"""Read-only common-cohort GEO comparison; no provider access or promotion."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from itertools import combinations
import json
from pathlib import Path

from bankrotai.services.geo_independent_benchmark import (
    EXCLUDED, LEVELS, METHOD, _hash, _time, _truth_valid, evaluate, read_rows,
)


def _when(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if _time(value) else None


def _fresh(value, cutoff, seconds):
    moment = _when(value)
    return moment is not None and 0 <= (cutoff - moment).total_seconds() <= seconds


def _blocked(row, left, right, age, skew):
    """First decisive prerequisite; missing observations are not provider misses."""
    if row.get("object_identity_verified") is not True:
        return "physical_identity_unverified"
    truth = row.get("truth")
    if not all(_truth_valid(truth, m, row["object_key"], row["observed_at"]) for m in (left, right)):
        return "common_independent_truth_missing"
    target = row.get("target_level")
    if target not in LEVELS or target != truth["level"]:
        return "target_precision_unverified"
    cutoff = _when(row["observed_at"])
    if cutoff is None or not _fresh(truth.get("checked_at"), cutoff, age):
        return "truth_outside_freshness_window"
    answers = [row["answers"].get(m) for m in (left, right)]
    if any(a is None for a in answers):
        return "one_or_both_saved_responses_missing"
    for a in answers:
        if (a.get("raw_response_retained") is not True or
                a.get("object_key") != row["object_key"] or
                a.get("input_sha256") != row["input_sha256"] or
                not _hash(a.get("evidence_sha256"))):
            return "raw_response_or_input_binding_missing"
        if a.get("requested_level") != target:
            return "requested_precision_mismatch"
        if not _fresh(a.get("checked_at"), cutoff, age):
            return "response_outside_freshness_window"
    times = [_when(truth["checked_at"]), *(_when(a["checked_at"]) for a in answers)]
    if (max(times) - min(times)).total_seconds() > skew:
        return "observations_not_contemporaneous"
    return None


def paired_report(rows, methods, *, max_age_hours: int, max_skew_hours: int):
    """Same explicitly identified and independently reviewed cohort per method pair."""
    if not (1 <= max_skew_hours <= max_age_hours <= 24 * 365):
        raise ValueError("Require 1 <= max skew <= max age <= 8760 hours")
    if not (2 <= len(methods) <= 30 and len(set(methods)) == len(methods)
            and all(METHOD.fullmatch(m) for m in methods)):
        raise ValueError("Require 2–30 distinct methods")
    cohort = [r for r in rows if not any(p["source_system"] in EXCLUDED for p in r["publications"])]
    if len({r["object_key"] for r in cohort}) != len(cohort):
        raise ValueError("Duplicate object_key")
    pairs = []
    examples: list[dict] = []
    sampled: set[str] = set()
    for left, right in combinations(methods, 2):
        blocked: Counter = Counter()
        outcomes: Counter = Counter()
        paired = 0
        for r in cohort:
            reason = _blocked(r, left, right, max_age_hours * 3600, max_skew_hours * 3600)
            if reason:
                blocked[reason] += 1
            else:
                paired += 1
                a, b = evaluate(r, left)[0], evaluate(r, right)[0]
                outcomes[f"{a}/{b}"] += 1
            if len(examples) < 5 and r["object_key"] not in sampled:
                examples.append({"object_ref": r["object_key"][:12],
                                 "pair": [left, right], "reason": reason or "paired"})
                sampled.add(r["object_key"])
        pairs.append({"methods": [left, right], "cohort": len(cohort),
                      "paired": paired, "blocked": dict(blocked),
                      "paired_outcomes": dict(outcomes)})
    return {"cohort": len(cohort), "max_age_hours": max_age_hours,
            "max_skew_hours": max_skew_hours, "pairs": pairs, "examples": examples,
            "provenance": "examiner_attested_retained_evidence_not_reverified_bytes"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--methods", required=True)
    parser.add_argument("--max-age-hours", type=int, required=True)
    parser.add_argument("--max-skew-hours", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(paired_report(read_rows(args.snapshot), args.methods.split(","),
                                  max_age_hours=args.max_age_hours,
                                  max_skew_hours=args.max_skew_hours), ensure_ascii=False))


if __name__ == "__main__":
    main()
