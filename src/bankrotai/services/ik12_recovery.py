"""Isolated, bounded recovery scheduling; normal GEO retry counters are untouched."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from typing import Any

from sqlalchemy import select

from bankrotai.db import AppSetting, GeoFailure, ProcessedLot
from bankrotai.services.geo_resilience import (
    GeoProviderUnavailable,
    is_operational_category,
    provider_circuit_deadline,
    provider_health,
)
from bankrotai.services.map_lifecycle import active_map_condition

_LEDGER_KEY = "geo_ik12_recovery_ledger_v1"
_MAX_RECORDS = 1024
_MAX_PAYLOAD = 400_000
_OPERATIONAL_START = 1800
_OPERATIONAL_MAX = 21600
_SEMANTIC_DELAY = 86400
_RESERVATION_DELAY = 1800


def _clock() -> float:
    return time.time()


def _key(lot: ProcessedLot) -> str:
    # Exact source and input binding; only the digest is retained. No ID, KN,
    # address, or description is stored in the recovery ledger.
    values = [lot.id, lot.source_system, lot.external_id, lot.region_code,
              lot.region_name, lot.title, lot.description, lot.address,
              lot.cadastral_number, lot.cadastral_numbers]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _load(session: Any) -> tuple[AppSetting | None, dict[str, Any]]:
    setting = session.scalar(select(AppSetting).where(AppSetting.key == _LEDGER_KEY))
    if setting is None:
        return None, {"cursor": 0, "records": {}}
    raw = setting.value or ""
    if len(raw) > _MAX_PAYLOAD:
        raise ValueError("ledger capacity")
    ledger = json.loads(raw)
    if not isinstance(ledger, dict) or type(ledger.get("cursor")) is not int or not 0 <= ledger["cursor"] <= 2_147_483_647:
        raise ValueError("ledger schema")
    records = ledger.get("records")
    if not isinstance(records, dict) or len(records) > _MAX_RECORDS:
        raise ValueError("ledger capacity")
    for key, entry in records.items():
        if (
            not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key)
            or not isinstance(entry, dict)
            or type(entry.get("failures")) is not int or not 0 <= entry["failures"] <= 20
            or type(entry.get("checked")) not in (int, float)
            or type(entry.get("retry")) not in (int, float)
            or not 0 <= entry["checked"] <= entry["retry"] < 10_000_000_000
            or entry.get("kind") not in {"operational", "semantic", "reserved"}
        ):
            raise ValueError("ledger entry")
    return setting, ledger


def _store(session: Any, setting: AppSetting | None, ledger: dict[str, Any]) -> None:
    raw = json.dumps(ledger, separators=(",", ":"), sort_keys=True, allow_nan=False)
    if len(raw) > _MAX_PAYLOAD:
        raise ValueError("ledger capacity")
    if setting is None:
        session.add(AppSetting(key=_LEDGER_KEY, value=raw))
    else:
        setting.value = raw
    session.commit()


def _eligible():
    from bankrotai.core import utc_now

    # The recovery lane may retry a deferred NSPD miss, but it must not ignore a
    # normal queued row's future retry window or overwrite an existing point.
    return (
        select(ProcessedLot, GeoFailure.error_message)
        .join(GeoFailure, GeoFailure.lot_id == ProcessedLot.id)
        .where(
            ProcessedLot.duplicate_of_id.is_(None),
            active_map_condition(),
            ProcessedLot.cadastral_number.is_not(None),
            ProcessedLot.current_geo_lat.is_(None),
            ProcessedLot.current_geo_lon.is_(None),
            GeoFailure.status.in_(("queued", "terminal", "deferred_no_match")),
            GeoFailure.attempt_count >= 2,
            (GeoFailure.status != "queued") | GeoFailure.next_retry_at.is_(None) | (GeoFailure.next_retry_at <= utc_now()),
        )
    )


def _locked_current(lot_id: int):
    # The distributed GEO lock does not serialize ingestion. On PostgreSQL
    # lock precisely the joined projection and normal failure row, after I/O,
    # through the final validation and snapshot/ledger transaction.
    return (_eligible().where(ProcessedLot.id == lot_id)
            .with_for_update(of=(ProcessedLot, GeoFailure))
            .execution_options(populate_existing=True))


def _due(entry: dict[str, Any] | None, now: float, actual_success: float | None) -> bool:
    if entry is None or entry["retry"] <= now:
        return True
    # A genuine successful IK12 query (not a TLS route probe) permits early
    # recovery after transport failure only; it cannot disprove a semantic miss.
    return bool(entry["kind"] == "operational" and actual_success and actual_success > entry["checked"])


def _select(session: Any, ledger: dict[str, Any], limit: int, now: float, actual_success: float | None):
    from bankrotai.services.geo_backfill import _has_nspd_no_coordinate_attempt
    from bankrotai.extractors import extract_cadastral_numbers

    budget = max(limit * 20, 100)
    cursor = ledger["cursor"]
    records = ledger["records"]
    query = _eligible().order_by(GeoFailure.attempt_count.desc(), GeoFailure.last_failed_at.desc(), ProcessedLot.id)
    rows = list(session.execute(query.offset(cursor).limit(budget)).all())
    if cursor and not rows:
        cursor = 0
        rows = list(session.execute(query.limit(budget)).all())
    picked = []
    skipped = 0
    retry_times = []
    scanned = 0
    for lot, error in rows:
        scanned += 1
        ledger["cursor"] = cursor + scanned
        if not _has_nspd_no_coordinate_attempt(error):
            continue
        number = re.sub(r"\s+", "", lot.cadastral_number or "")
        if list(extract_cadastral_numbers(number)) != [number]:
            continue
        key = _key(lot)
        if not _due(records.get(key), now, actual_success):
            skipped += 1
            retry_times.append(records[key]["retry"])
            continue
        picked.append((lot.id, key, number, lot.address, lot.region_name, lot.region_code))
        if len(picked) == limit:
            break
    if not rows or (scanned == len(rows) and len(rows) < budget):
        ledger["cursor"] = 0
    return picked, skipped, min(retry_times, default=None)


def _reserve(session: Any, key: str, now: float) -> tuple[bool, dict[str, Any] | None]:
    setting, ledger = _load(session)
    records = ledger["records"]
    # Only remove expired entries when capacity requires it; never evict a hold.
    if key not in records and len(records) >= _MAX_RECORDS:
        expired = [(v["retry"], k) for k, v in records.items() if v["retry"] <= now]
        if not expired:
            return False, None
        del records[min(expired)[1]]
    previous = records.get(key)
    records[key] = {
        "kind": "reserved", "checked": now, "retry": now + _RESERVATION_DELAY,
        "failures": min(20, int((previous or {}).get("failures", 0))),
    }
    _store(session, setting, ledger)
    return True, previous


def _finish(session: Any, key: str, kind: str, now: float, *, retry_at: float | None = None, previous: dict[str, Any] | None = None) -> None:
    setting, ledger = _load(session)
    records = ledger["records"]
    if kind == "circuit" and previous is not None:
        records[key] = previous
    elif kind in ("success", "circuit"):
        records.pop(key, None)
    else:
        failures = min(20, int(records.get(key, {}).get("failures", 0)) + 1)
        delay = min(_OPERATIONAL_MAX, _OPERATIONAL_START * 2 ** min(failures - 1, 4)) if kind == "operational" else _SEMANTIC_DELAY
        records[key] = {"kind": kind, "checked": now, "retry": max(now + delay, retry_at or 0), "failures": failures}
    _store(session, setting, ledger)


def recover_nspd_failures_with_ik12(session_factory: Any, *, limit: int = 5) -> dict[str, Any]:
    from bankrotai.services import geo_backfill as gb

    started = time.monotonic()
    batch_limit = max(1, min(int(limit), 25))
    result: dict[str, Any] = {
        "status": "completed", "queued": 0, "processed": 0, "recovered": 0, "failed": 0,
        "deferred": 0, "cooldown_skipped": 0, "failure_reasons": {}, "duration_seconds": 0.0, "average_seconds": 0.0,
    }
    reasons: Counter[str] = Counter()
    with session_factory() as session:
        if gb.is_geocoding_paused(session):
            return {**result, "status": "paused"}
        if deadline := provider_circuit_deadline("ik12", external=True):
            return {**result, "status": "deferred", "deferred_reason": "circuit_open", "retry_at_epoch": deadline}
        try:
            setting, ledger = _load(session)
            old_cursor = ledger["cursor"]
            selected, skipped, earliest_retry = _select(session, ledger, batch_limit, _clock(), provider_health("ik12").last_success_at)
            if ledger["cursor"] != old_cursor:
                _store(session, setting, ledger)
        except (TypeError, ValueError, json.JSONDecodeError):
            return {**result, "status": "deferred", "deferred_reason": "recovery_ledger_invalid"}
    result["queued"] = len(selected)
    result["cooldown_skipped"] = skipped
    if not selected and skipped:
        return {**result, "status": "deferred", "deferred_reason": "recovery_cooldown", "retry_at_epoch": earliest_retry}
    for index, (lot_id, key, number, address, region_name, region_code) in enumerate(selected):
        if deadline := provider_circuit_deadline("ik12", external=True):
            result.update(status="deferred", deferred=result["deferred"] + len(selected) - index, deferred_reason="circuit_open", retry_at_epoch=deadline)
            break
        with session_factory() as session:
            if gb.is_geocoding_paused(session):
                result.update(status="deferred", deferred=result["deferred"] + len(selected) - index,
                              deferred_reason="geocoding_paused")
                break
            current = session.execute(_eligible().where(ProcessedLot.id == lot_id)).first()
            if current is None or _key(current[0]) != key or not gb._has_nspd_no_coordinate_attempt(current[1]):
                result["deferred"] += 1
                continue
            reserved, previous = _reserve(session, key, _clock())
            if not reserved:
                result.update(status="deferred", deferred=result["deferred"] + len(selected) - index, deferred_reason="recovery_ledger_capacity")
                break
        # Reserve is committed before I/O. Recheck pause on a fresh transaction
        # so a pause during reservation cannot turn into a provider request.
        with session_factory() as session:
            if gb.is_geocoding_paused(session):
                _finish(session, key, "circuit", _clock(), previous=previous)
                result.update(status="deferred", deferred=result["deferred"] + len(selected) - index,
                              deferred_reason="geocoding_paused")
                break
        kind = "semantic"
        retry_at = None
        try:
            candidate = gb.IK12_GEOCODER.search_by_cadastral_number(number)
            valid, reason = gb.validate_geocoding_result(candidate, cadastral_number=number,
                address=address, region_name=region_name, region_code=region_code)
        except GeoProviderUnavailable as exc:
            candidate = None
            valid = False
            if exc.category == "circuit_open":
                # Circuit raced after preflight: no provider request occurred.
                with session_factory() as session:
                    _finish(session, key, "circuit", _clock(), previous=previous)
                result.update(status="deferred", deferred=result["deferred"] + len(selected) - index, deferred_reason="circuit_open", retry_at_epoch=exc.retry_at)
                break
            reason = exc.category if is_operational_category(exc.category) else "provider_protocol"
            kind = "operational"
            retry_at = exc.retry_at
        except Exception as exc:
            candidate = None
            valid = False
            reason = f"exception:{exc.__class__.__name__}"

        result["processed"] += 1
        if valid and candidate is not None:
            with session_factory() as session:
                current = session.execute(_locked_current(lot_id)).first()
                if gb.is_geocoding_paused(session):
                    # A real request completed, but a pause prohibits saving.
                    # Retain the short reservation, never modify normal failure.
                    session.rollback()
                    reasons["geocoding_paused_after_request"] += 1
                    result["failed"] += 1
                    result.update(status="deferred", deferred=result["deferred"] + len(selected) - index - 1,
                                  deferred_reason="geocoding_paused")
                    break
                if current is not None and _key(current[0]) == key and gb._has_nspd_no_coordinate_attempt(current[1]):
                    lot = current[0]
                    valid_now, reason = gb.validate_geocoding_result(candidate,
                        cadastral_number=lot.cadastral_number, address=lot.address,
                        region_name=lot.region_name, region_code=lot.region_code)
                    if valid_now:
                        if gb.apply_lot_geo_result(session, lot, candidate):
                            lot.geo_input_hash = gb.geo_input_hash(lot)
                            gb.resolve_geo_failure(session, lot.id)
                            _finish(session, key, "success", _clock())
                            result["recovered"] += 1
                            continue
                        # Preserve source-specific final validation reason (e.g.
                        # RAD compound), not the earlier "validated" label.
                        if gb._final_rad_compound_rejection(candidate):
                            reason = gb._geocoding_failure_reason(candidate)
                        else:
                            last = candidate.attempts[-1] if candidate.attempts else None
                            reason = "apply_lot_geo_result_rejected"
                            if isinstance(last, dict) and last.get("source") == "source_input_identity" and last.get("valid") is False:
                                final_reason = last.get("reason")
                                if isinstance(final_reason, str) and candidate.error == "validation:" + final_reason:
                                    reason = "source_input_identity:" + final_reason
                    session.rollback()
                else:
                    reason = "source_input_changed"
        # Provider attempt happened. A failure only updates this recovery ledger.
        with session_factory() as session:
            _finish(session, key, kind, _clock(), retry_at=retry_at)
        reasons[str(reason)] += 1
        result["failed"] += 1
        if kind == "operational" and index + 1 < len(selected):
            result.update(status="deferred", deferred=result["deferred"] + len(selected) - index - 1, deferred_reason="provider_unavailable")
            break

    duration = time.monotonic() - started
    result["failure_reasons"] = dict(reasons.most_common())
    result["duration_seconds"] = round(duration, 2)
    result["average_seconds"] = round(duration / result["processed"], 3) if result["processed"] else 0.0
    return result
