"""Supplement Fabrikant's capped search using its two public intake status filters."""
import re

from bankrotai.connectors.etp_sources.common import SourceSchemaError


def search_totals(content):
    # The rendered paginator belongs to the sale search, not procedure subpages.
    text = content.decode("utf-8").replace(chr(92) + '"', '"')
    totals = set(re.findall(
        r'"keys":\{"page":"page_number","limit":"page_limit"\},"defaultLimit":\d+,'
        r'"total":(\d+),"pages":(\d+)', text))
    if len(totals) != 1:
        return None
    total, pages = totals.pop()
    return int(total), int(pages)


def supplement_url(cursor: str, catalogue: str) -> tuple[str, str, int]:
    match = re.fullmatch(r"intake:([15]):([1-9]\d?)", cursor)
    if not match or int(match[2]) > 25:
        raise SourceSchemaError("fabrikant.ru: invalid intake cursor")
    status, page = match.groups()
    base = catalogue.replace("page_limit=10", "page_limit=40")
    return f"{base}&statuses%5B%5D={status}&page_number={page}", status, int(page)


def next_search(content: bytes, page: int, more: bool, status: str | None) -> str | None:
    totals = search_totals(content)
    if status is None:
        if page == 1 and more and totals and totals[0] > totals[1] * 10 and totals[1] == 100:
            return "intake:1:1"
        return str(page + 1) if more else None

    text = content.decode("utf-8").replace(chr(92) + '"', '"')
    if (not totals or f'"statuses":["{status}"]' not in text or '"section_ids":["6"]' not in text
            or '"page_limit":"40"' not in text):
        raise SourceSchemaError("fabrikant.ru: intake filter was not confirmed")
    total, pages = totals
    if (not 1 <= page <= pages <= 25 or more != (page < pages)
            or pages != min(25, (total + 39) // 40)):
        raise SourceSchemaError("fabrikant.ru: inconsistent intake page count")
    if more:
        return f"intake:{status}:{page + 1}"
    # The unfiltered walk always resumes. Its cap still prevents archival.
    return "intake:5:1" if status == "1" else "2"
