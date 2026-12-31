"""Summarize the sanctioned frozen GEO audit snapshot (no DB or network I/O)."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


PAUSED = {"tbankrot", "tbankrot.ru", "fedresurs", "fedresurs.ru"}


def key(row: dict) -> tuple[str, str]:
    return row["source"], row["external_id"]


def checked_rows(path: Path, expected_sha: str):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for line in handle:
            digest.update(line)
            row = json.loads(line)
            if row["source"] in PAUSED:
                raise ValueError("Paused source in snapshot")
            yield row
    if digest.hexdigest() != expected_sha:
        raise ValueError("Snapshot digest mismatch")


def is_bundle_only(row: dict) -> bool:
    return bool(row["active_publication"] and not row["has_geo"]
                and not row["duplicate_of_id"] and not row["address_present"]
                and row["cad_count"] >= 2 and row["source_identity"]
                and not row["p11_pending"] and not row["eligible_due"]
                and not row["runnable_due"] and row["failure_status"] is None)


def summarize(directory: Path) -> dict:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8-sig"))
    if manifest["schema"] != 1 or not PAUSED.issubset(manifest["excluded_sources"]):
        raise ValueError("Unsupported snapshot schema or scope")
    selected = []
    total = 0
    for row in checked_rows(directory / "snapshot.jsonl", manifest["snapshot_sha256"]):
        total += 1
        if is_bundle_only(row):
            selected.append(row)
    if total != manifest["rows"]:
        raise ValueError("Snapshot row count mismatch")
    sample = list(checked_rows(directory / "sample.jsonl", manifest["sample_sha256"]))
    processed = {row["processed_lot_id"] for row in selected}
    overlap = [row for row in sample if row["processed_lot_id"] in processed]
    return {
        "snapshot_at_utc": manifest["snapshot_at_utc"],
        "snapshot_sha256": manifest["snapshot_sha256"],
        "sample_sha256": manifest["sample_sha256"],
        "all_rows": total,
        "bundle_only": {
            "processed_rows": len(selected),
            "unique_publications": len({key(row) for row in selected}),
            "processed_number_links_not_objects": sum(row["cad_count"] for row in selected),
            "by_source": dict(Counter(row["source"] for row in selected)),
            "source_singular_cadastre_absent": sum(row["source_cad_count"] == 0 for row in selected),
            "cadastral_region_conflicts": sum(bool(row["cad_region_conflict"]) for row in selected),
            "historical_snapshot_absent": sum(not row["historical_snapshot_id"] for row in selected),
            "verified_geometry": 0,
            "proof_status": "not_assessable_from_snapshot_flags",
        },
        "common_sample": {
            "rows": len(sample),
            "unique_publications": len({key(row) for row in sample}),
            "bundle_only_rows": len(overlap),
            "bundle_only_processed_number_links": sum(len(row["processed_cadastres"]) for row in overlap),
            "bundle_only_proof_status": "role_clauses_and_receipts_not_exported",
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.snapshot_directory), ensure_ascii=True, indent=2))
