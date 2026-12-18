"""Compare two offline GEO JSONL snapshots without provider or database access.

One JSON object per line. Required: source_system, external_id. Other fields:
input_hash and identity_hash (SHA-256 or null), evidence (verified, ambiguous or
missing), precision (building, parcel, street, settlement, region or unknown),
lat and lon (numeric paired WGS84 coordinates or both null). Omitted evidence is
missing. `input_hash` must use the same GEO input contract in both snapshots
(e.g. stored source_input_sha256); don't mix it with the job/cache key. Use
`identity_hash` only for an independently established asset identity computed
under the same policy in both snapshots, never as another hash of the lot key.

Join on the exact publication key, not on address, coordinates or similar IDs.
Report aggregates and bounded hashed key references only. There are no real
addresses, hashes of source evidence, raw IDs, or coordinates in the output.
A report is diagnostic, not approval to publish records or to change GEO.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import TextIO


MAX_RECORDS = 150_000
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_LINE_BYTES = 4096
MAX_SAMPLE_LIMIT = 20
EARTH_RADIUS_M = 6_371_008.8
DEFAULT_MOVEMENT_M = 100.0
_SOURCE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_HASH = re.compile(r"[a-fA-F0-9]{64}")
_FIELDS = frozenset({
    "source_system", "external_id", "object_id", "input_hash", "identity_hash",
    "evidence", "precision", "lat", "lon",
})
_RANK = {"building": 4, "parcel": 4, "street": 3, "settlement": 2, "region": 1}
_EVIDENCE = frozenset({"verified", "ambiguous", "missing"})
_Key = tuple[str, str, str]


class ShadowInputError(ValueError):
    """Input validation failed, with a diagnostic safe to print."""


@dataclass(frozen=True, slots=True)
class Observation:
    input_hash: str | None
    identity_hash: str | None
    evidence: str
    precision: str
    point: tuple[float, float] | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    by_key: dict[_Key, Observation]
    identical_duplicate_rows: int


def _object_without_duplicate_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    item: dict[str, object] = {}
    for key, value in pairs:
        if key in item:
            raise ShadowInputError("duplicate JSON field")
        item[key] = value
    return item


def _reject_json_constant(_constant: str) -> None:
    raise ShadowInputError("non-finite JSON number")


def _parse_hash(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise ShadowInputError(f"{field} is not a SHA-256")
    return value.lower()


def _coordinate(value: object, limit: int) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ShadowInputError("coordinates must be finite numbers")
    if not -limit <= value <= limit or not math.isfinite(value):
        raise ShadowInputError("coordinates outside WGS84 range")
    return float(value)


def _parse_row(item: object) -> tuple[_Key, Observation]:
    if not isinstance(item, dict) or set(item) - _FIELDS:
        raise ShadowInputError("expected an object with snapshot schema fields only")
    source, external_id = item.get("source_system"), item.get("external_id")
    if not isinstance(source, str) or not _SOURCE.fullmatch(source):
        raise ShadowInputError("invalid source_system")
    if (
        not isinstance(external_id, str)
        or not 1 <= len(external_id) <= 160
        or external_id.strip() != external_id
        or not external_id.isprintable()
    ):
        raise ShadowInputError("invalid external_id")
    evidence = item.get("evidence", "missing")
    precision = item.get("precision", "unknown")
    if not isinstance(evidence, str) or evidence not in _EVIDENCE:
        raise ShadowInputError("unknown evidence state")
    if not isinstance(precision, str) or (precision != "unknown" and precision not in _RANK):
        raise ShadowInputError("unknown precision class")
    lat, lon = item.get("lat"), item.get("lon")
    if (lat is None) != (lon is None):
        raise ShadowInputError("coordinates must be provided as a pair")
    point = (_coordinate(lat, 90), _coordinate(lon, 180)) if lat is not None else None
    object_id = item.get("object_id", "")
    if not isinstance(object_id, str) or len(object_id) > 120 or (object_id and not object_id.isprintable()):
        raise ShadowInputError("invalid object_id")
    return (source, external_id, object_id), Observation(
        _parse_hash(item.get("input_hash"), "input_hash"),
        _parse_hash(item.get("identity_hash"), "identity_hash"),
        evidence,
        precision,
        point,
    )


def read_snapshot(path: Path, *, label: str) -> Snapshot:
    """Reject the whole snapshot if one exact key has conflicting observations."""
    by_key: dict[_Key, Observation] = {}
    duplicates = lines = bytes_seen = 0
    try:
        with path.open("rb") as handle:
            while chunk := handle.readline(MAX_LINE_BYTES + 1):
                lines += 1
                bytes_seen += len(chunk)
                if lines > MAX_RECORDS or bytes_seen > MAX_FILE_BYTES:
                    raise ShadowInputError(f"{label}: snapshot exceeds line or byte budget")
                if len(chunk) > MAX_LINE_BYTES:
                    raise ShadowInputError(f"{label} line {lines}: row exceeds byte budget")
                if not chunk.strip():
                    continue
                try:
                    key, row = _parse_row(json.loads(
                        chunk.decode("utf-8"),
                        object_pairs_hook=_object_without_duplicate_fields,
                        parse_constant=_reject_json_constant,
                    ))
                except ShadowInputError as exc:
                    raise ShadowInputError(f"{label} line {lines}: {exc}") from None
                except (ValueError, RecursionError):
                    raise ShadowInputError(f"{label} line {lines}: invalid JSON") from None
                previous = by_key.get(key)
                if previous is not None:
                    if previous != row:
                        raise ShadowInputError(f"{label} line {lines}: conflicting duplicate publication key")
                    duplicates += 1
                else:
                    by_key[key] = row
    except OSError:
        raise ShadowInputError(f"{label}: snapshot could not be read") from None
    return Snapshot(by_key, duplicates)


def _sample_ref(key: _Key) -> str:
    packed = json.dumps(key, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(packed).hexdigest()[:24]


def distance_m(first: tuple[float, float], second: tuple[float, float]) -> float:
    """Great-circle distance, including points on opposite sides of the date line."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*first, *second))
    haversine = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(max(0.0, min(1.0, haversine))))


