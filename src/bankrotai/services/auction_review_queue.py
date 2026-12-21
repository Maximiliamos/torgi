"""Fair scheduling for exact publication reviews."""
from collections import deque
from datetime import datetime


def interleave_reviews(ordinary: list[int], priority: list[tuple[datetime, int, int]]) -> list[int]:
    """Reserve every fourth slot for suspicious cards without starving ordinary gaps."""
    if not priority:
        return ordinary
    reviews = deque(entry[-1] for entry in sorted(priority))
    special = set(reviews)
    regular = deque(row_id for row_id in ordinary if row_id not in special)
    result: list[int] = []
    while reviews or regular:
        if reviews:
            result.append(reviews.popleft())
        for _ in range(min(3, len(regular))):
            result.append(regular.popleft())
    return result
