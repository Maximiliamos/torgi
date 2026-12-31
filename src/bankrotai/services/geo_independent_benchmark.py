"""Independent offline evaluation of saved geocoder results, not a GEO resolver.

Proof must be prepared by an examiner from a separate retained source; a
provider's accepted result, confidence, cache hit or approval is not truth.
No DB, network, production settings or output mutation. See docs/geo-independent-benchmark.md.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re

FAMILIES = {
    "nspd": "registry", "nspdmps": "registry", "nspdmps_tooltips": "registry", "reestr54": "registry",
    "photon": "osm", "photon_locality": "osm", "nominatim": "osm", "yandex": "yandex",
    "yandex_map": "yandex", "ik12": "ik12", "ik12_cadastral": "ik12",
}
EXCLUDED = {"tbankrot", "tbankrot.ru", "fedresurs", "fedresurs.ru", "efrsb", "efrsb.ru"}
LEVELS = {"locality": 1, "street": 2, "building": 3, "parcel": 3, "premise": 4}
OUTCOMES = ("correct", "false", "missing", "ambiguous", "no_independent_truth", "missing_saved_response")
HASH = re.compile(r"[a-f0-9]{64}")
METHOD = re.compile(r"[a-z0-9_.:-]{1,64}")
MAX_ROWS, MAX_LINE_BYTES, MAX_FILE_BYTES, MAX_VERTICES = 2000, 512 * 1024, 64 * 1024 * 1024, 10000


def _hash(value):
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def _time(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
    except (AttributeError, TypeError, ValueError):
        return False


def _observed_by(value, cutoff):
    if not (_time(value) and _time(cutoff)):
        return False
    return datetime.fromisoformat(value.replace("Z", "+00:00")) <= datetime.fromisoformat(cutoff.replace("Z", "+00:00"))


def _point(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    a, b = value
    if not all(type(v) in (int, float) and math.isfinite(v) for v in (a, b)) or abs(a) > 90 or abs(b) > 180:
        return None
    return float(a), float(b)


def _ring_state(point, ring):
    """GeoJSON longitude/latitude, explicit boundary is not interior proof."""
    if not isinstance(ring, list) or not 4 <= len(ring) <= MAX_VERTICES or ring[0] != ring[-1]:
        return "invalid"
    vertices = []
    for pos in ring:
        if not isinstance(pos, list) or len(pos) != 2 or _point(pos[::-1]) is None:
            return "invalid"
        vertices.append((float(pos[0]), float(pos[1])))
    area2 = sum(x * v - u * y for (x, y), (u, v) in zip(vertices, vertices[1:]))
    if area2 == 0 or len(set(vertices)) < 3 or max(x for x, _ in vertices) - min(x for x, _ in vertices) >= 180:
        return "invalid"
    yy, xx = point
    interior = False
    for (x, y), (u, v) in zip(vertices, vertices[1:]):
        cross = (xx - x) * (v - y) - (yy - y) * (u - x)
        if cross == 0 and min(x, u) <= xx <= max(x, u) and min(y, v) <= yy <= max(y, v):
            return "boundary"
        if (y > yy) != (v > yy) and xx < x + (u - x) * (yy - y) / (v - y):
            interior = not interior
    return "inside" if interior else "outside"


def polygon_state(point, geometry):
    if not isinstance(geometry, dict) or geometry.get("crs") != "EPSG:4326":
        return "invalid"
    coords = geometry.get("coordinates")
    polygons = [coords] if geometry.get("type") == "Polygon" else coords if geometry.get("type") == "MultiPolygon" else None
    if not isinstance(polygons, list) or not polygons:
        return "invalid"
    count = 0
    states = []
    for polygon in polygons:
        if not isinstance(polygon, list) or not polygon:
            return "invalid"
        count += sum(len(ring) for ring in polygon if isinstance(ring, list))
        if count > MAX_VERTICES:
            return "invalid"
        rings = [_ring_state(point, ring) for ring in polygon]
        if "invalid" in rings:
            return "invalid"
        if rings[0] == "boundary" or (rings[0] == "inside" and "boundary" in rings[1:]):
            states.append("boundary")
        elif rings[0] == "inside" and "inside" not in rings[1:]:
            states.append("inside")
        else:
            states.append("outside")
    return "inside" if "inside" in states else "boundary" if "boundary" in states else "outside"


def _truth_valid(truth, method, object_key, cutoff):
    provider = method.split(":", 1)[0]
    family = FAMILIES.get(provider)
    if not isinstance(truth, dict) or family is None:
        return False
    # Only approved, separate retained proof kinds. A general 'verified' score
    # or another provider from the same data family cannot establish truth.
    origin = truth.get("origin")
    truth_family = (FAMILIES.get(origin) if isinstance(origin, str) else None)
    if truth.get("kind") == "official_publication" and origin == "official_publication":
        truth_family = "official_publication"
    elif truth.get("kind") == "reviewed_survey" and origin == "reviewed_survey":
        truth_family = "reviewed_survey"
    elif truth.get("kind") != "verified_primary_receipt":
        return False
    return bool(truth_family and truth_family != family and truth.get("reviewed") is True
                and truth.get("object_key") == object_key and truth.get("level") in LEVELS
                and _hash(truth.get("evidence_sha256")) and _hash(truth.get("identity_sha256"))
                and _observed_by(truth.get("checked_at"), cutoff))


def evaluate(row, method):
    answer = row.get("answers", {}).get(method)
    truth = row.get("truth")
    independent = _truth_valid(truth, method, row["object_key"], row.get("observed_at"))
    # Distinguish no saved observation from a saved explicit no-result receipt.
    if answer is None:
        return "missing_saved_response", "no_retained_observation", independent
    if (isinstance(answer, dict) and answer.get("state") == "stored_selected"
            and _hash(answer.get("evidence_sha256")) and _observed_by(answer.get("checked_at"), row.get("observed_at"))
            and answer.get("object_key") == row["object_key"]):
        if not independent:
            return "no_independent_truth", "retained_normalized_result_truth_not_established", False
        return "ambiguous", "original_response_or_input_binding_not_retained", True
    if (not isinstance(answer, dict) or not _hash(answer.get("evidence_sha256"))
            or not _observed_by(answer.get("checked_at"), row.get("observed_at")) or answer.get("object_key") != row["object_key"]
            or answer.get("input_sha256") != row.get("input_sha256")
            or answer.get("raw_response_retained") is not True):
        return "ambiguous", "retained_observation_unbound", independent
    state = answer.get("state")
    if state == "no_match":
        return "missing", "explicit_no_match_receipt", independent
    if state != "single":
        return "ambiguous", "provider_result_not_single", independent
    if not independent:
        return "no_independent_truth", "truth_missing_or_same_data_family", False
    point = _point(answer.get("point"))
    level = answer.get("level")
    target = truth["level"]
    if point is None:
        raw = answer.get("point")
        if isinstance(raw, list) and _point(raw[::-1]) and polygon_state(_point(raw[::-1]), truth.get("geometry")) == "inside":
            return "false", "lat_lon_swapped", independent
        return "false", "invalid_wgs84_point", independent
    if level not in LEVELS:
        return "ambiguous", "unknown_result_precision", independent
    for field in ("locality_sha256", "street_sha256", "identity_sha256"):
        expected, actual = truth.get(field), answer.get(field)
        if _hash(expected) and _hash(actual) and expected != actual:
            return "false", f"{field.removesuffix('_sha256')}_mismatch", independent
    if LEVELS[level] < LEVELS[target]:
        if level == "locality":
            return "false", "locality_center_not_object", independent
        return "ambiguous", "insufficient_result_precision", independent
    # A building point does not prove a land parcel; same-rank types differ.
    if level != target:
        return "ambiguous", "result_object_type_differs", independent
    if answer.get("identity_sha256") != truth.get("identity_sha256"):
        return "ambiguous", "missing_exact_object_identity", independent
    if truth.get("geometry") is not None:
        status = polygon_state(point, truth["geometry"])
        if status == "inside":
            return "correct", "inside_independent_polygon_exact_identity", independent
        if status == "outside":
            swapped = _point(point[::-1])
            if swapped and polygon_state(swapped, truth["geometry"]) == "inside":
                return "false", "lat_lon_swapped", independent
            return "false", "outside_independent_polygon", independent
        return "ambiguous", "boundary_or_invalid_independent_geometry", independent
    independent_point = _point(truth.get("point"))
    # No radius/nearest-neighbor heuristic is enough to assert exact truth.
    if independent_point is not None and point == independent_point:
        return "correct", "same_independent_point_exact_identity", independent
    if independent_point is not None and _point(point[::-1]) == independent_point:
        return "false", "lat_lon_swapped", independent
    return "ambiguous", "independent_geometry_or_exact_point_match_absent", independent


def compare(rows, methods):
    """Same explicitly identified objects for every method; no implicit dedupe."""
    counter = {method: Counter({k: 0 for k in OUTCOMES}) for method in methods}
    strata: dict = defaultdict(Counter)
    gains = Counter({method: 0 for method in methods})
    examples: list[dict] = []
    decisions: list[dict] = []
    objects: set[str] = set()
    publications: set[tuple[str,str]] = set()
    excluded = 0
    verified_objects: set[str] = set()
    for row in rows:
        pubs = row["publications"]
        if any(p["source_system"] in EXCLUDED for p in pubs):
            excluded += 1
            continue
        key = row["object_key"]
        if key in objects:
            raise ValueError("Duplicate object_key; explicit object identity must be unique")
        objects.add(key)
        if row.get("object_identity_verified") is True:
            verified_objects.add(key)
        publications.update((p["source_system"], str(p.get("source_lot_id")) if p.get("source_lot_id") else p["external_id"]) for p in pubs)
        already = False
        for method in methods:
            outcome, reason, independent = evaluate(row, method)
            counter[method][outcome] += 1
            ans = row.get("answers", {}).get(method)
            if isinstance(ans, dict) and ans.get("state") == "stored_selected":
                counter[method]["retained_normalized_only"] += 1
            elif isinstance(ans, dict) and ans.get("raw_response_retained") is True:
                counter[method]["retained_raw_response"] += 1
            if independent:
                counter[method]["independent_truth_available"] += 1
            for name in ("region", "settlement_type", "asset_type"):
                strata[(method, name, row.get(name, "unknown"))][outcome] += 1
            if not already and outcome == "correct":
                gains[method] += 1
                already = True
            decision = {"object_key": key,
                        "publication_refs": [{"source_system": p["source_system"],
                            "external_id_sha256": hashlib.sha256(p["external_id"].encode()).hexdigest() if p.get("external_id") else None,
                            "source_lot_id": p.get("source_lot_id"), "processed_id": p.get("processed_id")}
                            for p in pubs],
                        "observed_at": row.get("observed_at"), "region": row.get("region", "unknown"),
                        "asset_type": row.get("asset_type", "unknown"), "settlement_type": row.get("settlement_type", "unknown"),
                        "method": method, "outcome": outcome, "reason": reason,
                        "input_sha256": row.get("input_sha256"),
                        "provider_checked_at": (row.get("answers", {}).get(method) or {}).get("checked_at"),
                        "snapshot_id": (row.get("answers", {}).get(method) or {}).get("snapshot_id"),
                        "evidence_sha256": (row.get("answers", {}).get(method) or {}).get("evidence_sha256"),
                        "truth_evidence_sha256": (row.get("truth") or {}).get("evidence_sha256") if independent else None}
            decisions.append(decision)
    seen_examples: set[str] = set()
    seen_methods: set[tuple[str,str]] = set()
    for distinct in (True, False):
        for decision in decisions:
            if len(examples) >= 5:
                break
            tag = decision["method"], decision["reason"]
            if (decision["object_key"] in seen_examples or decision["outcome"] == "missing_saved_response"
                    or (distinct and tag in seen_methods)):
                continue
            examples.append(decision)
            seen_examples.add(decision["object_key"])
            seen_methods.add(tag)
    cumulative = 0
    report = []
    for method in methods:
        cumulative += gains[method]
        report.append({"method": method, **counter[method], "checked": len(objects) - counter[method]["missing_saved_response"],
                       "verified_judgements": counter[method]["correct"] + counter[method]["false"],
                       "raw_response_missing": len(objects) - counter[method]["retained_raw_response"],
                       "incremental_verified_correct": gains[method], "cumulative_verified_correct": cumulative})
    return {"publications": len(publications), "objects": len(objects), "candidate_object_slots": len(objects), "independent_object_identities": len(verified_objects), "excluded_rows": excluded,
            "methods": report, "strata": [{"method": k[0], "dimension": k[1], "value": k[2], **v} for k, v in sorted(strata.items())],
            "examples": examples, "decisions": decisions, "semantics": "independent_saved_observations_only_not_production_gain"}


def _unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON field in audit input")
        obj[key] = value
    return obj


def _invalid_constant(_value):
    raise ValueError("Non-finite JSON number in audit input")


def read_rows(path):
    total = 0
    with path.open("rb") as handle:
        for index, line in enumerate(iter(lambda: handle.readline(MAX_LINE_BYTES + 1), b""), 1):
            total += len(line)
            if index > MAX_ROWS or len(line) > MAX_LINE_BYTES or total > MAX_FILE_BYTES:
                raise ValueError("Snapshot exceeds audit budget")
            row = json.loads(line, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
            if (not isinstance(row, dict) or not _hash(row.get("object_key")) or not _hash(row.get("input_sha256"))
                    or not _time(row.get("observed_at")) or not isinstance(row.get("publications"), list)
                    or not row["publications"] or len(row["publications"]) > 100
                    or not isinstance(row.get("answers"), dict) or len(row["answers"]) > 30
                    or any(not isinstance(a, dict) for a in row["answers"].values())
                    or (row.get("truth") is not None and not isinstance(row["truth"], dict))
                    or any(not isinstance(row.get(k, "unknown"), str) or not METHOD.fullmatch(row.get(k, "unknown"))
                           for k in ("region", "settlement_type", "asset_type"))):
                raise ValueError(f"Invalid snapshot row {index}")
            for p in row["publications"]:
                if (not isinstance(p, dict) or not isinstance(p.get("source_system"), str) or not METHOD.fullmatch(p["source_system"])
                        or not ((isinstance(p.get("external_id"), str) and 1 <= len(p["external_id"]) <= 300)
                                or (p.get("external_id") is None and type(p.get("source_lot_id")) is int and p["source_lot_id"] > 0))
                        or any(p.get(field) is not None and (type(p[field]) is not int or p[field] < 1)
                               for field in ("source_lot_id", "processed_id"))):
                    raise ValueError(f"Invalid publication binding row {index}")
            yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--methods", required=True, help="comma separated provider:method order")
    args = parser.parse_args()
    methods = args.methods.split(",")
    if not 1 <= len(methods) <= 30 or len(set(methods)) != len(methods) or any(not METHOD.fullmatch(m) for m in methods):
        parser.error("Invalid method order")
    print(json.dumps(compare(read_rows(args.snapshot), methods), ensure_ascii=False))


if __name__ == "__main__":
    main()

