"""Building receipt binding, excluding only validated stock ingestion clocks."""
from __future__ import annotations

import hashlib
import json
import re

# The stock ingestion_metadata() writes UTC datetime.isoformat() and uuid4.
# Both are optional for retained legacy/linked evidence. No nested key or other
# transport field is excluded, and malformed values invalidate the receipt.
INGESTION_VOLATILE_PATTERNS = {
    "ingestion_observed_at": r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{6})?[+]00:00",
    "ingestion_run_id": r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
}


def sqlite_source_raw_digest(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for key, pattern in INGESTION_VOLATILE_PATTERNS.items():
        if key not in data:
            continue
        field = data.pop(key)
        if not isinstance(field, str) or re.fullmatch(pattern, field) is None:
            return None
    canonical = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
