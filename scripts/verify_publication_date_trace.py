"""Compare a reviewed exact-publication schedule with three offline observations.

This process does not open a database, a provider or a map endpoint. Use local
captures of the normalized provider lot, stored SourceLot and rendered map
detail. The authoritative expectation is supplied by the operator; this tool
does not authenticate or fetch the reviewed primary evidence.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo


STAGES = ("normalized", "stored", "map_detail")
FIELDS = ("application_start_at", "application_deadline", "auction_at")
MAX_BYTES = 4 * 1024 * 1024
MAX_CASES = 500
FORMAT = "publication-date-trace/v1"
_SOURCE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CLOCK = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?")


class TraceError(ValueError):
    pass


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise TraceError("duplicate JSON field")
        result[key] = value
    return result


def _invalid_json(_literal):
    raise TraceError("non-finite JSON literal")


def _exact_key(item):
    source, external = item.get("source_system"), item.get("external_id")
    if (not isinstance(source, str) or not _SOURCE.fullmatch(source)
            or not isinstance(external, str) or not 1 <= len(external) <= 160
            or external.strip() != external or not external.isprintable()):
        raise TraceError("invalid publication identity")
    return source, external


def _instant(value, *, allow_moscow_naive=False):
    if value is None:
        return None
    if not isinstance(value, str) or not _CLOCK.fullmatch(value):
        raise TraceError("a timestamp must include an explicit clock")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise TraceError("invalid timestamp") from None
    if parsed.tzinfo is None:
        if not allow_moscow_naive:
            raise TraceError("timestamp offset missing")
        parsed = parsed.replace(tzinfo=ZoneInfo("Europe/Moscow"))
    return parsed.astimezone(timezone.utc)


def _check_stage(name, stage, identity, expected):
    if stage is None:
        return {field: "stage_missing" for field in expected}
    allowed = {*FIELDS, "source_system", "external_id", "timezone"}
    if not isinstance(stage, dict) or set(stage) - allowed:
        raise TraceError("invalid stage shape")
    if _exact_key(stage) != identity:
        return {field: "identity_mismatch" for field in expected}
    if stage.get("timezone") not in (None, "Europe/Moscow"):
        raise TraceError("unsupported naive timestamp convention")
    has_moscow_contract = name != "map_detail" and stage.get("timezone") == "Europe/Moscow"
    results = {}
    for field, known in expected.items():
        if field not in stage:
            verdict = "field_missing"
        else:
            try:
                observed = _instant(stage[field], allow_moscow_naive=has_moscow_contract)
            except TraceError:
                verdict = "invalid_clock"
            else:
                if observed == known:
                    verdict = "match"
                elif observed is None:
                    verdict = "field_empty"
                elif known is None:
                    verdict = "unexpected_clock"
                else:
                    verdict = "different_instant"
        results[field] = verdict
    return results


def check_trace(document):
    if not isinstance(document, dict) or set(document) != {"format", "cases"} or document.get("format") != FORMAT:
        raise TraceError("unsupported trace format")
    cases = document.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        raise TraceError("trace must contain between 1 and 500 cases")
    stage_totals = {name: Counter() for name in STAGES}
    first_breakdown = Counter()
    output = []
    identities = set()
    for number, row in enumerate(cases, start=1):
        if not isinstance(row, dict) or set(row) - {*STAGES, "source_system", "external_id", "reviewed"}:
            raise TraceError("invalid trace case shape")
        identity = _exact_key(row)
        if identity in identities:
            raise TraceError("duplicate trace publication")
        identities.add(identity)
        reviewed = row.get("reviewed")
        if (not isinstance(reviewed, dict) or set(reviewed) - {*FIELDS, "sha256"}
                or not isinstance(reviewed.get("sha256"), str) or not _DIGEST.fullmatch(reviewed["sha256"])):
            raise TraceError("reviewed evidence digest and clock fields required")
        expectations = {field: _instant(reviewed[field]) for field in FIELDS if field in reviewed}
        if not expectations:
            raise TraceError("at least one independently reviewed field required")
        checks = {name: _check_stage(name, row.get(name), identity, expectations) for name in STAGES}
        first = {field: next((name for name in STAGES if checks[name][field] != "match"), None)
                 for field in expectations}
        for name, stage in checks.items():
            stage_totals[name].update(stage.values())
        first_breakdown.update(name if name is not None else "complete" for name in first.values())
        output.append({"case": number, "checks": checks, "first_divergence": first})
    return {
        "format": FORMAT,
        "checked_cases": len(cases),
        "all_match": not any(first_breakdown.get(stage, 0) for stage in STAGES),
        "stage_totals": {name: dict(c) for name, c in stage_totals.items()},
        "first_divergence_counts": dict(first_breakdown),
        "cases": output,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--assert-pass", action="store_true")
    args = parser.parse_args()
    try:
        with args.trace.open("rb") as file:
            body = file.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise TraceError("trace exceeds four MiB")
        document = json.loads(body, object_pairs_hook=_object, parse_constant=_invalid_json)
        result = check_trace(document)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TraceError, RecursionError) as exc:
        # Do not expose source card IDs, sensitive strings, paths or values.
        print(json.dumps({"error": str(exc) if isinstance(exc, TraceError) else "cannot read trace"}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 2 if args.assert_pass and not result["all_match"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
