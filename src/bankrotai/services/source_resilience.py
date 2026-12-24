from __future__ import annotations

import hashlib
import os
import re
import socket
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.db import AppSetting, SourceHealthState, utc_now
from bankrotai.services.electro_torgi_access import (
    SOURCE as ELECTRO_TORGI, HOLD as ELECTRO_HOLD, HOLD_KEY as ELECTRO_HOLD_KEY,
    browser_hold as electro_browser_hold, browser_verification_observed,
)
from bankrotai.services.torgi_russia_access import HOLD, REFUSAL_KEY, SOURCE as TORGI_RUSSIA, access_hold, refusal_status, refused_at


SOURCE_CIRCUIT_FAILURE_THRESHOLD = 3
SOURCE_CIRCUIT_COOLDOWN_SECONDS = 15 * 60
SOURCE_GLOBAL_FAILURE_WINDOW_SECONDS = 2 * 60
SOURCE_GLOBAL_CIRCUIT_SECONDS = 90
SOURCE_GLOBAL_FAILURE_THRESHOLD = 2
_SOURCE_RETRY_STEPS_SECONDS = (60, 180, 300, 900)

_SOURCE_PROBE_URLS = {
    "roseltorg.ru": "https://www.roseltorg.ru/search/sale",
    "etp-profit.ru": "https://etp-profit.ru/lots",
    "ausib.ru": "https://ausib.ru/etp/trade/list.html",
    "torgi.gov.ru": "https://torgi.gov.ru/",
    "lot-online.ru": "https://lot-online.ru/",
    # Torgi Russia is served at the verified IDN portal. The legacy
    # torgi-russia.ru alias does not resolve from the production Home runner.
    "torgi-russia.ru": "https://xn----etbpba5admdlad.xn--p1ai/search",
    "bidexpert.ru": "https://bidexpert.ru/",
    "fedresurs.ru": "https://fedresurs.ru/backend/biddings",
    # These sources participate in the approved seven-source production set.
    # A circuit probe only proves that the public source is reachable again;
    # the ingestion connector still performs its own fail-closed parser and
    # identity checks before any data is accepted.
    "m-ets.ru": "https://m-ets.ru/",
    "cdtrf.ru": "https://torgi.cdtrf.ru/",
    "nistp.ru": "https://nistp.ru/",
    "alfalot.ru": "https://etp.alfalot.ru/app/SearchLots/page",
    "arbbitlot.ru": "https://torgi.arbbitlot.ru/public/purchases-all/",
    "aukcioncenter.ru": "https://aukcioncenter.ru/etp/trade/list.html?show=current",
    "centerr.ru": "https://bankrupt.centerr.ru/public/purchases-all/",
    "etpu.ru": "https://bankrupt.etpu.ru/public/purchases-all/",
    "fabrikant.ru": "https://www.fabrikant.ru/procedure/search/sales?section_ids%5B%5D=6&page_limit=10",
    "rus-on.ru": "https://rus-on.ru/bankrot/trade_list.php",
    "sberbank-ast.ru": "https://utp.sberbank-ast.ru/Bankruptcy/NBT/Index/0/0/0/0",
    "sistematorg.com": "https://sistematorg.com/tradelist.php",
    "utpl.ru": "https://bankrupt.utpl.ru/public/purchases-all/",
    "vertrades.ru": "https://arest.vertrades.ru/bidding",
    "zakazrf.ru": "https://bankrot.zakazrf.ru/public/purchases-all/",
}


@dataclass(frozen=True, slots=True)
class SourceFailureClassification:
    category: str
    operational: bool
    retryable: bool
    reason: str
    http_status: int | None = None
    retry_after_seconds: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_GATE_BLOCK_CATEGORIES = frozenset({
    "manual_pause",
    "global_circuit_cooldown",
    "source_circuit_cooldown",
    "retry_cooldown",
    "access_guard_unavailable",
})


def _error_text(error: BaseException | str | None) -> str:
    if error is None:
        return ""
    if isinstance(error, BaseException):
        values: list[str] = []
        current: BaseException | None = error
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            values.append(f"{current.__class__.__name__}: {current}")
            current = current.__cause__ or current.__context__
        return " | ".join(values)
    return str(error)


