"""Read-only verification of persisted source-sale exclusion evidence."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from bankrotai.db import SessionLocal, SourceLot
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.real_estate_filter import has_disallowed_real_estate_terms
from bankrotai.services.sale_evidence import digest

_EXACT_REASONS = {
    "bidexpert.ru": {"bidexpert_exact_lease", "bidexpert_exact_share", "bidexpert_forest_use"},
    "roseltorg.ru": {"explicit_rental_transaction"},
}
_EXCLUDED = {"tbankrot.ru", "tbankrot", "fedresurs.ru", "fedresurs"}
_COARSE = "property_or_geo_identity_evidence_rejected"


def classify_exclusion(source: Any, *, now: datetime) -> str:
    """Validate receipt integrity, not the historical source-card assertion.

    No class denotes permission to restore an excluded lot.
    """
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    if raw.get("source_sale_eligibility") is not False:
        return "flag_absent"
    proof = raw.get("source_sale_eligibility_evidence")
    if not isinstance(proof, dict):
        return "receipt_missing"
    stamp = parse_timestamp(proof.get("checked_at_utc"))
    if (proof.get("external_id") != source.external_id
            or not proof.get("source_url")
            or proof.get("source_url") not in (source.source_url, source.lot_url)
            or stamp is None or stamp > now):
        return "receipt_identity_or_time_invalid"
    reason = proof.get("reason")
    if "value" in proof:
        if (proof.get("value") is not False or proof.get("source_system") != source.source_system
                or reason not in _EXACT_REASONS.get(source.source_system, set())
                or proof.get("sha256") != digest({k: v for k, v in proof.items() if k != "sha256"})):
            return "exact_receipt_invalid"
        if source.source_system == "roseltorg.ru":
            sha = proof.get("detail_evidence_sha256")
            if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
                return "exact_receipt_invalid"
        return "exact_retained_" + str(reason)
    # Legacy record_exclusions hashes a different schema. Its title does not
    # preserve the full rejected description, and a current stored listing
    # may predate the exclusion. Neither gap establishes an erroneous flag.
    title = proof.get("title")
    expected = hashlib.sha256(json.dumps({
        "external_id": proof.get("external_id"), "title": title, "reason": reason,
    }, sort_keys=True, default=str).encode()).hexdigest()
    if not isinstance(title, str) or proof.get("sha256") != expected:
        return "legacy_receipt_invalid"
    if reason == "share_or_heritage":
        old = has_disallowed_real_estate_terms(title)
        current = has_disallowed_real_estate_terms(source.title, source.description)
        if old and current:
            return "legacy_share_both"
        if old:
            return "legacy_share_receipt_title_only"
        if current:
            return "legacy_share_current_only"
        return "legacy_share_neither_recheck"
    if reason == "explicit_rental_title":
        return "legacy_rental_title_receipt"
    return "legacy_other_recheck"


def load_scope(directory: Path) -> list[dict]:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    data = (directory / "snapshot.jsonl").read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest["snapshot_sha256"]:
        raise ValueError("Frozen snapshot SHA mismatch")
    rows = [json.loads(line) for line in data.splitlines() if line]
    if len(rows) != manifest["rows"]:
        raise ValueError("Frozen snapshot row count mismatch")
    selected = [r for r in rows if r.get("map_exclusion") == _COARSE
                and r.get("source") not in _EXCLUDED and r.get("active_publication") is True]
    ids = [r["source_lot_id"] for r in selected]
    if len(set(ids)) != len(ids) or any(type(i) is not int for i in ids):
        raise ValueError("Ambiguous frozen source identity")
    return selected


def audit(session: Any, rows: list[dict], *, now: datetime, include_ids: bool = False) -> dict:
    counts: Counter[str] = Counter()
    per_source: Counter[tuple[str, str]] = Counter()
    examples: dict[tuple[str, str], str] = {}
    recheck: list[dict] = []
    by_id = {r["source_lot_id"]: r for r in rows}
    for start in range(0, len(rows), 500):
        chunk = rows[start:start + 500]
        actual = {s.id: s for s in session.scalars(select(SourceLot).where(
            SourceLot.id.in_([r["source_lot_id"] for r in chunk])))}
        for r in chunk:
            s = actual.get(r["source_lot_id"])
            key = r["source"]
            if key in _EXCLUDED:
                raise ValueError("Excluded source in audit scope")
            if s is None or (s.source_system, s.external_id, s.processed_lot_id) != (
                    key, r["external_id"], r["processed_lot_id"]):
                result = "frozen_identity_missing_or_changed"
            else:
                result = classify_exclusion(s, now=now)
            counts[result] += 1
            per_source[(key, result)] += 1
            examples.setdefault((key, result), hashlib.sha256(str(r["processed_lot_id"]).encode()).hexdigest()[:12])
            if include_ids and result == "legacy_share_neither_recheck" and s is not None:
                recheck.append({"source_system": key, "external_id": s.external_id,
                                "source_lot_id": s.id, "processed_lot_id": s.processed_lot_id})
    return {"scope": len(by_id), "counts": dict(counts), "groups": [
        {"source": source, "reason": reason, "count": n, "example_sha12": examples[(source, reason)]}
        for (source, reason), n in sorted(per_source.items())],
        "priority_exact_recheck": recheck, "changes": 0,
        "semantics": "receipt_integrity_not_independent_sale_or_ownership_proof"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot_directory", type=Path)
    parser.add_argument("--include-ids", action="store_true", help="Local-only bounded native ID review list")
    args = parser.parse_args()
    scope = load_scope(args.snapshot_directory)
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout=60000"))
        report = audit(session, scope, now=datetime.now(timezone.utc), include_ids=args.include_ids)
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
