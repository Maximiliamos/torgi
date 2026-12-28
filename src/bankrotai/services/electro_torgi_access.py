"""Record Electro-torgi HTTP429 without bypassing browser verification."""
from __future__ import annotations

import math
import os
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests
from bankrotai.services.electro_torgi_verification import is_verification_document
from bankrotai.services.source_access_guard import SourceAccessBlocked

from bankrotai.services.incremental_detail_cache import parse_timestamp

SOURCE = "electro-torgi.ru"
BROWSER_OBSERVATION = f"{SOURCE}: HTTP 429 provider browser verification required"
HOLD = f"{SOURCE}: provider browser verification hold; automatic bulk access not approved"
HOLD_KEY = "electro_torgi_browser_verification_at"
# Only an operator may set this time after the provider has authorized access.
# This is not a switch to enable ingestion or to solve a verification challenge.
APPROVAL_ENV = "ELECTRO_TORGI_AUTOMATIC_ACCESS_APPROVED_AT"


def retry_after_seconds(value: str | None, *, now: datetime | None = None) -> int | None:
    """Parse the two HTTP Retry-After formats; never shorten valid delays."""
    if value is None:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,10}", value):
        return int(value)
    try:
        until = parsedate_to_datetime(value)
        if until.tzinfo is None:
            return None
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        seconds = max(0, math.ceil((until - current).total_seconds()))
        return seconds if seconds <= 9_999_999_999 else None
    except (ValueError, TypeError, OverflowError):
        return None


def provider_response_failure(
    status: int, content: bytes | str, retry_after: str | None = None,
) -> str | None:
    """Identify explicit evidence of access refusal, never record raw HTML."""
    if status in {200, 429} and is_verification_document(content):
        reason = f"{SOURCE}: HTTP {status} provider browser verification required; verification document"
    elif status == 429:
        reason = f"{SOURCE}: HTTP 429 from public GET"
    elif status in {401, 403, 451}:
        reason = f"{SOURCE}: access_limited HTTP {status} public document refused; no retry"
    else:
        return None
    delay = retry_after_seconds(retry_after)
    if delay is not None:
        reason += f"; Retry-After: {delay}"
    return reason


def check_429(response: requests.Response) -> None:
    """Compatibility entry point for the original HTTP429 classifier tests."""
    if response.status_code == 429:
        reason = provider_response_failure(
            429, response.content, response.headers.get("Retry-After"),
        )
        raise requests.HTTPError(reason)


def browser_verification_status(error: BaseException | str | None) -> int | None:
    match = re.search(
        rf"{re.escape(SOURCE)}: HTTP (200|429) provider browser verification required",
        str(error or ""), re.I,
    )
    return int(match.group(1)) if match else None


def browser_verification_observed(error: BaseException | str | None) -> bool:
    return browser_verification_status(error) is not None


def require_probe_access() -> None:
    """Read-only scoped recovery gate; it may admit a due half-open probe."""
    from sqlalchemy import select
    from bankrotai.db import AppSetting, read_session_scope, utc_now
    from bankrotai.services.source_resilience import source_resilience_status

    try:
        with read_session_scope() as session:
            state = source_resilience_status(session, SOURCE)
            paused = session.scalar(select(AppSetting.value).where(
                AppSetting.key == f"source_paused:{SOURCE}"))
            now = utc_now().replace(tzinfo=None)
            if str(paused).strip().casefold() in {"1", "true", "yes", "on"}:
                error = "Source paused; Electro-torgi probe deferred"
            elif state["provider_access_hold"]:
                error = HOLD
            elif state["circuit_state"] == "open" or (
                state["next_retry_at"] is not None and state["next_retry_at"] > now
            ):
                error = "Provider retry delay; Electro-torgi probe deferred"
            else:
                error = None
    except Exception:
        error = "source_access_guard_unavailable"
    if error is not None:
        raise SourceAccessBlocked(error)


def browser_hold(state, *, now: datetime | None = None) -> bool:
    if state is None or state.source_system != SOURCE:
        return False
    metadata = state.metadata_json if isinstance(state.metadata_json, dict) else {}
    observed = parse_timestamp(metadata.get(HOLD_KEY))
    if observed is None and browser_verification_observed(getattr(state, "last_error", None)):
        observed = parse_timestamp(getattr(state, "last_failure_at", None))
    if observed is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    approved = parse_timestamp(os.environ.get(APPROVAL_ENV) or os.environ.get("ELECTRO_TORGI_BROWSER_ACCESS_APPROVED_AT"))
    # Keep initial consent and the provider deadline, without requiring a new timestamp.
    retry = parse_timestamp(metadata.get("next_retry_at"))
    until = observed + timedelta(minutes=15)
    return approved is None or approved > current or current < max(until, retry or until)
