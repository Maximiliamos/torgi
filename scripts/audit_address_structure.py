"""Compare legacy and structured address evidence on saved JSONL only.

Usage: python scripts/audit_address_structure.py INPUT.jsonl > LOCAL-report.json
No network, DB access, or write except stdout. Input/export is never checked in.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

from bankrotai.regions import REGIONS_BY_CODE, normalize_region_code
from bankrotai.services.geo_address_candidates import build_geocoding_address_candidates
from bankrotai.services.geo_address_structure import address_roles, structure_address
from bankrotai.services.geo_feature_precision import expected_locality_name, property_number, property_street


def excluded(source: str) -> bool:
    return any(token in source.casefold() for token in ("tbankrot", "fedresurs", "efrsb", "ефрсб", "федресурс"))


def audit(rows: list[dict]) -> dict:
    seen: set[tuple[str, str]] = set()
    native_keys: set[tuple[str, str | None]] = set()
    stored_rows: set[str] = set()
    processed_rows: set[str] = set()
    objects: set[str] = set()
    records: list[dict] = []
    rejected = Counter()
    scope_counts = Counter()
    risky_keys: dict[tuple, list[tuple[str, str, tuple]]] = defaultdict(list)
    for row in rows:
        source, external_id = row["source"], row.get("external_id")
        if excluded(source):
            continue
        native_keys.add((source,external_id))
        if row.get("source_lot_id") is not None:
            stored_rows.add(str(row["source_lot_id"]))
        if row.get("processed_lot_id") is not None:
            processed_rows.add(str(row["processed_lot_id"]))
        if external_id is None:
            if row.get("source_lot_id") is None:
                raise ValueError("missing both native and stored publication ID")
            scope_counts["publication_rows_missing_native_external_id"] += 1
        key = (source, external_id if external_id is not None else f"stored-row:{row['source_lot_id']}")
        if key in seen:
            raise ValueError("duplicate publication in audit sample")
        seen.add(key)
        if row.get("object_id") is not None:
            objects.add(str(row["object_id"]))
        else:
            scope_counts["publications_without_known_object_id"] += 1
        value = row.get("address") or ""
        field_label = row.get("field_label", "address")
        roles = address_roles({field_label: value})
        role = next(iter(roles))
        result = structure_address(value, role=role, region_hint=row.get("region_hint"))
        # The same input, hypothetical object role for structural forecast only.
        # A generic source address is not upgraded to proof of object location.
        forecast = structure_address(value, role="object", region_hint=row.get("region_hint"))
        hint_code = normalize_region_code(row.get("region_hint"))
        baseline = build_geocoding_address_candidates(value, region_name=REGIONS_BY_CODE[hint_code].name if hint_code else None)
        legacy_number = property_number(value)
        legacy_street = property_street(value)
        legacy_locality = expected_locality_name(value)
        scope_counts["legacy_nonempty_queries"] += bool(baseline)
        scope_counts["legacy_number_token"] += bool(legacy_number)
        scope_counts["saved_address_available"] += bool(value)
        scope_counts["structured_exact_role_confirmed"] += result.identity_key is not None
        scope_counts["conditional_structured_exact"] += forecast.identity_key is not None
        scope_counts["conditional_forecast_withheld"] += forecast.identity_key is None
        scope_counts[f"role_{role}"] += 1
        rejected.update(forecast.ambiguity)
        if forecast.identity_key and legacy_street and legacy_number:
            # A house-only legacy signature is demonstrably insufficient; the
            # existing property evidence helper likewise compares street/house
            # without locality. This is a risk, not a claim of actual DB merges.
            risky_keys[(legacy_street,legacy_number)].append((source, key[1], forecast.identity_key))
        records.append({
            "snapshot_at": row["snapshot_at"], "source": source, "external_id": external_id,
            "object_id": row.get("object_id"), "source_lot_id": row.get("source_lot_id"), "field_label": field_label,
            "asset_address_role": row.get("asset_address_role"),
            "evidence_method": "saved field; no external verification",
            "before": {"queries": baseline, "number": legacy_number, "street": legacy_street, "locality": legacy_locality},
            "after": result.to_dict(),
            "conditional_object_role_forecast": forecast.to_dict(),
        })
    collisions = [{"legacy_street_and_number": key, "members": values}
                 for key, values in risky_keys.items() if len({v[2] for v in values}) > 1]
    return {
        "unique_publication_rows": len(seen),
        "unique_source_external_keys_including_null": len(native_keys),
        "unique_native_keys_nonnull": sum(ext is not None for _, ext in native_keys),
        "unique_stored_source_lot_ids": len(stored_rows), "unique_processed_lot_ids": len(processed_rows),
        "unique_known_canonical_ids_not_physical_truth": len(objects),
        "counts": dict(scope_counts), "ambiguity_counts_nonexclusive": dict(rejected),
        "potential_legacy_signature_collisions_not_db_merges": collisions,
        "records": records, "not_live_result": True,
    }


def shared_sample(rows: list[dict], manifest: dict) -> list[dict]:
    """Translate only the explicitly retained address candidates from agent 1.

    Extracted asset context isn't native field-label proof. Do not upgrade it
    to a confirmed object role or read omitted addresses from another source.
    """
    return [{
        "snapshot_at": manifest["snapshot_at_utc"], "source": row["source"],
        "external_id": row.get("external_id"), "source_lot_id": row["source_lot_id"],
        "object_id": row.get("canonical_id"), "processed_lot_id": row.get("processed_lot_id"), "region_hint": row.get("region"),
        "address": row.get("asset_address"),
        "field_label": "saved_extracted_asset_address_candidate",
        "asset_address_role": row.get("asset_address_role"),
    } for row in rows]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--manifest", type=Path, help="shared agent-1 manifest; validate sample SHA-256")
    parser.add_argument("--output", type=Path, help="private local JSON output (UTF-8); default stdout")
    args = parser.parse_args()
    with args.input.open(encoding="utf-8-sig") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    if args.manifest:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        if hashlib.sha256(args.input.read_bytes()).hexdigest() != manifest["sample_sha256"]:
            raise ValueError("sample hash does not match common manifest")
        rows = shared_sample(rows,manifest)
    result = json.dumps(audit(rows), ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(result + "\n",encoding="utf-8")
    else:
        print(result)


if __name__ == "__main__":
    main()
