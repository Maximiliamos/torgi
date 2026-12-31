"""Offline joins between independently timestamped catalogue and active-map evidence."""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

EXCLUDED = {"fedresurs.ru", "tbankrot.ru", "fedresurs", "tbankrot"}


def read_jsonl(path: Path):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def snapshot_index(manifest_path: Path, snapshot_path: Path) -> tuple[dict, dict]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if sha256(snapshot_path.read_bytes()).hexdigest() != manifest.get("snapshot_sha256"):
        raise ValueError("Snapshot digest mismatch")
    if not manifest.get("snapshot_at_utc") or not manifest.get("map_dataset"):
        raise ValueError("Snapshot timestamp or dataset missing")
    index = {}
    count = 0
    identity_missing: Counter[str] = Counter()
    for row in read_jsonl(snapshot_path):
        count += 1
        if row.get("source") in EXCLUDED or row.get("active_publication") is not True:
            continue
        if not isinstance(row.get("external_id"), str) or not row["external_id"]:
            identity_missing[row["source"]] += 1
            continue
        key = row["source"], row["external_id"]
        if key in index:
            raise ValueError("Duplicate exact active publication in snapshot")
        index[key] = {k: row.get(k) for k in ("source_lot_id", "processed_lot_id", "canonical_id",
            "has_geo", "in_map", "map_exclusion", "primary_reason", "source_identity")}
    if count != manifest.get("rows"):
        raise ValueError("Snapshot row count mismatch")
    return {"snapshot_at_utc": manifest["snapshot_at_utc"], "map_dataset": manifest["map_dataset"],
            "snapshot_sha256": manifest["snapshot_sha256"], "scope": manifest.get("scope"),
            "active_rows_without_exported_identity": dict(identity_missing)}, index


def snapshot_state(index: dict, source: str, external_id: str) -> dict:
    row = index.get((source, external_id))
    if row is None:
        return {"state": "not_matched_active_snapshot", "reason": "inactive_absent_or_unexported_identity_unproven"}
    return {"state": "active_publication", **row}


def coverage(rows: list[dict], index: dict, source: str) -> dict:
    matched = [index[(source, row["id"])] for row in rows if (source, row["id"]) in index]
    return {"unique_publication_ids": len({row["id"] for row in rows}),
            "active_publication_ids": len(matched),
            "canonical_lot_groups": len({r["canonical_id"] for r in matched if r.get("canonical_id") is not None}),
            "mapped_publication_ids": sum(r.get("in_map") is True for r in matched),
            "canonical_map_point_ids": len({r["canonical_id"] for r in matched if r.get("in_map") is True and r.get("canonical_id") is not None}),
            "unmatched_exact_active_ids": len(rows) - len(matched)}


def compare_historical_inventory(report: dict, path: Path) -> dict:
    """Old local fixture inventory records positions; title/address columns are ignored."""
    historical = json.loads(path.read_text(encoding="utf-8-sig"))
    old_ids = set()
    old_opened = set()
    position_counts: Counter[str] = Counter()
    for row in historical:
        if not isinstance(row, list) or len(row) < 4 or not isinstance(row[3], bool):
            raise ValueError("Invalid historical inventory row")
        _, procedure, native, opened = row[:4]
        position_counts[procedure] += 1
        if native:
            key = f"{report['source']}:{procedure}-{native}"
            if key in old_ids:
                raise ValueError("Historical inventory has repeated exact ID")
            old_ids.add(key)
            if opened:
                old_opened.add(key)
        elif opened:
            raise ValueError("Historical opened position has no exact identity")
    new_rows = {r["id"]: r for r in report["publications"]}
    new_opened = {k for k, r in new_rows.items() if r.get("individual_receipt")}
    current_positions = {p["procedure"]: p["declared_positions"] for p in report["procedures"]}
    return {"historical_inventory_sha256": sha256(path.read_bytes()).hexdigest(),
            "same_procedure_position_counts": dict(position_counts) == current_positions,
            "same_known_individual_ids": old_ids == set(new_rows),
            "historical_positions": len(historical), "historical_known_ids": len(old_ids),
            "historical_opened_flags": len(old_opened), "current_saved_opened": len(new_opened),
            "newly_saved_exact_ids": sorted(new_opened - old_opened), "missing_saved_exact_ids": sorted(old_opened - new_opened),
            "property_confirmed_under_current_parser_on_historical_opened_ids": sum(
                new_rows[k]["sale_property_confirmed"] is True for k in old_opened if k in new_rows),
            "property_confirmed_under_current_parser_on_current_saved_ids": report["counts"]["sale_property_confirmed"]}


