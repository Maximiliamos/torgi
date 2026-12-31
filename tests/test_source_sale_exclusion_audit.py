from datetime import datetime, timezone
import hashlib
import json
from types import SimpleNamespace

import pytest

from bankrotai.services.sale_evidence import digest
from bankrotai.services.source_sale_exclusion_audit import classify_exclusion, load_scope

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def row(*, reason="bidexpert_exact_lease", source="bidexpert.ru", title="property", description="",
        legacy=False, proof_title="property"):
    fields = {"external_id": "demo:1", "source_url": "https://example.test/1",
              "checked_at_utc": "2026-12-30T01:00:00Z", "reason": reason}
    if legacy:
        fields["title"] = proof_title
        sha = hashlib.sha256(json.dumps({k: fields[k] for k in ("external_id", "title", "reason")},
                                         sort_keys=True, default=str).encode()).hexdigest()
    else:
        fields.update(source_system=source, value=False)
        if source == "roseltorg.ru":
            fields["detail_evidence_sha256"] = "a" * 64
        sha = digest(fields)
    return SimpleNamespace(source_system=source, external_id="demo:1", source_url="https://example.test/1",
                           lot_url=None, title=title, description=description,
                           raw_data={"source_sale_eligibility": False,
                                     "source_sale_eligibility_evidence": {**fields, "sha256": sha}})


@pytest.mark.parametrize(("source", "reason"), [
    ("bidexpert.ru", "bidexpert_exact_lease"), ("bidexpert.ru", "bidexpert_exact_share"),
    ("bidexpert.ru", "bidexpert_forest_use"), ("roseltorg.ru", "explicit_rental_transaction"),
])
def test_exact_receipts_require_same_source_and_hash(source, reason):
    obj = row(source=source, reason=reason)
    assert classify_exclusion(obj, now=NOW) == "exact_retained_" + reason
    obj.raw_data["source_sale_eligibility_evidence"]["source_system"] = "another"
    assert classify_exclusion(obj, now=NOW) == "exact_receipt_invalid"


@pytest.mark.parametrize(("change", "value"), [("external_id", "other:2"), ("source_url", "https://example.test/2"),
                                             ("checked_at_utc", "2027-01-02T00:00:00Z")])
def test_invalid_bound_receipt_cannot_prove_exclusion(change, value):
    obj = row()
    obj.raw_data["source_sale_eligibility_evidence"][change] = value
    assert classify_exclusion(obj, now=NOW) == "receipt_identity_or_time_invalid"


@pytest.mark.parametrize(("old", "new", "result"), [
    ("Доля 1/2", "Доля 1/2", "legacy_share_both"),
    ("Доля 1/2", "property", "legacy_share_receipt_title_only"),
    ("property", "Доля 1/2", "legacy_share_current_only"),
    ("property", "property", "legacy_share_neither_recheck"),
])
def test_legacy_receipt_never_means_restore_flag(old, new, result):
    obj = row(source="torgi-russia.ru", reason="share_or_heritage", legacy=True, proof_title=old, description=new)
    assert classify_exclusion(obj, now=NOW) == result
    assert obj.raw_data["source_sale_eligibility"] is False


def test_snapshot_hash_and_scope_are_checked(tmp_path):
    r = {"source": "torgi-russia.ru", "active_publication": True, "source_lot_id": 1,
         "map_exclusion": "property_or_geo_identity_evidence_rejected"}
    data = (json.dumps(r) + "\n").encode()
    (tmp_path / "snapshot.jsonl").write_bytes(data)
    (tmp_path / "manifest.json").write_text(json.dumps({"snapshot_sha256": hashlib.sha256(data).hexdigest(),
                                                       "rows": 1}))
    assert load_scope(tmp_path) == [r]
    (tmp_path / "snapshot.jsonl").write_bytes(data + b" ")
    with pytest.raises(ValueError, match="SHA"):
        load_scope(tmp_path)
