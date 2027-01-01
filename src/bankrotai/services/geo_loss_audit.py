"""Read-only GEO loss snapshot; no repair, provider requests or scheduler changes."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import re
from pathlib import Path
from typing import Any
import hashlib

from sqlalchemy import and_, func, or_, select, text

from bankrotai.db import GeoFailure as F, LotGeoSnapshot as H, MapDataset, ProcessedLot as P, SessionLocal, SourceLot as S
from bankrotai.services.geographic_source_identity import geographic_source_identity_condition
from bankrotai.services.geo_backfill import _DEFERRED_STATUSES
from bankrotai.services.geo_building_projection import public_geo_projection_condition
from bankrotai.services.map_dataset_audit import dataset_membership, current_exclusion_reason
from bankrotai.services.map_lifecycle import active_map_condition, terminal_status_condition
from bankrotai.services.map_property_eligibility import map_property_evidence_columns, map_source_join_condition

EXCLUDED = ("tbankrot.ru", "fedresurs.ru", "tbankrot", "fedresurs")
CAD = re.compile(r"\d{2}:\d{2}:\d{1,9}:\d{1,12}")
TOKEN = re.compile(r"[a-zA-Z0-9_.-]{1,80}")
KNOWN_REASONS = {
    "parking_exact_unit_unverified", "building_precision_unverified",
    "provider_protocol", "circuit_open", "dns", "dns_error", "read_timeout", "connect_timeout",
    "network_error", "rate_limited", "http_429", "access_limited", "no_coordinates",
    "no_validated_coordinates", "no_results", "not_found", "empty_response", "no_match",
    "approximate_point", "missing_house_number", "uncertain_object", "wrong_region",
    "house_number_mismatch", "ambiguous_cadastral_number", "ambiguous_cadastral_numbers",
    "multi_asset_address_unverified", "malformed_cadastral_number", "address_mismatch",
    "NO_ADDRESS_OR_CADASTRE", "region_mismatch", "ambiguous", "no_house_number",
    "not_cadastral_object", "point_outside_region", "invalid_coordinates",
}
PROVIDERS = {"nspd", "nspdmps", "nspdmps_tooltips", "nspdmps_detail", "photon", "ik12",
             "nominatim", "reestr54", "manual", "yandex", "address", "cadastre", "provider"}


def iso(value):
    return value.replace(tzinfo=value.tzinfo or timezone.utc).isoformat() if value else None


def safe_token(value):
    return value if isinstance(value, str) and TOKEN.fullmatch(value) else "unknown"


def safe_id(value):
    # Public source identifiers only, never arbitrary URL, name or text.
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", value) and "://" not in value else None


def cad_set(*values):
    found = set()
    for value in values:
        if isinstance(value, list):
            found.update(cad_set(*value))
        elif isinstance(value, str):
            found.update(CAD.findall(value))
    return found


def same_text(a, b):
    return bool(a and b and " ".join(a.lower().split()) == " ".join(b.lower().split()))


def attempt_evidence(message):
    """Never export arbitrary error text or provider responses."""
    try:
        payload = json.loads(message or "")
    except (TypeError, ValueError):
        return []
    attempts = payload.get("attempts") if isinstance(payload, dict) else None
    if not isinstance(attempts, list):
        return []
    records = []
    for item in attempts:
        if not isinstance(item, dict):
            continue
        provider = item.get("provider") or item.get("source")
        reason = item.get("reason")
        records.append({
            "provider": provider if isinstance(provider, str) and provider in PROVIDERS else "unknown",
            "reason": reason if isinstance(reason, str) and reason in KNOWN_REASONS else "unknown",
            "valid": item.get("valid") if isinstance(item.get("valid"), bool) else None,
        })
    return records


def classify(row):
    """Exclusive present-state diagnosis, not inferred historical causality."""
    if row["processed_lot_id"] is None:
        return "missing_projection"
    if row["duplicate_of_id"] is not None:
        return "duplicate_projection"
    if row["processed_inactive"]:
        return "inactive_projection"
    if row["has_geo"]:
        if row.get("map_exclusion") in {"parking_exact_unit_unverified", "building_precision_unverified"}:
            return row["map_exclusion"]
        return "mapped" if row["in_map"] else "db_point_not_in_map"
    if row["historical_snapshot_id"] is not None:
        return "historical_accepted_point_missing"
    if not (row["address_present"] or row["cad_count"]):
        return "missing_input"
    if not row["address_present"] and row["cad_count"] > 1 and not row["p11_pending"]:
        return "bundle_only_outside_worker_population"
    if not row["source_identity"]:
        return "source_identity_blocked"
    if row["failure_status"] == "network_wait":
        return "provider_wait"
    reasons = {a["reason"] for a in row["attempts"]}
    if row["failure_status"] in ("terminal", "deferred_validation"):
        if any("ambiguous" in r or "multi_asset" in r for r in reasons):
            return "ambiguous"
        return "validation_reject_or_terminal"
    if row["failure_status"] == "deferred_no_match":
        return "empty_or_no_match"
    if row["runnable_due"]:
        return "scheduler_due"
    if row["p11_pending"] and row["failure_status"] not in (None, "resolved"):
        return "retry_wait_or_other_queue"
    return "unknown"


def queue_expressions(now):
    has_geo = and_(P.current_geo_lat.is_not(None), P.current_geo_lon.is_not(None))
    population = and_(P.duplicate_of_id.is_(None), active_map_condition(),
                      or_(P.cadastral_number.is_not(None), P.address.is_not(None)))
    pending = and_(population, or_(~has_geo, and_(P.needs_geo_check.is_(True), P.geo_input_hash.is_(None))))
    eligible = and_(pending, or_(
        F.id.is_(None),
        and_(F.status.not_in(("terminal", *_DEFERRED_STATUSES)),
             or_(F.next_retry_at.is_(None), F.next_retry_at <= now)),
        and_(F.status.in_(_DEFERRED_STATUSES), P.geo_input_hash.is_(None)),
    ))
    identity = geographic_source_identity_condition()
    return pending, eligible, identity


def snapshot(session, sha):
    now = session.scalar(select(func.current_timestamp()))
    if now.tzinfo is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    dataset = session.scalar(select(MapDataset).where(MapDataset.is_current.is_(True)))
    if dataset is None:
        raise ValueError("No current map dataset")
    ids = dataset_membership(session, dataset)
    pending, eligible, identity = queue_expressions(now)
    source_scope = and_(S.is_active.is_(True), S.is_archived.is_(False),
                        ~terminal_status_condition(S.source_status), S.source_system.not_in(EXCLUDED))
    latest = select(H.id).where(H.lot_id == P.id).order_by(H.observed_at.desc(), H.id.desc()).limit(1).correlate(P).scalar_subquery()
    columns = (
        S.id.label("source_lot_id"), S.canonical_lot_id, S.source_system.label("publication_source"),
        S.external_id.label("publication_external_id"), S.address.label("source_address"),
        S.cadastral_number.label("source_cad"), S.region_code.label("source_region"),
        source_scope.is_(True).label("active_publication"),
        P.id.label("processed_lot_id"), P.duplicate_of_id, P.source_system.label("processed_source"),
        P.external_id.label("processed_external_id"), P.region_code, P.cadastral_number, P.cadastral_numbers,
        P.is_archived, P.current_geo_lat.label("centroid_lat"), P.current_geo_lon.label("centroid_lon"),
        P.current_geo_source, P.current_geo_confidence, P.needs_geo_check, P.geo_input_hash,
        public_geo_projection_condition(P).label("public_geo_projection_available"),
        terminal_status_condition(P.auction_status).label("processed_terminal"),
        terminal_status_condition(S.source_status).label("source_terminal"),
        pending.is_(True).label("p11_pending"), eligible.is_(True).label("eligible_due"),
        identity.is_(True).label("source_identity"), F.status.label("failure_status"),
        F.id.label("failure_id"), F.error_message, F.attempt_count, F.last_failed_at, F.next_retry_at,
        H.id.label("historical_snapshot_id"), H.geo_source.label("historical_provider"),
        H.geo_confidence.label("historical_confidence"), H.observed_at.label("historical_observed_at"),
        H.geometry_json.is_not(None).label("historical_geometry"),
        *map_property_evidence_columns(),
    )
    # Exact source identity join, then independently include queue-only projections.
    source_query = select(*columns).select_from(S).outerjoin(P, map_source_join_condition()).outerjoin(F, F.lot_id == P.id).outerjoin(H, H.id == latest).where(source_scope)
    extra_query = select(*columns).select_from(P).outerjoin(S, map_source_join_condition()).outerjoin(F, F.lot_id == P.id).outerjoin(H, H.id == latest).where(
        ~source_scope.is_(True), P.source_system.not_in(EXCLUDED), or_(pending, P.id.in_(ids)))
    # All P11 queue counts, including excluded sources, separately from publication scope.
    queue_counts = session.execute(select(P.source_system, func.count().filter(pending),
        func.count().filter(pending, F.status == "network_wait"), func.count().filter(eligible),
        func.count().filter(eligible, identity)).select_from(P).outerjoin(F, F.lot_id == P.id)
        .where(P.duplicate_of_id.is_(None), active_map_condition(),
               or_(P.cadastral_number.is_not(None), P.address.is_not(None))).group_by(P.source_system)).all()
    yield {"type": "manifest", "schema": 1, "sha": sha, "snapshot_at_utc": iso(now),
           "map_dataset": dataset.version, "map_points_all_sources": len(ids),
           "excluded_sources": list(EXCLUDED), "queue_counts_all_sources": [
               {"source": r[0], "pending": r[1], "network_wait": r[2], "eligible": r[3], "runnable": r[4]} for r in queue_counts],
           "scope": "active nonterminal source publications plus out-of-scope map/P11 projection rows; no paused source IDs"}
    seen = set()
    for query in (source_query, extra_query):
        for r in session.execute(query.execution_options(yield_per=500)).mappings():
            p_id = r["processed_lot_id"]
            if p_id is not None and p_id in seen:
                raise ValueError("Duplicate processed identity in snapshot")
            if p_id is not None:
                seen.add(p_id)
            numbers = cad_set(r["cadastral_number"], r["cadastral_numbers"])
            source_numbers = cad_set(r["source_cad"])
            has_geo = r["centroid_lat"] is not None and r["centroid_lon"] is not None
            region = r["region_code"]
            from bankrotai.services.geo_parking_precision import parking_map_point_rejection
            precision_rejection = ("building_precision_unverified" if has_geo and r["public_geo_projection_available"] is False
                                   else parking_map_point_rejection(r) if has_geo else None)
            out = {
                "type": "row", "source": safe_token(r["publication_source"] or r["processed_source"]),
                "external_id": safe_id(r["publication_external_id"] or r["processed_external_id"]),
                "source_lot_id": r["source_lot_id"], "processed_lot_id": p_id,
                "canonical_id": r["canonical_lot_id"], "active_publication": bool(r["active_publication"]),
                "duplicate_of_id": r["duplicate_of_id"],
                "processed_inactive": bool(r["is_archived"] or r["processed_terminal"]),
                "region": safe_token(region), "source_region": safe_token(r["source_region"]),
                "region_conflict": bool(region and r["source_region"] and region != r["source_region"]),
                "address_present": bool((r["address"] or "").strip()),
                "source_address_present": bool((r["source_address"] or "").strip()),
                "address_equal": same_text(r["address"], r["source_address"]),
                "address_has_digit": bool(re.search(r"\d", r["address"] or "")),
                "cad_count": len(numbers), "source_cad_count": len(source_numbers),
                "cad_equal": bool(numbers and source_numbers and numbers == source_numbers),
                "cad_region_conflict": bool(region and any(n.split(":")[0] != region for n in numbers)),
                "category": safe_token(r["category"]), "has_geo": has_geo, "in_map": p_id in ids,
                "geo_provider": safe_token(r["current_geo_source"]), "geo_confidence": safe_token(r["current_geo_confidence"]),
                "map_exclusion": precision_rejection or (
                    current_exclusion_reason(dict(r, id=p_id)) if has_geo and p_id not in ids else None),
                "historical_snapshot_id": r["historical_snapshot_id"],
                "historical_provider": safe_token(r["historical_provider"]),
                "historical_confidence": safe_token(r["historical_confidence"]),
                "historical_observed_at": iso(r["historical_observed_at"]),
                "historical_geometry": bool(r["historical_geometry"]),
                "needs_geo_check": bool(r["needs_geo_check"]), "has_geo_hash": bool(r["geo_input_hash"]),
                "p11_pending": bool(r["p11_pending"]), "eligible_due": bool(r["eligible_due"]),
                "source_identity": bool(r["source_identity"]),
                "runnable_due": bool(r["eligible_due"] and r["source_identity"]),
                "failure_status": safe_token(r["failure_status"]) if r["failure_status"] else None,
                "failure_id": r["failure_id"], "attempt_count": r["attempt_count"],
                "last_failed_at": iso(r["last_failed_at"]), "next_retry_at": iso(r["next_retry_at"]),
                "attempts": attempt_evidence(r["error_message"]),
            }
            out["primary_reason"] = classify(out)
            yield out


def sample_records(session, choices):
    """Bounded, same-transaction sample; only explicitly asset-scoped values."""
    from bankrotai.services.property_address_evidence import extract_asset_property_address, property_address_precision
    ids = sorted({r["processed_lot_id"] for r in choices})
    from sqlalchemy.orm import load_only
    query = select(P, S).join(S, map_source_join_condition()).where(P.id.in_(ids)).options(
        load_only(P.id, P.category, P.region_code, P.address, P.cadastral_number, P.cadastral_numbers),
        load_only(S.id, S.source_system, S.external_id, S.canonical_lot_id, S.title, S.description,
                  S.cadastral_number, S.region_code, S.last_seen_at),
    )
    for p, s in session.execute(query):
        evidence = extract_asset_property_address(title=s.title, description=s.description,
                                                   cadastral_number=s.cadastral_number)
        # Omit uncertain roles and long strings; never copy entire descriptions.
        address = evidence if evidence and 4 <= property_address_precision(evidence) and len(evidence) <= 180 else None
        if address and (re.search(r"[@\n\r]|\+?\d[\d ()-]{9,}\d", address)
                        or re.search(r"\b(?:паспорт|телефон|должник|организатор|проживан|регистрац|осмотр)\w*", address, re.I)):
            address = None
        numbers = sorted(cad_set(s.cadastral_number))
        snapshots = session.execute(select(H.id, H.geo_source, H.geo_confidence, H.observed_at,
            H.geometry_json.is_not(None), H.metadata_json["verified_response_sha256"].as_string()).where(
            H.lot_id == p.id).order_by(H.observed_at.desc(), H.id.desc()).limit(20)).all()
        yield {"type": "sample", "processed_lot_id": p.id, "source_lot_id": s.id,
               "source": safe_token(s.source_system), "external_id": safe_id(s.external_id),
               "canonical_id": s.canonical_lot_id, "category": safe_token(p.category),
               "region": safe_token(p.region_code), "source_region": safe_token(s.region_code),
               "asset_address": address, "asset_address_role": "extracted_explicit_asset" if address else "unverified_omitted",
               "primary_address_equal": same_text(address, p.address),
               "source_cadastres": numbers, "processed_cadastres": sorted(cad_set(p.cadastral_number, p.cadastral_numbers)),
               "evidence_source_seen_at": iso(s.last_seen_at), "source_receipt_id": s.id,
               "stored_snapshots": [{"id": r[0], "provider": safe_token(r[1]), "confidence": safe_token(r[2]),
                   "observed_at": iso(r[3]), "geometry_present": bool(r[4]),
                   "verified_hash_present": bool(r[5] and re.fullmatch(r"[a-fA-F0-9]{64}", r[5]))} for r in snapshots],
               "snapshot_history_limit": 20, "independent_truth": "not_established"}


def read_report(directory):
    """Verify and aggregate one frozen snapshot without accessing production."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    file = directory / "snapshot.jsonl"
    digest = hashlib.sha256()
    now = datetime.fromisoformat(manifest["snapshot_at_utc"])
    counters: Counter[str] = Counter()
    by_source: dict[str, Counter[str]] = {}
    reasons: Counter[str] = Counter()
    legacy_reasons: Counter[str] = Counter()
    canonical = set()
    publications = set()
    projections = set()
    map_exclusions: Counter[str] = Counter()
    queue: Counter[str] = Counter()
    queue_age: Counter[str] = Counter()
    next_retry: dict[str, str] = {}
    examples = {}
    with file.open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            counters["rows"] += 1
            source = row["source"]
            source_counts = by_source.setdefault(source, Counter())
            if row["p11_pending"]:
                queue["pending"] += 1
                source_counts["p11_pending"] += 1
                if row["failure_status"] == "network_wait":
                    queue["network_wait"] += 1
                    source_counts["network_wait"] += 1
                    failed = row["last_failed_at"]
                    if failed:
                        age = (now - datetime.fromisoformat(failed)).total_seconds()
                        queue_age["<1h" if age < 3600 else "1h-24h" if age < 86400 else ">=24h"] += 1
                    else:
                        queue_age["unknown"] += 1
                    retry = row["next_retry_at"]
                    for attempt in row["attempts"]:
                        provider = attempt["provider"]
                        if retry and datetime.fromisoformat(retry) > now:
                            next_retry[provider] = min(retry, next_retry.get(provider, retry))
                queue["eligible_due"] += int(row["eligible_due"])
                queue["runnable_due"] += int(row["runnable_due"])
                source_counts["eligible_due"] += int(row["eligible_due"])
                source_counts["runnable_due"] += int(row["runnable_due"])
            counters["scoped_map_membership"] += int(row["in_map"])
            if not row["active_publication"]:
                counters["outside_active_publication_rows"] += 1
                continue
            publication_id = row["source_lot_id"]
            if publication_id in publications or publication_id is None:
                raise ValueError("Non-unique publication identity")
            publications.add(publication_id)
            if row["canonical_id"] is not None:
                canonical.add(row["canonical_id"])
            if row["processed_lot_id"] is not None:
                if row["processed_lot_id"] in projections:
                    raise ValueError("Non-unique projection identity")
                projections.add(row["processed_lot_id"])
            counters["active_publications"] += 1
            source_counts["active_publications"] += 1
            counters["db_coords"] += int(row["has_geo"])
            counters["in_map"] += int(row["in_map"])
            source_counts["db_coords"] += int(row["has_geo"])
            source_counts["in_map"] += int(row["in_map"])
            cross = f"db_{int(row['has_geo'])}_map_{int(row['in_map'])}"
            counters[cross] += 1
            source_counts[cross] += 1
            if row["has_geo"] and not row["in_map"]:
                map_exclusions[row["map_exclusion"] or "unknown"] += 1
            # Same rows, legacy coarse status/coordinate report vs exclusive diagnosis.
            # This is a diagnostic improvement, not a repaired-lot count.
            legacy_reasons["db_coords" if row["has_geo"] else row["failure_status"] or "no_failure_record"] += 1
            reason = classify(row)
            reasons[reason] += 1
            source_counts["reason:" + reason] += 1
            if reason not in examples and reason != "mapped":
                anonymized = hashlib.sha256(f"{source}:{publication_id}".encode()).hexdigest()[:12]
                examples[reason] = {"source": source, "publication_token": anonymized, "reason": reason,
                    "cad_count": row["cad_count"], "address_present": row["address_present"],
                    "failure_status": row["failure_status"], "eligible_due": row["eligible_due"]}
    if digest.hexdigest() != manifest["snapshot_sha256"] or counters["rows"] != manifest["rows"]:
        raise ValueError("Snapshot count or SHA mismatch")
    if sum(reasons.values()) != counters["active_publications"]:
        raise ValueError("Reason accounting mismatch")
    official_global = {key: sum(row[key] for row in manifest["queue_counts_all_sources"])
                       for key in ("pending", "network_wait", "eligible", "runnable")}
    expected_scoped = {key: sum(row[key] for row in manifest["queue_counts_all_sources"]
                               if row["source"] not in manifest["excluded_sources"])
                       for key in official_global}
    if (queue["pending"], queue["network_wait"], queue["eligible_due"], queue["runnable_due"]) != (
        expected_scoped["pending"], expected_scoped["network_wait"], expected_scoped["eligible"], expected_scoped["runnable"],
    ):
        raise ValueError("Scoped P11 counts diverge from selection snapshot")
    return {"snapshot_at_utc": manifest["snapshot_at_utc"], "sha": manifest["sha"],
        "snapshot_sha256": manifest["snapshot_sha256"], "map_dataset": manifest["map_dataset"],
        "scope": manifest["scope"], "totals": dict(counters), "unique_canonical_assets": len(canonical),
        "unique_processed_projections": len(projections), "map_points_all_sources": manifest["map_points_all_sources"],
        "map_membership_outside_captured_scope_or_unreconciled": manifest["map_points_all_sources"] - counters["scoped_map_membership"],
        "legacy_coarse_groups": dict(legacy_reasons), "exclusive_current_reasons": dict(reasons),
        "db_point_not_in_map_reasons": dict(map_exclusions),
        "by_source": {key: dict(value) for key, value in sorted(by_source.items())},
        "official_global_p11_reference_includes_excluded_sources": official_global,
        "scoped_p11_same_predicates": dict(queue), "network_wait_last_failure_age": dict(queue_age),
        "forecast_next_stored_retry_by_attempt_provider_not_execution_guarantee": next_retry,
        "anonymized_examples": examples,
        "limitations": ["Historical snapshot presence is not proof of a still-valid point or parser regression.",
                        "No independent provider truth or fresh external responses.",
                        "Unknown attempt codes intentionally not exported; status does not prove a precise cause.",
                        "Map membership is from published dataset while other fields represent snapshot-time database."]}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", help="Verified installed image SHA")
    parser.add_argument("--report", type=Path, help="Offline directory with snapshot.jsonl and manifest.json")
    parser.add_argument("--include-sample", action="store_true", help="Emit bounded explicitly asset-scoped local sample")
    args = parser.parse_args()
    if args.report:
        print(json.dumps(read_report(args.report), indent=2, ensure_ascii=True))
        return
    if not args.sha or not re.fullmatch(r"[a-f0-9]{40}", args.sha):
        parser.error("Expected exact full Git SHA")
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '60s'"))
        choices: dict[tuple[str, str], dict[str, Any]] = {}
        for row in snapshot(session, args.sha):
            print(json.dumps(row, ensure_ascii=True, separators=(",", ":")))
            if row["type"] == "row" and row["active_publication"] and row["processed_lot_id"] is not None:
                key = (row["source"], row["primary_reason"])
                prior = choices.get(key)
                if prior is None or row["processed_lot_id"] < prior["processed_lot_id"]:
                    choices[key] = row
        selected: list[dict[str, Any]] = []
        counts: Counter[str] = Counter()
        for key in sorted(choices, key=lambda key: (key[1], key[0])):
            if counts[key[1]] < 6 and len(selected) < 72:
                selected.append(choices[key])
                counts[key[1]] += 1
        if args.include_sample:
            for row in sample_records(session, selected):
                print(json.dumps(row, ensure_ascii=True, separators=(",", ":")))

if __name__ == "__main__":
    main()