def reconcile_journal(record: dict, index: dict) -> dict:
    source, parts = record["source"], record["parts"]
    issues: Counter[str] = Counter()
    raw_ids: set[str] = set()
    outcomes: dict[str, set[str]] = defaultdict(set)
    evidence_by_id: dict[str, list[dict]] = defaultdict(list)
    signatures: set[tuple[str | None, str]] = set()
    native_signatures: set[tuple[str | None, str]] = set()
    native_positions: set[tuple[str | None, int | None]] = set()
    native_receipt_count = native_repair_pages = native_overlap = native_repair_repeat = 0
    cursors: set[tuple[str | None, str | None]] = set()
    scope_ids: set[tuple[str | None, str]] = set()
    raw_occurrences = normalized_occurrences = absent_identity_rows = repeated_in_scope = 0
    previous = None
    previous_part = None
    previous_terminal = False
    signature = parts[0].get("filter") if parts else None
    if not parts:
        issues["journal_absent"] += 1
    elif parts[0].get("parent_run"):
        issues["resume_origin_missing"] += 1
    for part in parts:
        pages = part["pages"]
        if not pages or not signature or part.get("filter") != signature:
            issues["missing_receipts_or_filter_changed"] += 1
        native_count = sum(max(1, len(page.get("subpages", []))) for page in pages)
        native_receipt_count += native_count
        if native_count != part["pages_scanned"]:
            issues["receipt_count_differs_from_run_pages"] += 1
        if part["items_failed"] or part["review_pending"] or part["quarantine"]:
            issues["run_has_failures_review_or_quarantine"] += 1
        if previous_part is not None:
            before = previous_part["pages"][-1] if previous_part["pages"] else {}
            if (part.get("parent_run") != previous_part["run"] or previous_part.get("status") not in {"partial", "failed"}
                    or not previous_part.get("resume_cursor") or previous_part["resume_cursor"] != previous
                    or not previous_part.get("checkpoint_sha256") or before.get("checkpoint_sha256") != previous_part["checkpoint_sha256"]):
                issues["resume_chain_unproven"] += 1
        for page_index, page in enumerate(pages):
            weight = max(1, len(page.get("subpages", [])))
            if page_index and page["ordinal"] != pages[page_index - 1]["ordinal"] + weight:
                issues["journal_ordinal_gap"] += 1
            if previous_terminal:
                issues["page_after_terminal"] += 1
            previous_terminal = page["pagination"] in {"terminal", "end"} and page["next"] is None
            scope = page["scope"]
            if page["cursor"] != previous:
                issues["cursor_gap"] += 1
            if (scope, page["cursor"]) in cursors:
                issues["repeated_cursor_in_scope"] += 1
            cursors.add((scope, page["cursor"]))
            previous = page["next"]
            if page["filter"] != signature:
                issues["page_filter_changed"] += 1
            if page["pagination"] == "unknown" or page["quarantine"]:
                issues["unknown_pagination_or_quarantine"] += 1
            if page["pagination"] in {"terminal", "end"} and page["next"] is not None:
                issues["terminal_has_next"] += 1
            if page["pagination"] in {"more", "next"} and page["next"] is None:
                issues["nonterminal_missing_next"] += 1
            if page["signature"] and (page["raw_ids"] or page["rows"]):
                key = scope, page["signature"]
                if key in signatures:
                    issues["repeated_page_signature_in_scope"] += 1
                signatures.add(key)
            # A GIS batch carries multiple native page receipts. Its gaps
            # must be reconciled by that manifest, not counted as lost pages.
            subpages = page.get("subpages", [])
            if subpages:
                for sub in subpages:
                    raw_occurrences += len(sub["raw_ids"])
                    raw_ids.update(v for v in sub["raw_ids"] if v is not None)
                    if sub["boundary_overlap"]:
                        native_overlap += 1
                    if sub["count_proof_issue"] or sub["pagination"] == "unknown":
                        issues["native_subpage_count_or_pagination_unproven"] += 1
                    pos = sub["scope"], sub["requested"]
                    sig = sub["scope"], sub["signature"]
                    repeated = pos in native_positions or (sub["signature"] is not None and sig in native_signatures)
                    if sub["repair"]:
                        native_repair_pages += 1
                        native_repair_repeat += int(repeated)
                    elif repeated:
                        issues["repeated_native_subpage_in_scope"] += 1
                    native_positions.add(pos)
                    if sub["signature"] is not None:
                        native_signatures.add(sig)
            else:
                raw_occurrences += len(page["raw_ids"])
                raw_ids.update(v for v in page["raw_ids"] if v is not None)
            for row in page["rows"]:
                normalized_occurrences += 1
                key = row["id"]
                if key is None:
                    absent_identity_rows += 1
                    continue
                if (scope, key) in scope_ids:
                    repeated_in_scope += 1
                scope_ids.add((scope, key))
                outcomes[key].add(row["outcome"])
                evidence_by_id[key].append({"run": part["run"], "ordinal": page["ordinal"],
                    "observed_at": page["observed_at"], "outcome": row["outcome"]})
            for key in page["reused"]:
                if key is not None:
                    outcomes[key].add("reused")
                    evidence_by_id[key].append({"run": part["run"], "ordinal": page["ordinal"],
                        "observed_at": page["observed_at"], "outcome": "reused"})
        previous_part = part
    final = parts[-1] if parts else {}
    final_pages = final.get("pages", [])
    if not final_pages or final_pages[-1]["pagination"] not in {"terminal", "end"} or previous is not None or not final.get("catalogue_end_reached"):
        issues["terminal_unproven"] += 1
    if final.get("status") != "success":
        issues["run_not_success"] += 1
    rows = [{"id": key, "journal_outcomes": sorted(values), "evidence": evidence_by_id[key],
             "later_or_earlier_active_snapshot": snapshot_state(index, source, key)}
            for key, values in sorted(outcomes.items())]
    accepted = [row for row in rows if set(row["journal_outcomes"]) & {"accepted", "reused"}]
    return {"source": source, "parts": [{k: v for k, v in part.items() if k != "pages"} for part in parts],
            "issues": dict(issues), "structural_chain_without_observed_issues": not issues,
            "complete_independent_inventory_verified": False,  # no independent same-time target ID set here
            "native_receipt_pages": native_receipt_count, "native_repair_pages": native_repair_pages,
            "native_boundary_overlaps": native_overlap, "native_repair_repeated_pages": native_repair_repeat,
            "raw_identity_occurrences": raw_occurrences, "unique_raw_native_ids": len(raw_ids),
            "raw_vs_normalized_identity_relation": "unproven_do_not_subtract",
            "normalized_identity_occurrences": normalized_occurrences, "missing_or_unsafe_identity_rows": absent_identity_rows,
            "identity_unknown_reason": "unavailable_or_sanitized_public_id" if absent_identity_rows else None,
            "repeated_normalized_occurrences_in_scope": repeated_in_scope,
            "unique_normalized_publications": len(outcomes), "accepted_or_reused_comparison": coverage(accepted, index, source),
            "publications": rows}


def load_journal(path: Path) -> tuple[dict, list[dict]]:
    records = list(read_jsonl(path))
    if len(records) < 2 or records[0].get("kind") != "journal_manifest" or records[-1].get("kind") != "journal_end":
        raise ValueError("Journal incomplete")
    if records[0].get("captured_at") != records[-1].get("captured_at"):
        raise ValueError("Journal capture timestamp mismatch")
    sources = [r["source"] for r in records[1:-1] if r["source"] not in EXCLUDED]
    if len(set(sources)) != len(sources):
        raise ValueError("Repeated source journal")
    return {"captured_at": records[0]["captured_at"], "sha256": sha256(path.read_bytes()).hexdigest()}, [
        r for r in records[1:-1] if r["source"] not in EXCLUDED]
