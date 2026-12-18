from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys

from bankrotai.services.source_verification_metadata import source_field_evidence_sha256

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_report_geo.py"
CAD_A = "76:03:100201:101"
CAD_B = "76:03:100201:102"
ADDRESS = "г. Примерный, ул. Тестовая, д. 1"


def projection(**overrides):
    return {
        "source_system": "torgi-russia.ru", "external_id": "test:private-id",
        "source_url": "https://example.test/lot/test-id", "address": ADDRESS, "cadastres": [CAD_A, CAD_B],
        "point": {"lat": 57.0, "lon": 39.0, "precision": "parcel", "asset": CAD_B},
        **overrides,
    }


def reference(**overrides):
    return {
        "lat": 57.0001, "lon": 39.0, "precision": "parcel", "asset": CAD_B,
        "basis": "independent_registry", "authority_sha256": "b" * 64, "tolerance_m": 25,
        **overrides,
    }


def evidence(row, *, field_values=None, timestamp=None):
    header = {k: row[k] for k in ("source_system", "external_id", "source_url")}
    stamp = timestamp or datetime.now(UTC).isoformat()
    digest = "a" * 64
    if field_values is None:
        field_values = {"address": ADDRESS, "complete_cadastres": [CAD_B, CAD_A], "point_reference": reference()}
    fields = {
        k: {"value": v, "field_evidence_sha256": source_field_evidence_sha256(
            field=k, value=v, **header, checked_at_utc=stamp, evidence_sha256=digest,
        )}
        for k, v in field_values.items()
    }
    return {**header, "response_sha256": digest, "checked_at": stamp, "fields": fields}


def run_cli(tmp_path, rows, receipts):
    files = tmp_path / "projection.jsonl", tmp_path / "evidence.jsonl"
    for path, data in zip(files, (rows, receipts), strict=True):
        path.write_text("".join(json.dumps(item) + "\n" for item in data), encoding="utf-8")
    return subprocess.run([sys.executable, str(SCRIPT), *(str(f) for f in files)],
                          capture_output=True, text=True, timeout=10, check=False)


def verdicts(tmp_path, row, proof):
    result = run_cli(tmp_path, [row], [proof])
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    for sensitive in (row["external_id"], row["source_url"], CAD_A, CAD_B, "57.0001"):
        assert sensitive not in result.stdout
    return data["verdicts"]


def test_address_can_be_wrong_and_point_still_supported_for_selected_parcel(tmp_path):
    row = projection(address="Дата окончания последнего интервала: 18.12.2026 16:00")
    result = verdicts(tmp_path, row, evidence(row))
    assert result == {"address": {"non_address_confirmed": 1},
                      "cadastres": {"cadastres_match": 1},
                      "point": {"point_within_reference_tolerance": 1}}


def test_legal_tail_and_missing_point_are_separate(tmp_path):
    row = projection(address=ADDRESS + "; зарегистрировано 2 лица", point=None)
    result = verdicts(tmp_path, row, evidence(row))
    assert result["address"] == {"contaminated_address_confirmed": 1}
    assert result["point"] == {"point_missing_in_projection": 1}


def test_matching_address_does_not_mean_point_is_correct(tmp_path):
    row = projection()
    proof = evidence(row, field_values={"address": ADDRESS, "complete_cadastres": [CAD_A, CAD_B],
                                       "point_reference": reference(lat=57.3)})
    result = verdicts(tmp_path, row, proof)
    assert result["address"] == {"address_match": 1}
    assert result["point"] == {"point_outside_reference_tolerance_review": 1}


def test_wrong_publication_never_proves_any_field(tmp_path):
    row = projection()
    proof = evidence(projection(external_id="test:neighbor"))
    result = run_cli(tmp_path, [row], [proof])
    data = json.loads(result.stdout)
    assert data["evidence_without_exact_projection"] == 1
    assert {next(iter(x)) for x in data["verdicts"].values()} == {"evidence_missing"}


def test_reuse_with_different_url_even_when_exact_id_matches_is_rejected(tmp_path):
    row = projection()
    result = verdicts(tmp_path, row, evidence(projection(source_url="https://example.test/lot/other")))
    assert {next(iter(x)) for x in result.values()} == {"evidence_unbound"}


def test_tampered_proof_value_and_stale_evidence_fail_closed(tmp_path):
    row = projection()
    stale = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    assert verdicts(tmp_path, row, evidence(row, timestamp=stale))["point"] == {"evidence_stale": 1}
    proof = evidence(row)
    proof["fields"]["address"]["value"] = ADDRESS + "2"
    assert verdicts(tmp_path, row, proof)["address"] == {"evidence_invalid": 1}


def test_complex_needs_explicit_point_target_even_if_other_asset_nearby(tmp_path):
    row = projection(point={"lat": 57, "lon": 39, "precision": "parcel", "asset": None})
    result = verdicts(tmp_path, row, evidence(row))
    assert result["point"] == {"point_object_not_selected": 1}
    row["point"]["asset"] = CAD_A
    result = verdicts(tmp_path, row, evidence(row))
    assert result["point"] == {"point_reference_object_differs": 1}


def test_cadastral_set_conflict_blocks_location_conclusion(tmp_path):
    row = projection(cadastres=[CAD_B])
    result = verdicts(tmp_path, row, evidence(row))
    assert result["cadastres"] == {"cadastres_differ": 1}
    assert result["point"] == {"point_asset_not_verified": 1}


def test_missing_complete_source_asset_set_is_never_cad_error(tmp_path):
    row = projection(cadastres=["weird"])
    proof = evidence(row, field_values={"address": ADDRESS})
    result = verdicts(tmp_path, row, proof)
    assert result["cadastres"] == {"field_unproven": 1}
    assert result["point"] == {"point_asset_not_verified": 1}


def test_approximate_and_nonindependent_reference_do_not_prove_point(tmp_path):
    row = projection(point={"lat": 57, "lon": 39, "precision": "settlement", "asset": CAD_B})
    assert verdicts(tmp_path, row, evidence(row))["point"] == {"point_is_approximate": 1}
    proof = evidence(row, field_values={"complete_cadastres": [CAD_A, CAD_B],
                                       "point_reference": reference(authority_sha256="a" * 64)})
    assert verdicts(tmp_path, row, proof)["point"] == {"evidence_invalid": 1}


def test_duplicate_exact_key_rejected_without_partial_output(tmp_path):
    row = projection()
    result = run_cli(tmp_path, [row, row], [evidence(row)])
    assert result.returncode == 2
    assert result.stdout == ""
    assert row["external_id"] not in result.stderr