def compare(
    baseline: Snapshot, candidate: Snapshot, *,
    movement_m: float = DEFAULT_MOVEMENT_M,
    sample_limit: int = 8,
) -> dict[str, object]:
    """Compare exact keys and never treat unproven rows as comparable movement."""
    if not 0 < movement_m <= 100_000:
        raise ShadowInputError("movement threshold must be in (0, 100000] metres")
    if not 0 <= sample_limit <= MAX_SAMPLE_LIMIT:
        raise ShadowInputError("sample limit must be in [0, 20]")
    counts: Counter[str] = Counter()
    by_source: dict[str, Counter[str]] = defaultdict(Counter)
    samples: dict[str, list[dict[str, str]]] = defaultdict(list)
    maximum: float | None = None

    def record(key: _Key, bucket: str, *, sample: bool = False) -> None:
        counts[bucket] += 1
        by_source[key[0]][bucket] += 1
        if sample and sample_limit and len(samples[bucket]) < sample_limit:
            samples[bucket].append({"source_system": key[0], "publication_ref": _sample_ref(key)})

    for key in sorted(baseline.by_key.keys() | candidate.by_key.keys()):
        old, new = baseline.by_key.get(key), candidate.by_key.get(key)
        if old is None or new is None:
            record(key, "candidate_only" if old is None else "baseline_only", sample=True)
            continue
        record(key, "matched_publications")
        if old.input_hash is None or new.input_hash is None:
            record(key, "input_unproven", sample=True)
        elif old.input_hash != new.input_hash:
            record(key, "input_changed", sample=True)
        else:
            record(key, "input_unchanged")

        if old.identity_hash is None or new.identity_hash is None:
            record(key, "identity_unproven", sample=True)
        elif old.identity_hash != new.identity_hash:
            record(key, "identity_changed", sample=True)

        if "ambiguous" in {old.evidence, new.evidence}:
            record(key, "ambiguous_evidence", sample=True)
        if "missing" in {old.evidence, new.evidence}:
            record(key, "missing_evidence", sample=True)

        if old.point is None or new.point is None:
            bucket = ("coordinates_missing_both" if old.point is None and new.point is None
                      else "coordinates_gained" if old.point is None else "coordinates_lost")
            record(key, bucket, sample=True)
            continue

        if not (
            old.identity_hash is not None and old.identity_hash == new.identity_hash
            and old.input_hash is not None and new.input_hash is not None
            and old.evidence == new.evidence == "verified"
        ):
            record(key, "coordinate_comparison_unverified", sample=True)
            if distance_m(old.point, new.point) >= movement_m:
                record(key, "unverified_movement", sample=True)
            continue

        record(key, "comparable_coordinates")
        if "unknown" in {old.precision, new.precision}:
            record(key, "precision_unproven", sample=True)
        elif old.precision != new.precision:
            new_rank, old_rank = _RANK[new.precision], _RANK[old.precision]
            bucket = ("precision_increased" if new_rank > old_rank
                      else "precision_decreased" if new_rank < old_rank else "precision_changed_same_rank")
            record(key, bucket, sample=True)

        moved = distance_m(old.point, new.point)
        maximum = moved if maximum is None else max(maximum, moved)
        if moved >= movement_m:
            record(key, "material_movement", sample=True)
            record(key, "moved_after_input_change" if old.input_hash != new.input_hash
                   else "moved_with_same_input", sample=True)
        elif moved >= 0.001:
            record(key, "movement_below_threshold")
        else:
            record(key, "same_coordinates")

    return {
        "schema_version": 1,
        "mode": "offline_diagnostic_only",
        "movement_threshold_m": movement_m,
        "baseline_publications": len(baseline.by_key),
        "candidate_publications": len(candidate.by_key),
        "baseline_identical_duplicates": baseline.identical_duplicate_rows,
        "candidate_identical_duplicates": candidate.identical_duplicate_rows,
        "matched_publications": counts["matched_publications"],
        "comparable_coordinates": counts["comparable_coordinates"],
        "largest_comparable_distance_m": round(maximum, 1) if maximum is not None else None,
        "buckets": dict(counts),
        "buckets_by_source": {source: dict(values) for source, values in by_source.items()},
        "bounded_samples": dict(samples),
    }


def main(argv: list[str] | None = None, *, stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--movement-m", type=float, default=DEFAULT_MOVEMENT_M)
    parser.add_argument("--sample-limit", type=int, default=8)
    args = parser.parse_args(argv)
    try:
        report = compare(
            read_snapshot(args.baseline, label="baseline"),
            read_snapshot(args.candidate, label="candidate"),
            movement_m=args.movement_m,
            sample_limit=args.sample_limit,
        )
    except ShadowInputError as exc:
        print(f"Invalid GEO shadow input: {exc}", file=sys.stderr if stderr is None else stderr)
        return 2
    print(json.dumps(report, ensure_ascii=True, sort_keys=True, allow_nan=False),
          file=sys.stdout if stdout is None else stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
