"""Native GIS pagination metadata for the selected content envelope."""
from __future__ import annotations

from typing import Any, Callable


def extract_page_info(
    payload: Any,
    *,
    has_items: Callable[[dict[str, Any]], bool],
    error_type: type[RuntimeError],
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    info: dict[str, Any] = {}

    def merge(source: dict[str, Any]) -> None:
        for key in ("number", "size", "last", "first", "hasNext", "totalPages", "totalElements"):
            value = source.get(key)
            if value is None:
                continue
            if key in ("number", "size", "totalPages", "totalElements") and isinstance(value, str) and value.isdecimal():
                value = int(value)
            if key in info and (type(info[key]) is not type(value) or info[key] != value):
                raise error_type(f"GIS contradictory catalogue page metadata: {key}")
            info[key] = value

    # Follow the same recognized content envelope as _extract_items.
    # Native count/position proof can be inside data.content or data.page,
    # rather than next to the root response. Do not merge sibling branches
    # that did not supply the actual lot list.
    merge(payload)
    if isinstance(payload.get("page"), dict):
        merge(payload["page"])
    for key in ("content", "items", "data", "results", "lotCards", "lots", "records"):
        value = payload.get(key)
        if isinstance(value, list):
            break
        if isinstance(value, dict) and has_items(value):
            merge(extract_page_info(value, has_items=has_items, error_type=error_type))
            break
    return info

