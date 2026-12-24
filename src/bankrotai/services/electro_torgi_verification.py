"""Shared conservative recognition of actual Electro provider interstitials."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

# Use a stand-alone heading or short visible message, not a match in arbitrary
# lot descriptions, scripts, hidden content or a footer containing help text.
_VERIFY = re.compile(
    r"^(?:\u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430\s+\u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0430"
    r"|checking\s+(?:your\s+)?browser"
    r"|verify\s+(?:that\s+)?you\s+are\s+human"
    r"|\u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u0435\s*,?\s*\u0447\u0442\u043e\s+\u0432\u044b\s+\u0447\u0435\u043b\u043e\u0432\u0435\u043a)"
    r"[\s:!.\u2026]*$", re.I,
)
_DENIED = re.compile(r"^(?:access\s+denied|\u0434\u043e\u0441\u0442\u0443\u043f\s+\u043e\u0433\u0440\u0430\u043d\u0438\u0447\u0435\u043d)[\s:!.\u2026]*$", re.I)
_SELECTORS = (
    "input[name=captcha]", "iframe[title*=CAPTCHA i]", "form[action*=captcha i]", "[data-captcha]",
)


def is_verification_document(content: bytes | str) -> bool:
    soup = BeautifulSoup(content, "html.parser")
    for node in list(soup.select("script, style, noscript, template, [hidden], [aria-hidden=true]")):
        if node.parent is not None:
            node.decompose()
    for node in list(soup.select("[style]")):
        if node.parent is not None and re.search(
            r"(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", node.get("style", ""), re.I
        ):
            node.decompose()
    headings = [node.get_text(" ", strip=True) for node in soup.select("title, h1, h2, h3")
                if node.find_parent(["footer", "nav"]) is None]
    if any(_VERIFY.fullmatch(text) or _DENIED.fullmatch(text) for text in headings):
        return True
    # The observed 429 body has a short explicit stand-alone browser message;
    # cap the non-heading match to prevent quoted text in a normal listing.
    words = soup.get_text(" ", strip=True)
    if len(words) <= 1000 and (_VERIFY.fullmatch(words) or _DENIED.fullmatch(words)):
        return True
    # A short dedicated non-heading notice may include accompanying instructions.
    if len(words) <= 1000 and any(
        _VERIFY.fullmatch(node.get_text(" ", strip=True))
        for node in soup.select("div, p, strong") if node.find_parent(["footer", "nav"]) is None
    ):
        return True
    # A CAPTCHA control on a genuine catalogue's sign-in/footer is not itself
    # proof of a page-level interstitial. Stand-alone short pages are stronger.
    return len(words) <= 1000 and any(
        node.find_parent(["footer", "nav"]) is None
        for selector in _SELECTORS for node in soup.select(selector)
    )
