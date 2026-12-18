"""Verify one user-saved Torgi Russia detail file offline; never contacts the provider or writes auction data."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

from bankrotai.services.linked_timing import GIS
from bankrotai.torgi_russia import BASE_URL, TorgiRussiaClient

MAX_BYTES = 4 * 1024 * 1024


def inspect_snapshot(data: bytes, expected: str) -> dict:
    match = re.fullmatch(r"(?:torgi-russia:)?([1-9][0-9]{0,19})", expected)
    if not match:
        raise ValueError("Provide the exact numeric publication ID")
    if not 1 <= len(data) <= MAX_BYTES:
        raise ValueError("Expected a nonempty HTML snapshot no larger than 4 MiB")
    lot_id = match[1]
    url = f"{BASE_URL}/lot/{lot_id}"
    detail = TorgiRussiaClient.parse_lot_page(data.decode("utf-8-sig"), url)
    if detail.detail_identity_verified is not True or detail.detail_external_id != f"torgi-russia:{lot_id}":
        raise ValueError("The saved HTML does not verify the exact requested publication")
    clocks = {}
    for field in ("application_start_at", "application_deadline", "auction_at"):
        value = getattr(detail, field)
        if value is not None and field not in detail.date_conflicts:
            clocks[field] = value.isoformat()
    gis = GIS.fullmatch(str(detail.gis_torgi_url or ""))
    return {
        "evidence_kind": "operator_saved_html",
        "source_system": "torgi-russia.ru",
        "external_id": detail.detail_external_id,
        "source_url": url,
        "sha256": hashlib.sha256(data).hexdigest(),
        "freshness_verified": False,
        "status_as_saved": detail.auction_status if detail.auction_status not in (None, "unknown") else None,
        "clocks_as_saved": clocks,
        "date_conflicts": sorted(detail.date_conflicts),
        "primary_gis_url": gis[0] if gis else None,
        "primary_gis_id": "_".join(gis.groups()) if gis else None,
        "database_writes": 0,
        "source_requests": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path, help="An explicitly saved public lot detail page")
    parser.add_argument("--expected-id", required=True, help="The exact lot number from the original URL")
    args = parser.parse_args()
    try:
        with args.html.open("rb") as file:
            data = file.read(MAX_BYTES + 1)
        result = inspect_snapshot(data, args.expected_id)
    except (OSError, ValueError, RuntimeError) as exc:
        # The scoped parser's errors are constant strings, not publisher or HTML text.
        if isinstance(exc, (OSError, UnicodeError)):
            parser.exit(2, "Cannot read a UTF-8 saved HTML file.\n")
        parser.exit(2, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
