import re

CADASTRAL_RE = re.compile(r"(?<![\d:])\d{2}\s*:\s*\d{1,3}\s*:\s*\d{5,9}\s*:\s*\d{1,10}(?![\d:])")
def canonical_lot_id(value: object) -> int | None:
    """Accept positive provider ids, including canonical Laravel decimal strings."""
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value):
        return int(value)
    return None


def _pagination_int(value: object, *, minimum: int = 0) -> int | None:
    if type(value) is int:
        return value if value >= minimum else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        return int(value) if int(value) >= minimum else None
    return None


def checked_page_metadata(meta: dict, page: int, *, transport: str) -> dict:
    observed = _pagination_int(meta.get("current_page"), minimum=1)
    if observed != page:
        raise RuntimeError(
            f"Torgi Russia {transport} returned the wrong page; requested={page} observed={observed}"
        )
    total = _pagination_int(meta.get("total"))
    size = _pagination_int(meta.get("per_page"), minimum=1)
    last = _pagination_int(meta.get("last_page"), minimum=1)
    if last is None and meta.get("last_page") is None and total is not None and size is not None:
        last = max(1, (total + size - 1) // size)
    if last is None or last < page:
        raise RuntimeError(f"Torgi Russia {transport} pagination end is unverified; page={page}")
    if total is not None and size is not None and total > last * size:
        raise RuntimeError(f"Torgi Russia {transport} pagination contradicts total; page={page}")
    return {"has_more": page < last, "total_pages": last, "total": total, "per_page": size}


def structured_cadastres(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    result = [
        normalize_cadastral_number(item) for item in value
        if isinstance(item, str) and CADASTRAL_RE.fullmatch(item.strip())
    ]
    return list(dict.fromkeys(result))


def primary_cadastral_number(values: list[str]) -> str | None:
    unique = list(dict.fromkeys(values))
    return unique[0] if len(unique) == 1 else None


def normalize_cadastral_number(value: str) -> str:
    return re.sub(r"\s+", "", value or "")
