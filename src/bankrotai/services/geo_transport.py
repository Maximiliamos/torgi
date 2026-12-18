"""Thread-confined connections for public cadastral lookups during a single batch."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import threading
import time

import requests

from bankrotai.services.geo_resilience import classify_transport_exception

_local = threading.local()


@contextmanager
def geo_workers(workers):
    sessions = []

    def init():
        session = requests.Session()
        sessions.append(session)
        _local.session = session

    try:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="geo-bulk", initializer=init) as pool:
            yield pool
    finally:
        for session in sessions:
            session.close()


def cadastral_get(url, *, retry_dns=False, **kwargs):
    session = getattr(_local, "session", None)
    if session is None:
        return requests.get(url, **kwargs)
    # Keep TCP/TLS alive without carrying one lot's cookies into another lookup.
    session.cookies.clear()
    try:
        return session.get(url, **kwargs)
    except requests.ConnectionError as exc:
        if not retry_dns or classify_transport_exception(exc) != "dns_error":
            raise
        time.sleep(0.35)
        return session.get(url, **kwargs)
