"""Read application clocks only from explicitly labelled catalogue columns."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import re

from bs4 import Tag


def catalogue_application_clocks(
    row: Tag, *, start_labels: frozenset[str], end_labels: frozenset[str],
    parse_clock: Callable[[str], datetime | None],
) -> tuple[datetime | None, datetime | None]:
    table = row.find_parent("table")
    if not isinstance(table, Tag):
        return None, None
    cells = row.find_all("td", recursive=False)
    if not cells or any(cell.get("colspan", "1") != "1" or cell.get("rowspan", "1") != "1" for cell in cells):
        return None, None
    candidates = []
    for header_row in table.select(":scope > tr, :scope > thead > tr, :scope > tbody > tr"):
        headers = header_row.find_all("th", recursive=False)
        if len(headers) != len(cells):
            continue
        if any(cell.get("colspan", "1") != "1" or cell.get("rowspan", "1") != "1" for cell in headers):
            continue
        labels = [re.sub(r"\s+", " ", th.get_text(" ", strip=True)).casefold().replace("ё", "е") for th in headers]
        start = [i for i, label in enumerate(labels) if label in start_labels]
        end = [i for i, label in enumerate(labels) if label in end_labels]
        if len(start) == len(end) == 1 and start != end:
            candidates.append((start[0], end[0]))
    if len(candidates) != 1:
        return None, None
    start_at, deadline = (parse_clock(cells[i].get_text(" ", strip=True)) for i in candidates[0])
    if start_at is not None and deadline is not None and start_at > deadline:
        return None, None
    return start_at, deadline
