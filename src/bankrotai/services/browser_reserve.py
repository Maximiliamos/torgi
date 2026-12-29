"""Bounded browser queue for public HTML returned by trusted source connectors."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from bankrotai.services.electro_torgi_verification import is_verification_document

log = logging.getLogger(__name__)
MAX_BYTES = 2_000_000
_EXCLUDED = {"tbankrot.ru", "fedresurs.ru", "electro-torgi.ru"}
_EXTRA = {
    "torgi.gov.ru": {"torgi.gov.ru"},
    "torgi-russia.ru": {"xn----etbpba5admdlad.xn--p1ai"},
    "bidexpert.ru": {"bidexpert.ru"},
    "lot-online.ru": {"catalog.lot-online.ru", "arrested.lot-online.ru", "bankruptcy.lot-online.ru", "sales.lot-online.ru"},
    "m-ets.ru": {"meetings.m-ets.ru"},
}
_SHELL = re.compile(
    rb"""<(?:div|main|section|span|td|app-root)\b[^>]*(?:id=["'](?:root|app|__next|lot[-_]?(?:detail|price|date)s?)["']|"""
    rb"""data-(?:lot|price|auction|loading)[-\w]*=)[^>]*>\s*(?:loading[. ]*)?</|"""
    rb"""<a-form\b[^>]*GoodsViewCatalog|"""
    rb"""<app-root\b[^>]*>\s*</app-root>|<noscript[^>]*>[^<]{0,180}(?:javascript|js required)""", re.I)
_FIELDS = re.compile(r"(?:\d[\d \xa0.,]*\s*(?:₽|руб)|\d{2}[./-]\d{2}[./-]\d{4}|"
                     r"\d{4}-\d\d-\d\d|(?:лот|торги)\s*№\s*\d+)", re.I)
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="public-html")
_slots = threading.BoundedSemaphore(4)


def hosts(source: str) -> set[str]:
    from bankrotai.connectors.etp_sources import PROFILES

    if source in _EXCLUDED:
        return set()
    profile = next((p for p in PROFILES if p.source_id == source), None)
    if profile and (profile.blocked_reason or profile.status == "blocked"):
        return set()
    return set(profile.allowed_hosts if profile else ()) | _EXTRA.get(source, set())


def permitted(url: str, allowed: set[str]) -> bool:
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.netloc in allowed and not parts.fragment
            and not re.search(r"login|captcha|logout|signout|password|token=|oauth|challenge", url, re.I))


def _text(markup: str) -> str:
    soup = BeautifulSoup(markup, "lxml")
    for tag in soup.select("noscript,template,script,style"):
        tag.decompose()
    return " ".join(soup.stripped_strings)


def _save(source: str, url: str, markup: bytes) -> str:
    # Private worker-local spool. Never write request headers, cookies or URL parameters.
    digest = hashlib.sha256(markup).hexdigest()
    directory = Path(os.getenv("BANKROTAI_BROWSER_SPOOL", "/tmp/bankrotai-browser")) / source
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for old in sorted(directory.glob("*.html"), key=lambda f: f.stat().st_mtime, reverse=True)[19:]:
        old.unlink(missing_ok=True)
    key = hashlib.sha256(url.encode()).hexdigest()
    file = directory / f"{key}-{digest}.html"
    file.write_bytes(markup)
    return digest


def load(source: str, url: str, content: bytes, encoding: str | None = None) -> bytes | None:
    """Return UTF-8 DOM only on added sale information. A miss preserves original bytes."""
    if (not content or len(content) > MAX_BYTES or b"<script" not in content.lower()
            or not _SHELL.search(content) or not permitted(url, hosts(source))
            or is_verification_document(content)
            or re.search(rb"(?i)captcha|challenge-platform|cf-chl-|gorizontal-vertikal|type=['\"]password", content)):
        return None
    if not _slots.acquire(blocking=False):
        log.info("browser_reserve source=%s status=queue_full", source)
        return None
    try:
        job = _pool.submit(_process, source, url, content, encoding)
    except Exception:
        _slots.release()
        raise
    job.add_done_callback(lambda _: _slots.release())
    try:
        return job.result(timeout=32)
    except Exception as exc:
        job.cancel()
        log.warning("browser_reserve source=%s status=%s", source, type(exc).__name__)
        return None


def _process(source, url, content, encoding):
    from bankrotai.services.source_access_guard import require_source_access
    from bankrotai.services.browser_render import render

    require_source_access(source)
    html = content.decode(encoding or "utf-8", errors="replace")
    before = _text(html)
    if len(before) > 500 and len(_FIELDS.findall(before)) >= 3 and not re.search(
            rb"""(?i)(?:data-loading|id=["']lot[-_]?(?:price|date))""", content):
        return None
    markup = render(source, url, content, encoding)
    if not markup or len(markup) > MAX_BYTES or is_verification_document(markup):
        log.info("browser_reserve source=%s status=no_document", source)
        return None
    after = _text(markup.decode("utf-8"))
    if (not set(_FIELDS.findall(after)).difference(_FIELDS.findall(before))
            or any(value not in after for value in _FIELDS.findall(before))):
        log.info("browser_reserve source=%s status=no_gain", source)
        return None
    require_source_access(source)
    digest = _save(source, url, markup)
    log.info("browser_reserve source=%s status=rendered sha256=%s", source, digest)
    return markup


def response_hook(source, response, **kwargs):
    if (os.getenv('BANKROTAI_BROWSER_RESERVE', '1') == '0' or kwargs.get("stream") or response.status_code != 200 or response.request.method != "GET"
            or "text/html" not in response.headers.get("Content-Type", "").lower()
            or "Authorization" in response.request.headers or response.request.body
            or not permitted(response.url, hosts(source))):
        return response
    # A transport error belongs to the source retry policy. Reading this
    # inside the rendering exception guard could leave an exhausted socket.
    original = response.content
    try:
        enc = response.encoding
        if enc and enc.lower() == "iso-8859-1" and "charset" not in response.headers["Content-Type"].lower():
            enc = None
        rendered = load(source, response.url, original, enc)
        if rendered:
            response._content = rendered
            response.encoding = "utf-8"
            response.headers["Content-Type"] = "text/html; charset=utf-8"
            response.headers["Content-Length"] = str(len(rendered))
            response.headers.pop("Content-Encoding", None)
    except Exception as exc:
        log.warning("browser_reserve source=%s status=%s", source, type(exc).__name__)
    return response


def attach(connector, source):
    if not hosts(source) or os.getenv("BANKROTAI_BROWSER_RESERVE", "1") == "0":
        return
    for obj in (connector, getattr(connector, "client", None), getattr(connector, "pilot", None)):
        session = getattr(obj, "session", None)
        if isinstance(session, requests.Session) and not getattr(session, "_bankrot_browser_source", None):
            session.hooks["response"].append(partial(response_hook, source))
            setattr(session, "_bankrot_browser_source", source)
