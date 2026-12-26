from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Any

import requests


DEFAULT_RETRY_STATUSES = frozenset({500, 502, 503, 504})


def request_with_retries(
    session: requests.Session,
    method: str,
    url: str,
    *,
    delays: Sequence[float] = (1.0, 2.0, 4.0),
    retry_statuses: frozenset[int] = DEFAULT_RETRY_STATUSES,
    sleep: Callable[[float], None] = time.sleep,
    **kwargs: Any,
) -> requests.Response:
    """Execute a read-only HTTP request with bounded transient retries."""
    caller = getattr(session, method)
    attempts = len(delays) + 1
    for attempt in range(attempts):
        try:
            response = caller(url, **kwargs)
        except (
            requests.Timeout,
            requests.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
        ):
            if attempt == attempts - 1:
                raise
            sleep(float(delays[attempt]))
            continue
        if int(getattr(response, "status_code", 0) or 0) in retry_statuses:
            if attempt == attempts - 1:
                return response
            sleep(float(delays[attempt]))
            continue
        return response
    raise RuntimeError("transient HTTP retry loop exhausted")

def read_with_dns_retry(send: Callable[[], requests.Response], *, method: str, gap: float = 1.0) -> requests.Response:
    """Retry only failed name resolution, never an HTTP response or JSF submission."""
    import socket
    from urllib3.exceptions import NameResolutionError

    for attempt in range(3):
        try:
            return send()
        except requests.ConnectionError as exc:
            if method.casefold() != "get" or attempt == 2 or exc.response is not None:
                raise
            if isinstance(exc, (requests.exceptions.SSLError, requests.exceptions.ProxyError)):
                raise
            # requests wraps urllib3 MaxRetryError.reason inside ConnectionError.args.
            reason = getattr(exc.args[0], "reason", None) if exc.args else None
            if not isinstance(reason, (NameResolutionError, socket.gaierror)):
                raise
            time.sleep(max(gap, 2.0 ** attempt))
    raise RuntimeError("DNS retry loop exhausted")
