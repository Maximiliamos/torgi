"""Keep a confirmed provider refusal out of automatic Torgi Russia traffic."""
from __future__ import annotations

from datetime import datetime, timezone
import os
import re
from urllib.parse import urlsplit

import requests

from bankrotai.services.incremental_detail_cache import parse_timestamp

SOURCE = "torgi-russia.ru"
FIRST_PARTY_HOSTS = frozenset({"xn----etbpba5admdlad.xn--p1ai", "xn--80aqu.xn----etbpba5admdlad.xn--p1ai"})
REFUSAL_STATUS = frozenset({401, 403, 451})
REFUSAL_KEY = "torgi_russia_access_refused_at"
APPROVAL_ENV = "TORGI_RUSSIA_AUTOMATIC_ACCESS_APPROVED_AT"
HOLD = "Torgi Russia access_limited: provider refused access; renewed operator approval required"
_FORMAT = re.compile(r"Torgi Russia provider refused HTTP (401|403|451)\b", re.I)
_LEGACY = re.compile(r"(?:HTTP\s+)?(401|403|451)\s+Client Error.*for url: https://"
                     r"(?:xn----etbpba5admdlad\.xn--p1ai|xn--80aqu\.xn----etbpba5admdlad\.xn--p1ai)/", re.I)


class TorgiRussiaAccessRefused(requests.HTTPError):
    """Stable first-party observation with the original typed HTTP response."""

    def __init__(self, response: requests.Response):
        super().__init__(f"Torgi Russia provider refused HTTP {response.status_code}", response=response)


def checked_http_status(url: str, response: requests.Response) -> int:
    status = int(getattr(response, "status_code", 0) or 0)
    if status in REFUSAL_STATUS:
        hosts = [urlsplit(value) for value in (url, response.url or url)]
        if all(item.scheme == "https" and item.netloc in FIRST_PARTY_HOSTS for item in hosts):
            raise TorgiRussiaAccessRefused(response)
    return status


def refusal_status(error: BaseException | str | None) -> int | None:
    if isinstance(error, TorgiRussiaAccessRefused):
        return error.response.status_code if error.response is not None else None
    match = _FORMAT.search(str(error or "")) or _LEGACY.search(str(error or ""))
    return int(match[1]) if match else None


def refused_at(state) -> datetime | None:
    if state is None or state.source_system != SOURCE:
        return None
    metadata = state.metadata_json if isinstance(state.metadata_json, dict) else {}
    refused = parse_timestamp(metadata.get(REFUSAL_KEY))
    if refused is None and refusal_status(state.last_error) is not None:
        refused = parse_timestamp(state.updated_at)
    return refused


def access_hold(state, *, now: datetime | None = None) -> bool:
    refused = refused_at(state)
    if refused is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    approved = parse_timestamp(os.environ.get(APPROVAL_ENV))
    return approved is None or approved <= refused or approved > current
