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

def interleave_form_reviews(ordinary: list[int], forms: list[tuple[datetime, int]]) -> list[int]:
    """Promote at most six form-only reviews, after the existing eight-card lanes."""
    selected = [entry[1] for entry in sorted(forms)[:6]]
    if not selected:
        return ordinary
    selected_ids = set(selected)
    regular = [row_id for row_id in ordinary if row_id not in selected_ids]
    output: list[int] = []
    pending = deque(selected)
    for row_id in regular:
        output.append(row_id)
        if len(output) % 9 == 8 and pending:
            output.append(pending.popleft())
    output.extend(pending)
    return output

def consider_form_review(priority, item, source, current, checked, exact_receipt, receipt, max_age):
    """Keep the six oldest active, due, unresolved form-only cards per source."""
    from bisect import insort
    from datetime import timezone
    from bankrotai.services.publication_fields import PAUSED
    from bankrotai.services.trade_form import trade_form_payload

    if (source in PAUSED or getattr(item, "is_active", False) is not True
            or (checked is not None and current - checked < max_age)
            or (exact_receipt and receipt.get("outcome") in {
                "source_access_error", "publication_unavailable", "schema_mismatch"
            })):
        return
    if trade_form_payload(item, include_auction_end=False)["trade_type_verified"]:
        return
    insort(priority, (checked or datetime.min.replace(tzinfo=timezone.utc), item.id))
    if len(priority) > 6:
        priority.pop()
