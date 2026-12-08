"""Fail-closed dynamic source access checks for read-only diagnostics and probes."""
from __future__ import annotations

from collections.abc import Callable


class SourceAccessBlocked(RuntimeError):
    """A provider request was refused by a manual pause, circuit or access gate."""

    def __init__(self, reason: str):
        self.reason = str(reason or "source_access_gate_blocked")[:160]
        super().__init__(self.reason)


def source_access_block_reason(source: str) -> str | None:
    """Return the production source gate reason; fail closed if the gate is unavailable."""
    try:
        from bankrotai.db import SessionLocal
        from bankrotai.services.map_auction_dates import source_access_error

        with SessionLocal() as session:
            reason = source_access_error(session, source)
        return str(reason)[:160] if reason else None
    except Exception:
        return "source_access_guard_unavailable"


def require_source_access(
    source: str,
    access_guard: Callable[[str], str | None] | None = None,
) -> None:
    guard = access_guard or source_access_block_reason
    reason = guard(source)
    if reason:
        raise SourceAccessBlocked(str(reason))
