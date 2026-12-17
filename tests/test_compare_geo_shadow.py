"""Offline shadow comparison contract and public CLI behavior."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare_geo_shadow.py"
INPUT = "a" * 64
OTHER_INPUT = "b" * 64
IDENTITY = "c" * 64
OTHER_IDENTITY = "d" * 64


def item(external_id: str, **overrides: object) -> dict[str, object]:
    return {
        "source_system": "torgi.gov.ru",
        "external_id": external_id,
        "input_hash": INPUT,
        "identity_hash": IDENTITY,
        "evidence": "verified",
        "precision": "building",
        "lat": 57.612345,
        "lon": 39.912345,
        **overrides,
    }


def write_snapshot(path: Path, *rows: object) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def cli(baseline: Path, candidate: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(baseline), str(candidate), *options],
        check=False, capture_output=True, text=True, timeout=10,
    )


def test_exact_keys_and_verified_coordinates_only(tmp_path):
    old = write_snapshot(
        tmp_path / "old.jsonl",
        item("private-unchanged"),
        item("private-moving"),
        item("private-changed-input"),
        item("private-changed-identity"),
        item("private-ambiguous"),
        item("private-weak-identity", identity_hash=None),
        item("private-input-missing"),
        item("private-missing-evidence"),
        item("private-lost-point"),
        item("private-gained-point", lat=None, lon=None, evidence="missing"),
        item("private-key", source_system="lot-online.ru"),
    )
    new = write_snapshot(
        tmp_path / "new.jsonl",
        item("private-unchanged"),
        item("private-moving", lat=57.613845, precision="street"),
        item("private-changed-input", lat=57.614345, input_hash=OTHER_INPUT),
        item("private-changed-identity", lat=88, identity_hash=OTHER_IDENTITY),
        item("private-ambiguous", lat=88, evidence="ambiguous"),
        item("private-weak-identity", lat=88),
        item("private-input-missing", lat=88, input_hash=None),
        item("private-missing-evidence", lat=88, evidence="missing"),
        item("private-lost-point", lat=None, lon=None, evidence="missing"),
        item("private-gained-point"),
        item("private-key", source_system="m-ets.ru"),
    )
    result = cli(old, new, "--sample-limit", "1")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    report = json.loads(result.stdout)
    assert report["mode"] == "offline_diagnostic_only"
    assert report["matched_publications"] == 10
    assert report["comparable_coordinates"] == 3
    assert 200 < report["largest_comparable_distance_m"] < 250
    buckets = report["buckets"]
    assert {
        name: buckets[name] for name in (
            "same_coordinates", "material_movement", "moved_with_same_input",
            "moved_after_input_change", "precision_decreased", "identity_changed",
            "identity_unproven", "input_unproven", "ambiguous_evidence", "missing_evidence",
            "coordinate_comparison_unverified", "coordinates_lost", "coordinates_gained",
            "baseline_only", "candidate_only",
        )
    } == {
        "same_coordinates": 1, "material_movement": 2, "moved_with_same_input": 1,
        "moved_after_input_change": 1, "precision_decreased": 1, "identity_changed": 1,
        "identity_unproven": 1, "input_unproven": 1, "ambiguous_evidence": 1, "missing_evidence": 3,
        "coordinate_comparison_unverified": 5, "coordinates_lost": 1, "coordinates_gained": 1,
        "baseline_only": 1, "candidate_only": 1,
    }
    assert report["buckets_by_source"]["lot-online.ru"] == {"baseline_only": 1}
    assert report["buckets_by_source"]["m-ets.ru"] == {"candidate_only": 1}
    assert all(len(rows) <= 1 for rows in report["bounded_samples"].values())
    ref = report["bounded_samples"]["material_movement"][0]
    assert ref["source_system"] == "torgi.gov.ru"
    assert len(ref["publication_ref"]) == 24
    assert all(value not in result.stdout for value in ("private-", "57.612345", "39.912345", INPUT, IDENTITY))


def test_duplicate_keys_fail_closed_but_identical_rows_are_counted(tmp_path):
    row = item("private-id")
    baseline = write_snapshot(tmp_path / "baseline.jsonl", row, row)
    candidate = write_snapshot(tmp_path / "candidate.jsonl", row)
    result = cli(baseline, candidate)
    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert report["baseline_identical_duplicates"] == 1
    assert report["matched_publications"] == 1

    write_snapshot(baseline, row, {**row, "lat": 55})
    result = cli(baseline, candidate)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "baseline line 2: conflicting duplicate publication key" in result.stderr
    assert "private-id" not in result.stderr


@pytest.mark.parametrize(("override", "message"), [
    ({"input_hash": "private-hash"}, "input_hash is not a SHA-256"),
    ({"evidence": "private-evidence"}, "unknown evidence state"),
    ({"precision": "private-precision"}, "unknown precision class"),
    ({"lat": 91}, "coordinates outside WGS84 range"),
    ({"lat": True}, "coordinates must be finite numbers"),
    ({"lon": float("inf")}, "non-finite JSON number"),
    ({"lat": None}, "coordinates must be provided as a pair"),
    ({"address": "private-address"}, "expected an object with snapshot schema fields only"),
])
def test_invalid_rows_do_not_echo_fields_or_emit_partial_report(tmp_path, override, message):
    baseline = write_snapshot(tmp_path / "baseline.jsonl", item("baseline-id"))
    candidate = write_snapshot(tmp_path / "candidate.jsonl", item("candidate-id", **override))
    result = cli(baseline, candidate)
    assert (result.returncode, result.stdout) == (2, "")
    assert f"candidate line 1: {message}" in result.stderr
    assert "private-" not in result.stderr


def test_json_duplicate_fields_are_rejected(tmp_path):
    path = tmp_path / "private-filename.jsonl"
    path.write_text('{"external_id":"secret","external_id":"secret2"}\n', encoding="utf-8")
    result = cli(path, path)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "baseline line 1: duplicate JSON field" in result.stderr
    assert "private-filename" not in result.stderr and "secret" not in result.stderr


def test_date_line_distance_and_zero_sample_limit(tmp_path):
    baseline = write_snapshot(tmp_path / "baseline.jsonl", item("x", lat=0, lon=179.999))
    candidate = write_snapshot(tmp_path / "candidate.jsonl", item("x", lat=0, lon=-179.999))
    result = cli(baseline, candidate, "--movement-m", "250", "--sample-limit", "0")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert 220 < report["largest_comparable_distance_m"] < 225
    assert report["buckets"]["movement_below_threshold"] == 1
    assert report["bounded_samples"] == {}


def test_missing_comparable_evidence_does_not_fabricate_distance(tmp_path):
    baseline = write_snapshot(tmp_path / "baseline.jsonl", item("x"))
    candidate = write_snapshot(tmp_path / "candidate.jsonl", item("x", evidence="ambiguous", lat=88))
    result = cli(baseline, candidate)
    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert report["comparable_coordinates"] == 0
    assert report["largest_comparable_distance_m"] is None
    assert report["buckets"]["coordinate_comparison_unverified"] == 1


def test_multiple_objects_on_same_publication_have_separate_keys(tmp_path):
    sample = write_snapshot(tmp_path / "old", item("lot", object_id="land"), item("lot", object_id="building"))
    assert cli(sample, sample).returncode == 0
