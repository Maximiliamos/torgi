from copy import deepcopy

import pytest

from bankrotai.services.geo_paired_benchmark import paired_report
from test_geo_independent_benchmark import answer, row

METHODS = ["photon:address", "nspd:cadastral"]


def control():
    r = row()
    r["object_identity_verified"] = True
    r["target_level"] = "parcel"
    r["answers"] = {m: answer(r, requested_level="parcel") for m in METHODS}
    return r


def run(r):
    return paired_report([r], METHODS, max_age_hours=168, max_skew_hours=24)["pairs"][0]


def test_matched_cohort_same_denominator():
    r = control()
    r["answers"][METHODS[1]]["point"] = [57.5, 39.5]
    assert run(r)["paired_outcomes"] == {"correct/false": 1}
    absent = deepcopy(r)
    absent["answers"].pop(METHODS[1])
    assert run(absent)["blocked"] == {"one_or_both_saved_responses_missing": 1}
    r["answers"][METHODS[1]]["state"] = "no_match"
    assert run(r)["paired_outcomes"] == {"correct/missing": 1}


@pytest.mark.parametrize("path,value,reason", [
    (("object_identity_verified",), False, "physical_identity_unverified"),
    (("truth", "origin"), "nspd", "common_independent_truth_missing"),
    (("target_level",), "building", "target_precision_unverified"),
    (("truth", "checked_at"), "2026-11-01T09:00:00+00:00", "truth_outside_freshness_window"),
    (("answers", METHODS[0], "raw_response_retained"), False, "raw_response_or_input_binding_missing"),
    (("answers", METHODS[0], "requested_level"), "building", "requested_precision_mismatch"),
    (("answers", METHODS[0], "checked_at"), "2026-12-01T09:00:01+00:00", "response_outside_freshness_window"),
    (("answers", METHODS[0], "checked_at"), "2026-11-29T09:00:00+00:00", "observations_not_contemporaneous"),
])
def test_no_unfair_pair(path, value, reason):
    r = control()
    target = r
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    p = run(r)
    assert p["paired"] == 0 and p["blocked"] == {reason: 1}


def test_same_family_reference_rejected_for_either_method():
    r = control()
    r["truth"].update(kind="verified_primary_receipt", origin="nspd")
    assert run(r)["blocked"] == {"common_independent_truth_missing": 1}


def test_duplicate_object_and_invalid_window_refused():
    r = control()
    with pytest.raises(ValueError, match="Duplicate"):
        paired_report([r, r], METHODS, max_age_hours=168, max_skew_hours=24)
    with pytest.raises(ValueError, match="max skew"):
        paired_report([r], METHODS, max_age_hours=1, max_skew_hours=24)
