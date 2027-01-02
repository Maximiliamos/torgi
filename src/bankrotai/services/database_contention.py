"""Identify PostgreSQL lock contention without misclassifying database integrity."""
from __future__ import annotations


def is_database_lock_contention(error: BaseException | str | None) -> bool:
    # Stored source-run messages retain the driver's exact class but not SQLSTATE.
    if isinstance(error, str):
        return "psycopg.errors.locknotavailable" in error.casefold()
    current = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        state = getattr(current, "sqlstate", None)
        if state is not None:
            return state == "55P03"
        original = getattr(current, "orig", None)
        current = original if isinstance(original, BaseException) else (current.__cause__ or current.__context__)
    return False
