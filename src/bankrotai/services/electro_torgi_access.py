"""Record Electro-torgi HTTP429 without bypassing browser verification."""
from __future__ import annotations

import math
import os
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests
from bs4 import BeautifulSoup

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


def check_429(response: requests.Response) -> None:
    """Raise a sanitized observation; do not retry or solve the challenge."""
    if response.status_code != 429:
        return
    # The observed first-party page literally displays «Проверка браузера…».
    # Check only the visible text of this 429 response, not a script or cookie.
    excerpt = BeautifulSoup(response.content[:65536], "html.parser").get_text(" ", strip=True)
    challenge = bool(re.search(r"\bпроверка\s+браузера\b", excerpt, re.I))
    reason = BROWSER_OBSERVATION if challenge else f"{SOURCE}: HTTP 429 from public GET"
    delay = retry_after_seconds(getattr(response, "headers", {}).get("Retry-After"))
    if delay is not None:
        reason += f"; Retry-After: {delay}"
    raise requests.HTTPError(reason, response=response)


def browser_verification_observed(error: BaseException | str | None) -> bool:
    return BROWSER_OBSERVATION.casefold() in str(error or "").casefold()


def browser_hold(state, *, now: datetime | None = None) -> bool:
    if state is None or state.source_system != SOURCE:
        return False
    metadata = state.metadata_json if isinstance(state.metadata_json, dict) else {}
    observed = parse_timestamp(metadata.get(HOLD_KEY))
    if observed is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    approved = parse_timestamp(os.environ.get(APPROVAL_ENV))
    return approved is None or approved <= observed or approved > current