def _http_status(message: str) -> int | None:
    # urllib3 prints port=443 even when DNS failed before an HTTP exchange.
    message = re.sub(r"\bport\s*=\s*\d+\b", "", message, flags=re.I)
    match = re.search(r"(?<!\d)([45]\d{2})(?!\d)", message)
    return int(match.group(1)) if match else None


def _retry_after_seconds(message: str) -> int | None:
    match = re.search(r"retry[- ]after\s*[:=]?\s*(\d{1,10})(?![\d.])", message, flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def classify_source_error(error: BaseException | str | None) -> SourceFailureClassification:
    raw = _error_text(error)
    message = raw.casefold()
    status = _http_status(message)
    # These diagnostics may contain a requested page such as 429. That
    # number is not an HTTP response or a reason to open a provider circuit.
    if any(marker in message for marker in (
        "catalogue terminal evidence missing", "contradictory catalogue pagination",
        "catalogue schema is unverified", "catalogue schema/empty result is unverified",
        "empty catalogue page contradicts provider count", "repeated catalogue page",
        "returned the wrong catalogue page", "gis returned the wrong page for category",
    )):
        return SourceFailureClassification("parser_contract", False, True, raw[:1000])
    if (
        "automatic bulk access not approved" in message
        or "provider refused access; renewed operator approval required" in message
    ):
        return SourceFailureClassification("access_limited", False, False, raw[:1000], status)
    # Access-gate decisions are not fresh observations of provider health.
    if "source_access_guard_unavailable" in message or "access guard unavailable" in message:
        return SourceFailureClassification("access_guard_unavailable", False, False, raw[:1000], status)
    if "global source network circuit" in message or "global circuit cooldown" in message:
        return SourceFailureClassification("global_circuit_cooldown", False, False, raw[:1000], status)
    if "provider circuit cooldown" in message or "source circuit cooldown" in message:
        return SourceFailureClassification("source_circuit_cooldown", False, False, raw[:1000], status)
    if "provider retry delay" in message or "retry cooldown" in message:
        return SourceFailureClassification("retry_cooldown", False, False, raw[:1000], status)
    if any(marker in message for marker in (
        "source paused", "manual pause", "manual_pause",
        "catalogue paused; scheduled date refresh deferred",
    )):
        return SourceFailureClassification("manual_pause", False, False, raw[:1000], status)
    if status == 451:
        return SourceFailureClassification("access_limited", False, False, raw[:1000], status)

    if any(
        marker in message
        for marker in (
            "uniqueviolation",
            "integrityerror",
            "duplicate key value violates unique constraint",
            "psycopg.errors",
        )
    ):
        return SourceFailureClassification("database_integrity", False, False, raw[:1000], status)
    if "coverage guard" in message:
        return SourceFailureClassification("coverage_guard", False, True, raw[:1000], status)
    if "access_limited" in message or "access limited" in message:
        return SourceFailureClassification("access_limited", False, False, raw[:1000], status)
    if any(marker in message for marker in ("schema mismatch", "schema_mismatch", "schema changed", "selector missing", "unexpected markup")):
        return SourceFailureClassification("schema_mismatch", False, True, raw[:1000], status)
    if any(marker in message for marker in ("data disagreement", "source data conflict", "conflicting source values", "detail lot identity mismatch", "identity mismatch", "price mismatch", "status mismatch")):
        return SourceFailureClassification("data_disagreement", False, False, raw[:1000], status)
    # These are deterministic parser/data-contract failures. Classify them
    # before the generic word "forbidden" can be mistaken for HTTP auth.
    if "systemic detail verification failure" in message:
        return SourceFailureClassification("parser_contract", False, False, raw[:1000], status)
    if any(
        marker in message
        for marker in (
            "quarantined malformed record",
            "systemic malformed",
            "archival forbidden",
        )
    ):
        return SourceFailureClassification("parser_contract", False, True, raw[:1000], status)
    if browser_verification_observed(error):
        return SourceFailureClassification(
            "access_limited", False, False, raw[:1000], 429, _retry_after_seconds(raw),
        )
    if status == 429 or "rate limit" in message or "too many requests" in message:
        return SourceFailureClassification(
            "http_429",
            True,
            True,
            raw[:1000],
            429,
            _retry_after_seconds(raw),
        )
    if status in {401, 403} or any(
        marker in message for marker in ("unauthorized", "forbidden", "authentication required")
    ):
        return SourceFailureClassification("authentication", False, False, raw[:1000], status)
    if status is not None and 500 <= status <= 599:
        return SourceFailureClassification("http_5xx", True, True, raw[:1000], status)
    if any(
        marker in message
        for marker in (
            "name or service not known",
            "nameresolutionerror",
            "no address associated with hostname",
            "temporary failure in name resolution",
            "nodename nor servname",
            "getaddrinfo",
            "dns resolution",
            "dns error",
        )
    ):
        return SourceFailureClassification("dns", True, True, raw[:1000], status)
    if any(
        marker in message
        for marker in (
            "ssl",
            "tls",
            "certificate verify",
            "schannel",
            "handshake",
        )
    ):
        return SourceFailureClassification("tls", True, True, raw[:1000], status)
    if any(marker in message for marker in ("connect timeout", "connection timed out", "failed to connect")):
        return SourceFailureClassification("connect_timeout", True, True, raw[:1000], status)
    if any(marker in message for marker in ("read timeout", "read timed out")):
        return SourceFailureClassification("read_timeout", True, True, raw[:1000], status)
    if "timeout" in message or "timed out" in message:
        return SourceFailureClassification("read_timeout", True, True, raw[:1000], status)
    if any(
        marker in message
        for marker in (
            "connection reset",
            "connection refused",
            "connection aborted",
            "server disconnected",
            "network is unreachable",
            "m-ets detail network failure",
            "remote end closed",
        )
    ):
        return SourceFailureClassification("network_failure", True, True, raw[:1000], status)
    if any(
        marker in message
        for marker in (
            "traceback (most recent call last)",
            "attributeerror",
            "typeerror",
            "keyerror",
            "assertionerror",
        )
    ):
        return SourceFailureClassification("internal_error", False, False, raw[:1000], status)
    if any(
        marker in message
        for marker in (
            "jsondecodeerror",
            "parser",
            "parse error",
            "unexpected html",
            "selector",
            "contract violation",
            "schema changed",
        )
    ):
        return SourceFailureClassification("parser_contract", False, True, raw[:1000], status)
    if any(marker in message for marker in ("validation", "invalid payload", "invalid response")):
        return SourceFailureClassification("validation", False, True, raw[:1000], status)
    if any(
        marker in message
        for marker in (
            "reported total changed during ingestion",
            "dropped malformed lot records",
            "quarantined malformed record",
            "systemic malformed",
            "page proof mismatch",
            "terminal identity count differs from total",
            "page size contradicts reported total",
        )
    ):
        # These are catalogue/parser consistency failures, not evidence that
        # the Home host lost network connectivity. Treating them as an
        # operational outage used to open a circuit that M-ETS could not
        # automatically recover from after the parser itself was repaired.
        return SourceFailureClassification("parser_contract", False, True, raw[:1000], status)
    return SourceFailureClassification("unknown_upstream", True, True, raw[:1000], status)


def _is_gate_block(
    classification: SourceFailureClassification,
    error: BaseException | str | None,
) -> bool:
    if classification.category in _GATE_BLOCK_CATEGORIES:
        return True
    message = _error_text(error).casefold()
    return classification.category == "access_limited" and any(
        marker in message
        for marker in (
            "automatic bulk access not approved",
            "provider refused access; renewed operator approval required",
        )
    )


def source_network_fingerprint() -> dict[str, Any]:
    """Return a non-secret route/DNS fingerprint useful for grouping incidents."""
    parts = [
        f"hostname={socket.gethostname()}",
        f"http_proxy={bool(os.environ.get('HTTP_PROXY') or os.environ.get('http_proxy'))}",
        f"https_proxy={bool(os.environ.get('HTTPS_PROXY') or os.environ.get('https_proxy'))}",
        f"no_proxy={bool(os.environ.get('NO_PROXY') or os.environ.get('no_proxy'))}",
    ]
    for filename in ("/etc/resolv.conf", "/proc/net/route"):
        try:
            with open(filename, "r", encoding="utf-8", errors="ignore") as handle:
                parts.append(handle.read(4096))
        except OSError:
            continue
    fingerprint = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]
    return {
        "fingerprint": fingerprint,
        "hostname": socket.gethostname(),
        "http_proxy_configured": bool(os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")),
        "https_proxy_configured": bool(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")),
        "no_proxy_configured": bool(os.environ.get("NO_PROXY") or os.environ.get("no_proxy")),
    }


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _state(session: Session, source_system: str) -> SourceHealthState:
    state = session.scalar(
        select(SourceHealthState).where(SourceHealthState.source_system == source_system)
    )
    if state is None:
        state = SourceHealthState(source_system=source_system, status="unknown", metadata_json={})
        session.add(state)
        session.flush()
    return state


def source_resilience_status(
    session: Session,
    source_system: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = (now or utc_now()).replace(tzinfo=None)
    state = session.scalar(
        select(SourceHealthState).where(SourceHealthState.source_system == source_system)
    )
    metadata = dict(state.metadata_json or {}) if state is not None else {}
    circuit_state = str(metadata.get("circuit_state") or "closed")
    open_until = _parse_timestamp(metadata.get("circuit_open_until"))
    if circuit_state == "open" and open_until is not None and open_until <= current:
        circuit_state = "half_open"
    return {
        "source_system": source_system,
        "provider_access_hold": access_hold(state, now=current) or electro_browser_hold(state, now=current),
        "circuit_state": circuit_state,
        "circuit_open_until": open_until,
        "next_retry_at": _parse_timestamp(metadata.get("next_retry_at")),
        "last_error_category": metadata.get("last_error_category"),
        "last_gate_block_at": _parse_timestamp(metadata.get("last_gate_block_at")),
        "last_gate_block_category": metadata.get("last_gate_block_category"),
        "last_gate_block_reason": metadata.get("last_gate_block_reason"),
        "retryable": bool(metadata.get("retryable", False)),
        "operational_failure": bool(metadata.get("operational_failure", False)),
        "consecutive_operational_failures": int(metadata.get("consecutive_operational_failures") or 0),
        "last_operational_failure_at": _parse_timestamp(metadata.get("last_operational_failure_at")),
        "last_probe_at": _parse_timestamp(metadata.get("last_probe_at")),
        "last_probe_success_at": _parse_timestamp(metadata.get("last_probe_success_at")),
        "network_fingerprint": metadata.get("network_fingerprint") or {},
    }


def provider_access_hold_reason(source_system: str) -> str:
    return ELECTRO_HOLD if source_system == ELECTRO_TORGI else HOLD


def source_circuit_blocks(
    session: Session,
    source_system: str,
    *,
    now: datetime | None = None,
) -> bool:
    state = source_resilience_status(session, source_system, now=now)
    return state["provider_access_hold"] or state["circuit_state"] in {"open", "half_open"}


def _retry_delay(classification: SourceFailureClassification, consecutive_failures: int) -> int | None:
    if not classification.retryable:
        return None
    if classification.category in {"coverage_guard", "parser_contract", "schema_mismatch", "validation"}:
        return 30 * 60
    if classification.category == "http_429":
        return classification.retry_after_seconds or 5 * 60
    index = min(max(consecutive_failures, 1) - 1, len(_SOURCE_RETRY_STEPS_SECONDS) - 1)
    return _SOURCE_RETRY_STEPS_SECONDS[index]

def source_retry_delay_seconds(
    classification: SourceFailureClassification,
    consecutive_failures: int = 1,
    *,
    jitter_key: str | None = None,
) -> int | None:
    """Return bounded delay with deterministic jitter to avoid synchronized retries."""
    base = _retry_delay(classification, consecutive_failures)
    if base is None or classification.retry_after_seconds is not None or not jitter_key:
        return base
    # Stable 0..10% additive jitter avoids test flakiness and retry stampedes.
    digest = hashlib.sha256(
        f"{jitter_key}:{classification.category}:{max(1, consecutive_failures)}".encode("utf-8")
    ).digest()
    jitter_cap = max(1, int(base * 0.10))
    return base + (int.from_bytes(digest[:2], "big") % (jitter_cap + 1))


def record_source_outcome(
    session: Session,
    source_system: str,
    *,
    success: bool,
    error: BaseException | str | None = None,
    items_seen: int | None = None,
) -> dict[str, Any]:
    now = utc_now().replace(tzinfo=None)
    state = _state(session, source_system)
    metadata = dict(state.metadata_json or {})
    if (historic_refusal := refused_at(state)) is not None:
        metadata.setdefault(REFUSAL_KEY, historic_refusal.isoformat())

    if success and electro_browser_hold(state, now=now):
        return source_resilience_status(session, source_system, now=now)
    if success:
        for key in ("last_gate_block_at", "last_gate_block_category", "last_gate_block_reason"):
            metadata.pop(key, None)
        metadata.update(
            {
                "circuit_state": "closed",
                "circuit_open_until": None,
                "next_retry_at": None,
                "last_error_category": None,
                "retryable": False,
                "operational_failure": False,
                "consecutive_operational_failures": 0,
                "network_fingerprint": source_network_fingerprint(),
            }
        )
        state.status = "healthy"
        state.last_success_at = now
        state.last_error = None
        if items_seen is not None:
            state.items_seen = max(0, int(items_seen))
        state.metadata_json = metadata
        state.updated_at = now
        session.flush()
        return source_resilience_status(session, source_system, now=now)

    classification = classify_source_error(error)
    if source_system == TORGI_RUSSIA and refusal_status(error) is not None:
        metadata[REFUSAL_KEY] = now.isoformat()
    electro_challenge = source_system == ELECTRO_TORGI and browser_verification_observed(error)
    if electro_challenge:
        metadata[ELECTRO_HOLD_KEY] = now.isoformat()
    if source_system == "fedresurs.ru" and classification.http_status in {401, 403, 451}:
        metadata["fedresurs_access_refused_at"] = now.isoformat()

    # A gate refusal is not a provider observation. In particular, a cooldown
    # response must not overwrite the 429 that opened the circuit or reset its
    # failure counter and retry deadline.
    if _is_gate_block(classification, error):
        metadata.update(
            {
                "last_gate_block_at": now.isoformat(),
                "last_gate_block_category": classification.category,
                "last_gate_block_reason": classification.category,
            }
        )
        state.metadata_json = metadata
        state.updated_at = now
        session.flush()
        return source_resilience_status(session, source_system, now=now)

    for key in ("last_gate_block_at", "last_gate_block_category", "last_gate_block_reason"):
        metadata.pop(key, None)
    existing_open_until = _parse_timestamp(metadata.get("circuit_open_until"))
    existing_circuit_open = (
        metadata.get("circuit_state") == "open"
        and existing_open_until is not None
        and existing_open_until > now
    )
    consecutive = int(metadata.get("consecutive_operational_failures") or 0)
    if classification.operational:
        consecutive += 1
        metadata["last_operational_failure_at"] = now.isoformat()
    elif not existing_circuit_open:
        consecutive = 0

    delay = source_retry_delay_seconds(
        classification,
        consecutive,
        jitter_key=source_system,
    )
    should_open = classification.operational and consecutive >= SOURCE_CIRCUIT_FAILURE_THRESHOLD
    candidate_open_until = (
        now + timedelta(
            seconds=(
                max(SOURCE_CIRCUIT_COOLDOWN_SECONDS, delay or 0)
                if source_system in {"fedresurs.ru", ELECTRO_TORGI}
                else SOURCE_CIRCUIT_COOLDOWN_SECONDS
            )
        )
        if should_open
        else None
    )
    open_until: datetime | None
    if existing_circuit_open and existing_open_until is not None:
        open_until = max(existing_open_until, candidate_open_until or existing_open_until)
    else:
        open_until = candidate_open_until
    circuit_open = open_until is not None and open_until > now
    next_retry = open_until or (now + timedelta(seconds=delay) if delay is not None else None)
    if electro_challenge and classification.retry_after_seconds is not None:
        provider_delay = now + timedelta(seconds=classification.retry_after_seconds)
        next_retry = max(next_retry or provider_delay, provider_delay)

    metadata.update(
        {
            "circuit_state": "open" if circuit_open else "closed",
            "circuit_open_until": open_until.isoformat() if open_until else None,
            "next_retry_at": next_retry.isoformat() if next_retry else None,
            "last_error_category": classification.category,
            "retryable": classification.retryable,
            "operational_failure": classification.operational,
            "consecutive_operational_failures": consecutive,
            "network_fingerprint": source_network_fingerprint(),
        }
    )
    state.status = "failed"
    state.last_failure_at = now
    state.last_error = (classification.reason or classification.category)[:5000]
    state.metadata_json = metadata
    state.updated_at = now
    session.flush()
    return source_resilience_status(session, source_system, now=now)

def source_retry_decision(
    session: Session,
    source_system: str,
    *,
    error: BaseException | str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = (now or utc_now()).replace(tzinfo=None)
    status = source_resilience_status(session, source_system, now=current)
    if status["provider_access_hold"]:
        return {"schedule": False, "reason": "access_gate_blocked", "countdown_seconds": None, **status}
    if status["circuit_state"] == "open":
        open_until = status["circuit_open_until"]
        seconds = max(1, int((open_until - current).total_seconds())) if open_until else SOURCE_CIRCUIT_COOLDOWN_SECONDS
        return {
            "schedule": False,
            "reason": "circuit_open",
            "countdown_seconds": seconds,
            **status,
        }

    classification = classify_source_error(error) if error is not None else None
    if classification is not None and _is_gate_block(classification, error):
        return {
            "schedule": False,
            "reason": "access_gate_blocked",
            "countdown_seconds": None,
            "gate_block_category": classification.category,
            **status,
        }
    if classification is not None and not status.get("last_error_category"):
        status["last_error_category"] = classification.category
        status["retryable"] = classification.retryable
        status["operational_failure"] = classification.operational
    retryable = (
        classification.retryable
        if classification is not None
        else bool(status.get("retryable"))
    )
    if not retryable:
        return {
            "schedule": False,
            "reason": "non_retryable",
            "countdown_seconds": None,
            **status,
        }

    next_retry = status.get("next_retry_at")
    if next_retry is not None:
        delay = max(1, int((next_retry - current).total_seconds()))
    else:
        delay = source_retry_delay_seconds(
            classification or SourceFailureClassification(
                str(status.get("last_error_category") or "unknown_upstream"),
                bool(status.get("operational_failure")),
                True,
                "",
            ),
            int(status.get("consecutive_operational_failures") or 1),
            jitter_key=source_system,
        ) or 60
    return {
        "schedule": True,
        "reason": "retryable",
        "countdown_seconds": delay,
        **status,
    }

def source_global_network_state(
    session: Session,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Open a short global circuit only when independent sources fail operationally together."""
    current = (now or utc_now()).replace(tzinfo=None)
    cutoff = current - timedelta(seconds=SOURCE_GLOBAL_FAILURE_WINDOW_SECONDS)
    degraded: list[tuple[str, datetime]] = []
    fingerprints: set[str] = set()
    for state in session.scalars(select(SourceHealthState)).all():
        if state.source_system == "tbankrot.ru":
            continue
        metadata = dict(state.metadata_json or {})
        if not metadata.get("operational_failure"):
            continue
        failed_at = _parse_timestamp(metadata.get("last_operational_failure_at"))
        if failed_at is None or failed_at < cutoff:
            continue
        degraded.append((state.source_system, failed_at))
        fingerprint = (metadata.get("network_fingerprint") or {}).get("fingerprint")
        if fingerprint:
            fingerprints.add(str(fingerprint))

    degraded.sort(key=lambda item: item[1])
    latest_failure_at = max((item[1] for item in degraded), default=None)
    open_until = (
        latest_failure_at + timedelta(seconds=SOURCE_GLOBAL_CIRCUIT_SECONDS)
        if latest_failure_at is not None and len(degraded) >= SOURCE_GLOBAL_FAILURE_THRESHOLD
        else None
    )
    circuit_open = bool(open_until is not None and open_until > current)
    return {
        "circuit_open": circuit_open,
        "circuit_open_until": open_until,
        "degraded_sources": [item[0] for item in degraded],
        "degraded_source_count": len(degraded),
        "network_fingerprints": sorted(fingerprints),
    }


def source_global_network_blocks(
    session: Session,
    *,
    now: datetime | None = None,
) -> bool:
    return bool(source_global_network_state(session, now=now)["circuit_open"])


def sources_due_for_probe(session: Session, *, now: datetime | None = None) -> list[str]:
    current = (now or utc_now()).replace(tzinfo=None)
    values: set[str] = set()
    global_state = source_global_network_state(session, now=current)
    globally_degraded = set(global_state["degraded_sources"]) if global_state["circuit_open"] else set()
    for state in session.scalars(select(SourceHealthState)).all():
        if state.source_system == "tbankrot.ru":
            continue
        status = source_resilience_status(session, state.source_system, now=current)
        if state.source_system == ELECTRO_TORGI:
            if status["provider_access_hold"] or (status["next_retry_at"] and status["next_retry_at"] > current):
                continue
            # A renewed operator approval may authorize a single normal probe
            # of the previously observed challenge; never retry the held state.
            if (state.metadata_json or {}).get(ELECTRO_HOLD_KEY) and status["last_error_category"] == "access_limited":
                values.add(state.source_system)
                continue
        if not status["provider_access_hold"] and (
            status["circuit_state"] == "half_open" or state.source_system in globally_degraded
        ):
            values.add(state.source_system)
    return sorted(values)


def probe_source_endpoint(source_system: str, *, timeout_seconds: float = 5.0) -> dict[str, Any]:
    if source_system == "fedresurs.ru":
        import asyncio

        from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector
        from bankrotai.db import read_session_scope
        from bankrotai.services.fedresurs_access import automatic_access_error

        with read_session_scope() as session:
            access_error = automatic_access_error(session)
        if access_error:
            return {"success": False, "source_system": source_system, "error": access_error}
        connector = FedresursBiddingsConnector(timeout=(timeout_seconds, timeout_seconds))
        try:
            health = asyncio.run(connector.healthcheck())
            return {"success": health.status == "healthy", "source_system": source_system,
                    "message": health.message, "error": None if health.status == "healthy" else health.message}
        finally:
            connector.session.close()
    if source_system == ELECTRO_TORGI:
        from bankrotai.connectors.etp_sources.electro_torgi import probe_public_catalogue
        from bankrotai.db import read_session_scope

        try:
            with read_session_scope() as session:
                state = source_resilience_status(session, source_system)
                paused = session.scalar(select(AppSetting.value).where(
                    AppSetting.key == f"source_paused:{source_system}"))
                now = utc_now().replace(tzinfo=None)
                if str(paused).strip().casefold() in {"1", "true", "yes", "on"}:
                    error = "Source paused; Electro-torgi probe deferred"
                elif state["provider_access_hold"]:
                    error = ELECTRO_HOLD
                elif state["circuit_state"] == "open" or (
                    state["next_retry_at"] is not None and state["next_retry_at"] > now
                ):
                    error = "Provider retry delay; Electro-torgi probe deferred"
                else:
                    error = None
        except Exception:
            error = "source_access_guard_unavailable"
        if error is not None:
            return {"success": False, "source_system": source_system, "error": error}
        return probe_public_catalogue(timeout_seconds=timeout_seconds)
    if source_system == "ausib.ru":
        from bankrotai.connectors.etp_sources.ausib import probe_public_catalogue

        return probe_public_catalogue(timeout_seconds=timeout_seconds)
    if source_system == "sberbank-ast.ru":
        from bankrotai.services.sberbank_ast_health import probe_sberbank_ast_catalogue

        return probe_sberbank_ast_catalogue(timeout_seconds=timeout_seconds)
    if source_system == TORGI_RUSSIA:
        from bankrotai.db import read_session_scope

        with read_session_scope() as session:
            if source_resilience_status(session, source_system)["provider_access_hold"]:
                return {"success": False, "source_system": source_system, "error": HOLD}
        # A simple HEAD check on the former alias (or HTTP 200 interstitial)
        # previously prevented automatic recovery for weeks. Verify actual
        # normalized lots at the real, validated SSR catalogue instead.
        from bankrotai.services.torgi_russia_health import probe_torgi_russia_catalogue

        return probe_torgi_russia_catalogue(timeout_seconds=timeout_seconds)
    url = _SOURCE_PROBE_URLS.get(source_system)
    if not url:
        return {"success": False, "error": "probe_not_configured", "source_system": source_system}
    try:
        request = Request(url, method="HEAD", headers={"User-Agent": "BankrotAI-source-health/1.0"})
        with urlopen(request, timeout=timeout_seconds) as response:
            status = int(getattr(response, "status", 200))
        if status == 429 or status >= 500:
            raise RuntimeError(f"HTTP {status} from source probe")
        return {"success": True, "source_system": source_system, "http_status": status, "url": url}
    except HTTPError as exc:
        status = int(exc.code)
        if status != 429 and status < 500:
            return {"success": True, "source_system": source_system, "http_status": status, "url": url}
        classification = classify_source_error(f"HTTP {status}: {exc}")
    except Exception as exc:
        classification = classify_source_error(exc)
    return {
        "success": False,
        "source_system": source_system,
        "url": url,
        "classification": classification.to_dict(),
        "error": classification.reason,
    }


def record_source_probe(
    session: Session,
    source_system: str,
    *,
    success: bool,
    error: BaseException | str | None = None,
) -> dict[str, Any]:
    now = utc_now().replace(tzinfo=None)
    state = _state(session, source_system)
    metadata = dict(state.metadata_json or {})
    if (historic_refusal := refused_at(state)) is not None:
        metadata.setdefault(REFUSAL_KEY, historic_refusal.isoformat())

    classification = classify_source_error(error) if not success else None
    if classification is not None and _is_gate_block(classification, error):
        metadata.update(
            {
                "last_gate_block_at": now.isoformat(),
                "last_gate_block_category": classification.category,
                "last_gate_block_reason": classification.category,
            }
        )
        state.metadata_json = metadata
        state.updated_at = now
        session.flush()
        return source_resilience_status(session, source_system, now=now)

    for key in ("last_gate_block_at", "last_gate_block_category", "last_gate_block_reason"):
        metadata.pop(key, None)
    metadata["last_probe_at"] = now.isoformat()
    metadata["network_fingerprint"] = source_network_fingerprint()
    if success and electro_browser_hold(state, now=now):
        return source_resilience_status(session, source_system, now=now)
    if success:
        metadata.update(
            {
                "circuit_state": "closed",
                "circuit_open_until": None,
                "next_retry_at": now.isoformat(),
                "consecutive_operational_failures": 0,
                "last_probe_success_at": now.isoformat(),
                "operational_failure": False,
            }
        )
        if (source_system == TORGI_RUSSIA and not access_hold(state, now=now)) or source_system == ELECTRO_TORGI:
            metadata["last_error_category"] = None
    else:
        assert classification is not None
        if source_system == TORGI_RUSSIA and refusal_status(error) is not None:
            metadata[REFUSAL_KEY] = now.isoformat()
        if source_system == "fedresurs.ru" and classification.http_status in {401, 403, 451}:
            metadata["fedresurs_access_refused_at"] = now.isoformat()
        if source_system == ELECTRO_TORGI and browser_verification_observed(error):
            metadata[ELECTRO_HOLD_KEY] = now.isoformat()
            if classification.retry_after_seconds is not None:
                provider_delay = now + timedelta(seconds=classification.retry_after_seconds)
                existing_retry = _parse_timestamp(metadata.get("next_retry_at"))
                metadata["next_retry_at"] = max(existing_retry or provider_delay, provider_delay).isoformat()
        metadata.update(
            {
                "last_error_category": classification.category,
                "retryable": classification.retryable,
                "operational_failure": classification.operational,
            }
        )
        if classification.operational:
            cooldown = (
                max(SOURCE_CIRCUIT_COOLDOWN_SECONDS, classification.retry_after_seconds or 0)
                if source_system in {"fedresurs.ru", ELECTRO_TORGI}
                else SOURCE_CIRCUIT_COOLDOWN_SECONDS
            )
            open_until = now + timedelta(seconds=cooldown)
            existing_open_until = _parse_timestamp(metadata.get("circuit_open_until"))
            if metadata.get("circuit_state") == "open" and existing_open_until is not None:
                open_until = max(open_until, existing_open_until)
            metadata["circuit_state"] = "open"
            metadata["circuit_open_until"] = open_until.isoformat()
            metadata["next_retry_at"] = open_until.isoformat()

    state.metadata_json = metadata
    state.updated_at = now
    session.flush()
    return source_resilience_status(session, source_system, now=now)

