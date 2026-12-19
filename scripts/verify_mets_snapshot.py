"""Verify one user-saved exact M-ETS publication. No provider or database access."""
from __future__ import annotations

import argparse
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path

from bankrotai.connectors.registry.mets_public import (
    BASE, MAX_DETAIL_SCAN_BYTES, _read_bounded_detail_html, parse_mets_lot,
)
from bankrotai.services.mets_identity_aliases import mets_native_identity
from bankrotai.services.source_auction_facts import (
    AUCTION_DATE_FIELDS, auction_timing_kind, business_datetime_iso,
)


class _ExactSavedSKU(HTMLParser):
    """Where the original file declares this SKU, independently of any extracted view."""

    def __init__(self, expected: str) -> None:
        super().__init__(convert_charrefs=True)
        self.expected = expected
        self.noindex = 0
        self.containers: list[bool] = []
        self.count = self.primary = 0

    def handle_starttag(self, tag, attrs) -> None:
        values = dict(attrs)
        if tag == "noindex":
            self.noindex += 1
        if tag == "div":
            self.containers.append("lot-container" in (values.get("class") or "").split())
        if values.get("itemprop") == "sku" and values.get("content") == self.expected:
            self.count += 1
            if not self.noindex and any(self.containers):
                self.primary += 1

    def handle_startendtag(self, tag, attrs) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag) -> None:
        if tag == "noindex":
            self.noindex = max(0, self.noindex - 1)
        if tag == "div" and self.containers:
            self.containers.pop()


class _LocalBytes:
    headers = {"Content-Type": "text/html; charset=utf-8"}
    encoding = "utf-8-sig"

    def __init__(self, data: bytes) -> None:
        self.data = data

    def iter_content(self, chunk_size: int):
        for offset in range(0, len(self.data), chunk_size):
            yield self.data[offset:offset + chunk_size]

    def close(self) -> None:
        pass


def inspect_snapshot(data: bytes, expected_id: str) -> dict:
    native_id = mets_native_identity("m-ets.ru", expected_id)
    if not native_id:
        raise ValueError("Provide the exact M-ETS trade-lot ID from the saved card URL")
    if not 1 <= len(data) <= MAX_DETAIL_SCAN_BYTES:
        raise ValueError("Expected a nonempty public HTML snapshot no larger than the 32 MB scan limit")
    trade, number = native_id.split("-")
    sku = f"{trade}-МЭТС-{number}"
    locator = _ExactSavedSKU(sku)
    locator.feed(data.decode("utf-8-sig"))
    locator.close()
    if (locator.count, locator.primary) != (1, 1):
        raise ValueError("The saved HTML does not contain one unique exact M-ETS SKU in its lot panel")
    url = f"{BASE}/{native_id}"
    html = _read_bounded_detail_html(_LocalBytes(data), expected_sku=sku, prefer_procedure=True)
    parsed = parse_mets_lot(html, url)
    if (parsed.source_system, parsed.external_id) != ("m-ets.ru", native_id):
        raise ValueError("The saved HTML does not verify the exact requested M-ETS publication")
    clocks = {field: value for field in AUCTION_DATE_FIELDS
              if (value := business_datetime_iso(getattr(parsed, field))) is not None}
    kind = auction_timing_kind(parsed)
    return {
        "evidence_kind": "operator_saved_html",
        "source_system": parsed.source_system,
        "external_id": native_id,
        "source_url": url,
        "sha256": hashlib.sha256(data).hexdigest(),
        "freshness_verified": False,
        "timing_observation": "clock_observed" if clocks else "no_clock_extracted",
        "status_as_saved": parsed.auction_status if parsed.auction_status != "unknown" else None,
        "auction_type_as_saved": parsed.auction_type,
        "auction_at_not_applicable": (
            "auction_at" not in clocks and kind in {"public_offer", "minimum_price", "sealed_bids", "notice"}
        ),
        "clocks_as_saved": clocks,
        "database_writes": 0,
        "source_requests": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path, help="An explicitly saved public M-ETS lot page")
    parser.add_argument("--expected-id", required=True, help="The exact M-ETS trade-lot ID from its original URL")
    args = parser.parse_args()
    try:
        with args.html.open("rb") as file:
            data = file.read(MAX_DETAIL_SCAN_BYTES + 1)
        result = inspect_snapshot(data, args.expected_id)
    except (OSError, UnicodeError):
        parser.exit(2, "Cannot read a UTF-8 saved public M-ETS HTML file.\n")
    except ValueError as exc:
        # Never emit HTML, user-local paths, or any transport/session contents.
        parser.exit(2, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
