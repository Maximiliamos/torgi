"""Conservative public browser policy; not evidence of operator authorization."""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

from bankrotai.services.source_access_guard import SourceAccessBlocked

HOST = "bankrotstvo.electro-torgi.ru"
ROBOTS_URL = f"https://{HOST}/robots.txt"
CONTACT_ENV = "ELECTRO_TORGI_PROJECT_CONTACT"
PRODUCT = "BankrotAI"
CONTACT = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}")


def identified_user_agent() -> str:
    contact = os.environ.get(CONTACT_ENV, "").strip()
    if not CONTACT.fullmatch(contact) or len(contact) > 160:
        raise SourceAccessBlocked("source_access_guard_unavailable: verified Electro project contact required")
    # Identify the crawler, never impersonate a human browser.
    return f"{PRODUCT}/1.0 (+mailto:{contact})"


class RobotsPolicy:
    """Fail closed on ambiguity, honor all Disallow rules conservatively.

    Allow does not override our stricter Disallow check. Percent-encoded or
    non-ASCII directives and unfamiliar rate directives require human review.
    """
    def __init__(self, content: bytes, *, gap_seconds: float = 10.0):
        self._blocked: list[re.Pattern] = []
        try:
            if len(content) > 512_000:
                raise ValueError()
            value = content.decode("utf-8-sig")
            if not value.isascii() or "<html" in value.casefold() or "\x00" in value:
                raise ValueError()
            groups = 0
            active = False
            has_directive = False
            for line in value.splitlines():
                line = line.partition("#")[0].strip()
                if not line:
                    continue
                key, sep, rule = line.partition(":")
                if not sep:
                    raise ValueError()
                key, rule = key.strip().casefold(), rule.strip()
                if key == "sitemap":
                    continue
                if key == "user-agent":
                    if not rule or not re.fullmatch(r"[A-Za-z0-9_*.-]+", rule):
                        raise ValueError()
                    if has_directive:
                        active = False
                        has_directive = False
                    groups += 1
                    # A product token may appear as a substring. '*' always applies.
                    active = active or rule == "*" or rule.casefold() in PRODUCT.casefold()
                    continue
                if not groups:
                    raise ValueError()
                has_directive = True
                if key in {"allow", "disallow"}:
                    if not rule:
                        continue
                    if not rule.startswith("/") or "%" in rule or "$" in rule[:-1]:
                        raise ValueError()
                    if active and key == "disallow":
                        anchored = rule.endswith("$")
                        pattern = re.escape(rule[:-1] if anchored else rule).replace(r"\*", ".*")
                        self._blocked.append(re.compile("^" + pattern + ("$" if anchored else "")))
                elif key == "crawl-delay":
                    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", rule) or (active and float(rule) > gap_seconds):
                        raise ValueError()
                else:
                    # Unknown rate or policy semantics: require review instead of guessing.
                    raise ValueError()
            if not groups:
                raise ValueError()
        except (ValueError, UnicodeError, OverflowError):
            raise SourceAccessBlocked("source_access_guard_unavailable: Electro robots policy unclear") from None

    def require(self, url: str) -> None:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != HOST or parsed.fragment:
            raise SourceAccessBlocked("source_access_guard_unavailable: Electro robots policy denied non-public origin")
        path = parsed.path + ("?" + parsed.query if parsed.query else "")
        # Native listing query may be URL-encoded; check both literal and decoded
        # variants to over-block, not to evade an encoded disallow.
        from urllib.parse import unquote
        if any(pattern.search(candidate) for candidate in (path, unquote(path)) for pattern in self._blocked):
            raise SourceAccessBlocked("source_access_guard_unavailable: Electro robots policy denied public path")

