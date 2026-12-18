"""Gate source → persisted publication → map detail on an exact identity."""
import json
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_publication_date_trace.py"
ROW = {"source_system": "torgi.gov.ru", "external_id": "torgi_gov:22000000000000000100_1"}
OBSERVED = {"application_start_at": "2026-12-07T17:00:00+03:00",
            "application_deadline": "2027-01-08T10:00:00+03:00",
            "auction_at": "2027-01-14T09:00:00+03:00"}


def run_trace(tmp_path, *rows):
    path = tmp_path / "trace.json"
    path.write_text(json.dumps({"format": "publication-date-trace/v1", "cases": list(rows)}))
    return subprocess.run([sys.executable, str(SCRIPT), str(path), "--assert-pass"], text=True,
                          capture_output=True, check=False)


def case():
    return {**ROW, "reviewed": {**OBSERVED, "sha256": "a" * 64},
            "normalized": {**ROW, **OBSERVED}, "stored": {**ROW, **OBSERVED},
            "map_detail": {**ROW, **OBSERVED}}


def test_trace_cli_accepts_exact_instants_across_representation(tmp_path):
    one = case()
    one["reviewed"]["auction_at"] = "2027-01-14T06:00:00Z"
    one["stored"].update(auction_at="2027-01-14T09:00:00", timezone="Europe/Moscow")
    result = run_trace(tmp_path, one)
    assert result.returncode == 0
    output = json.loads(result.stdout)
    assert output["all_match"] and output["first_divergence_counts"] == {"complete": 3}
    assert ROW["external_id"] not in result.stdout


def test_trace_cli_reports_first_wrong_stage_for_each_field(tmp_path):
    one = case()
    one["stored"]["application_start_at"] = None
    one["map_detail"]["application_start_at"] = None
    one["map_detail"].pop("auction_at")
    one["normalized"]["application_deadline"] = "2027-01-08T10:00:00Z"
    result = run_trace(tmp_path, one)
    assert result.returncode == 2
    output = json.loads(result.stdout)
    assert output["cases"][0]["first_divergence"] == {
        "application_start_at": "stored", "application_deadline": "normalized", "auction_at": "map_detail",
    }


def test_trace_cli_refuses_adjacent_lot_and_naive_api_clock(tmp_path):
    one = case()
    one["stored"]["external_id"] += "2"
    one["map_detail"]["auction_at"] = "2027-01-14T09:00:00"
    bad = run_trace(tmp_path, one)
    assert bad.returncode == 2
    result = json.loads(bad.stdout)["cases"][0]["checks"]
    assert result["stored"]["auction_at"] == "identity_mismatch"
    assert result["map_detail"]["auction_at"] == "invalid_clock"


def test_trace_cli_accepts_confirmed_not_applicable_but_not_invented_clock(tmp_path):
    one = case()
    one["reviewed"]["auction_at"] = None
    one["normalized"]["auction_at"] = one["stored"]["auction_at"] = None
    bad = run_trace(tmp_path, one)
    assert bad.returncode == 2
    check = json.loads(bad.stdout)["cases"][0]["checks"]
    assert check["map_detail"]["auction_at"] == "unexpected_clock"
    one["map_detail"]["auction_at"] = None
    assert run_trace(tmp_path, one).returncode == 0


def test_trace_cli_validates_input_fail_closed(tmp_path):
    one = case()
    duplicate = run_trace(tmp_path, one, one)
    assert duplicate.returncode == 1
    assert "duplicate trace publication" in duplicate.stderr
    one["reviewed"].pop("sha256")
    missing = run_trace(tmp_path, one)
    assert missing.returncode == 1
    assert not missing.stdout
