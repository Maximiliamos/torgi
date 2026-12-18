"""Review exact-publication GEO evidence offline; never read/write a DB or call a provider.

Two JSONL inputs (schema and proof generation: docs/REPORT_GEO_EVIDENCE.md).
Every observation is bound to the exact stored source_system/external_id/URL.
Reports contain bounded hashed references only; suggested actions are read-only.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import urlsplit

from compare_geo_shadow import (
    MAX_FILE_BYTES, MAX_RECORDS, MAX_SAMPLE_LIMIT, ShadowInputError, _coordinate,
    _object_without_duplicate_fields, _parse_hash, _parse_row, _reject_json_constant,
    _sample_ref, distance_m,
)
from bankrotai.extractors import strip_property_address_nonlocation_tail
from bankrotai.services.source_verification_metadata import source_field_evidence_sha256
from bankrotai.torgi_russia_address import _LEGAL_TAIL

_MAX_LINE_BYTES = 32_768
_MAX_AGE_DAYS = 7
_CAD = re.compile(r"\d{2}:\d{2}:\d{6,7}:\d{1,20}")
_ADDRESS_DATE = re.compile(
    r"^(?:(?:дата|срок)\s+(?:окончания|начала|проведения|подведения)\b"
    r"|(?:\d{1,2}[.\-/]\d{1,2}[.\-/]\d{4}|\d{4}-\d\d-\d\d)"
    r"(?:[ t]\d{1,2}:\d{2}(?::\d{2})?)?$)"
)
_COMMON = {"source_system", "external_id", "source_url"}
_PROJECTION = _COMMON | {"address", "cadastres", "point"}
_EVIDENCE = _COMMON | {"checked_at", "response_sha256", "fields"}
_FIELDS = {"address", "complete_cadastres", "point_reference"}
_NEXT = {
    "different_text_review": "compare_exact_source_address_components",
    "non_address_confirmed": "preview_exact_source_address_correction",
    "contaminated_address_confirmed": "preview_removal_of_nonlocation_tail",
    "address_missing_in_projection": "preview_exact_source_address_fill",
    "cadastres_differ": "review_complete_asset_set_before_geo",
    "cadastres_invalid_in_projection": "review_exact_asset_set_and_invalid_values",
    "cadastres_missing_in_projection": "preview_exact_source_asset_ids",
    "cadastres_match": None,
    "address_match": None,
    "point_within_reference_tolerance": None,
    "point_outside_reference_tolerance_review": "check_object_geometry_before_moving_point",
    "point_object_not_selected": "verify_which_asset_the_point_refers_to",
    "point_reference_object_differs": "verify_independent_geometry_for_selected_asset",
    "point_missing_in_projection": "review_geo_availability",
    "point_geometry_missing": "collect_independent_precise_reference",
    "point_is_approximate": "keep_precision_label_and_review_reference",
    "evidence_missing": "obtain_exact_scoped_evidence",
    "evidence_unbound": "recheck_evidence_identity_and_original_url",
    "evidence_stale": "recheck_exact_source",
    "evidence_invalid": "rebuild_evidence_bundle_from_reviewed_source",
    "field_unproven": "collect_exact_field_evidence",
    "point_asset_not_verified": "verify_complete_asset_set_first",
}


def _read(path, *, evidence):
    rows = {}
    size = count = 0
    try:
        with path.open("rb") as handle:
            while line := handle.readline(_MAX_LINE_BYTES + 1):
                count += 1
                size += len(line)
                if count > MAX_RECORDS or size > MAX_FILE_BYTES or len(line) > _MAX_LINE_BYTES:
                    raise ShadowInputError("review input exceeds row or byte budget")
                if not line.strip():
                    continue
                try:
                    row = json.loads(line.decode("utf-8"),
                                     object_pairs_hook=_object_without_duplicate_fields,
                                     parse_constant=_reject_json_constant)
                except (ValueError, RecursionError):
                    raise ShadowInputError("invalid GEO evidence JSON") from None
                if not isinstance(row, dict) or set(row) - (_EVIDENCE if evidence else _PROJECTION):
                    raise ShadowInputError("unexpected GEO review fields")
                key, _ = _parse_row({k: row.get(k) for k in ("source_system", "external_id")})
                if not _valid_url(row.get("source_url")):
                    raise ShadowInputError("invalid exact source URL")
                if key in rows:
                    raise ShadowInputError("duplicate exact GEO publication")
                if not evidence:
                    _address(row.get("address"))
                    _cadastres(row.get("cadastres"), strict=False)
                    _point(row.get("point"), reference=False)
                rows[key] = row
    except OSError:
        raise ShadowInputError("review input could not be read") from None
    return rows


def _valid_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"\s", value):
        return False
    try:
        p = urlsplit(value)
        return (p.scheme == "https" and bool(p.hostname) and p.username is None
                and p.password is None and p.port in (443, None) and p.path.startswith("/"))
    except ValueError:
        return False


def _address(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 1500:
        raise ShadowInputError("invalid address value")
    normalized = unicodedata.normalize("NFC", value).casefold().replace("ё", "е")
    return " ".join(normalized.split()).strip(" ,.;") or None


def _cadastres(value, *, strict):
    if value is None:
        return None, False
    if not isinstance(value, list) or len(value) > 100 or any(
        not isinstance(x, str) or len(x) > 80 for x in value
    ):
        raise ShadowInputError("invalid cadastral set")
    fields = {re.sub(r"\s+", "", x) for x in value}
    invalid = any(not _CAD.fullmatch(x) for x in fields)
    if strict and invalid:
        raise ShadowInputError("invalid cadastral evidence")
    return fields, invalid


def _point(value, *, reference):
    if value is None:
        return None
    allowed = {"lat", "lon", "precision", "asset"}
    if reference:
        allowed |= {"basis", "authority_sha256", "tolerance_m"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise ShadowInputError("invalid point schema")
    precision = value.get("precision")
    if not isinstance(precision, str) or precision not in {
        "building", "parcel", "street", "settlement", "region", "unknown",
    }:
        raise ShadowInputError("unknown point precision")
    asset = value.get("asset")
    if asset is not None and (not isinstance(asset, str) or not _CAD.fullmatch(asset)):
        raise ShadowInputError("invalid point asset selection")
    location = (_coordinate(value.get("lat"), 90), _coordinate(value.get("lon"), 180))
    result = {"location": location, "precision": precision, "asset": asset}
    if reference:
        if (precision not in {"building", "parcel"} or not asset
                or value.get("basis") not in ("independent_registry", "independent_survey")):
            raise ShadowInputError("reference is not independently asset-bound and precise")
        authority = _parse_hash(value.get("authority_sha256"), "authority_sha256")
        tolerance = _coordinate(value.get("tolerance_m"), 1000)
        if not authority or tolerance < 1:
            raise ShadowInputError("invalid reference uncertainty")
        result.update(authority_sha256=authority, tolerance_m=tolerance)
    return result


def _verified(row, proof, *, now):
    if proof is None:
        return {}, "evidence_missing"
    if row["source_url"] != proof["source_url"]:
        return {}, "evidence_unbound"
    try:
        stamp = proof.get("checked_at")
        checked = datetime.fromisoformat(stamp)
        if checked.utcoffset() is None or checked > now:
            return {}, "evidence_invalid"
        if now - checked > timedelta(days=_MAX_AGE_DAYS):
            return {}, "evidence_stale"
        digest = _parse_hash(proof.get("response_sha256"), "response_sha256")
        fields = proof.get("fields")
        if not digest or not isinstance(fields, dict) or set(fields) - _FIELDS:
            return {}, "evidence_invalid"
        verified = {}
        for name, field in fields.items():
            if not isinstance(field, dict) or set(field) != {"value", "field_evidence_sha256"}:
                return {}, "evidence_invalid"
            value = field["value"]
            expected = source_field_evidence_sha256(
                field=name, source_system=row["source_system"], external_id=row["external_id"],
                source_url=row["source_url"], checked_at_utc=stamp, evidence_sha256=digest, value=value,
            )
            if expected != field["field_evidence_sha256"]:
                return {}, "evidence_invalid"
            if name == "address":
                normalized = _address(value)
                if not normalized or _ADDRESS_DATE.match(normalized):
                    return {}, "evidence_invalid"
            elif name == "complete_cadastres":
                normalized, _ = _cadastres(value, strict=True)
                if not normalized:
                    return {}, "evidence_invalid"
            else:
                normalized = _point(value, reference=True)
                if normalized is None or normalized["authority_sha256"] == digest:
                    return {}, "evidence_invalid"
            verified[name] = normalized
        return verified, "field_unproven"
    except (TypeError, ValueError, OverflowError, ShadowInputError, RecursionError):
        return {}, "evidence_invalid"


def _review(row, evidence, *, now):
    values, missing = _verified(row, evidence, now=now)
    expected_address = values.get("address")
    expected_assets = values.get("complete_cadastres")
    reference = values.get("point_reference")
    address = _address(row.get("address"))
    if expected_address is None:
        av = missing
    elif address is None:
        av = "address_missing_in_projection"
    elif address == expected_address:
        av = "address_match"
    elif _ADDRESS_DATE.match(address):
        av = "non_address_confirmed"
    else:
        original = row["address"]
        without_tail = strip_property_address_nonlocation_tail(original)
        if row["source_system"] == "torgi-russia.ru" and without_tail:
            without_tail = _LEGAL_TAIL.split(without_tail, maxsplit=1)[0]
        av = ("contaminated_address_confirmed" if _address(without_tail) == expected_address
              else "different_text_review")

    assets, invalid = _cadastres(row.get("cadastres"), strict=False)
    if expected_assets is None:
        cv = missing
    elif invalid:
        cv = "cadastres_invalid_in_projection"
    elif not assets:
        cv = "cadastres_missing_in_projection"
    else:
        cv = "cadastres_match" if assets == expected_assets else "cadastres_differ"

    point = _point(row.get("point"), reference=False)
    if not values:
        pv = missing
    elif point is None:
        pv = "point_missing_in_projection"
    elif cv != "cadastres_match":
        pv = "point_asset_not_verified"
    elif point["precision"] not in {"building", "parcel"}:
        pv = "point_is_approximate"
    elif not point["asset"]:
        pv = "point_object_not_selected"
    elif reference is None:
        pv = "point_geometry_missing"
    elif point["asset"] not in expected_assets or reference["asset"] != point["asset"]:
        pv = "point_reference_object_differs"
    elif point["precision"] != reference["precision"]:
        pv = "point_geometry_missing"
    else:
        metres = distance_m(point["location"], reference["location"])
        pv = ("point_within_reference_tolerance" if metres <= reference["tolerance_m"]
              else "point_outside_reference_tolerance_review")
    return {"address": av, "cadastres": cv, "point": pv}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projection", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--sample-limit", type=int, default=8, choices=range(MAX_SAMPLE_LIMIT + 1))
    args = parser.parse_args(argv)
    try:
        projection = _read(args.projection, evidence=False)
        evidence = _read(args.evidence, evidence=True)
        counts = defaultdict(Counter)
        examples = defaultdict(list)
        now = datetime.now(UTC)
        for key, row in projection.items():
            for axis, verdict in _review(row, evidence.get(key), now=now).items():
                counts[axis][verdict] += 1
                if _NEXT[verdict] and len(examples[(axis, verdict)]) < args.sample_limit:
                    examples[(axis, verdict)].append(_sample_ref(key))
        report = {
            "publication_count": len(projection),
            "evidence_without_exact_projection": len(evidence.keys() - projection.keys()),
            "verdicts": counts,
            "review_samples": [
                {"axis": axis, "verdict": verdict, "action": _NEXT[verdict], "refs": refs}
                for (axis, verdict), refs in examples.items()
            ],
        }
    except ShadowInputError as exc:
        print(f"Invalid GEO review input: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
