"""Persistent Electro request reservations. Missing/damaged state is a hard stop.

Count every attempted document (including robots) before I/O, even if it fails.
An unresolved owner token survives Redis loss and process crashes; only an
owner-confirmed finished request releases it. No automatic reset of state.
"""
from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update

from bankrotai.db import AppSetting, session_scope
from bankrotai.services.source_access_guard import SourceAccessBlocked

STATE_KEY = "electro_torgi_provider_quota_v1"
INITIAL_STATE = '{"active":null,"attempts":[],"refused_at":null,"retry_until":null}'
GAP_SECONDS = 10
HOUR_LIMIT = 30
DAY_LIMIT = 200


class _Spacing(SourceAccessBlocked):
    def __init__(self, seconds: float):
        self.seconds = seconds
        super().__init__('retry cooldown: Electro durable minimum spacing')


def _epoch_now() -> float:
    return datetime.now(timezone.utc).timestamp()


def _number(value: Any) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _state(raw: str | None, now: float) -> dict:
    try:
        data = json.loads(raw or "")
        if set(data) != {"active", "attempts", "refused_at", "retry_until"}:
            raise ValueError()
        attempts = data["attempts"]
        if not isinstance(attempts, list) or len(attempts) > DAY_LIMIT:
            raise ValueError()
        if not all(_number(t) and t <= now for t in attempts) or attempts != sorted(attempts):
            raise ValueError()
        for key in ("refused_at", "retry_until"):
            value = data[key]
            if value is not None and not _number(value):
                raise ValueError()
        if data["refused_at"] is not None and data["refused_at"] > now:
            raise ValueError()
        if data["active"] is not None and (
            not isinstance(data["active"], str) or not data["active"] or not attempts
        ):
            raise ValueError()
        return data
    except (ValueError, TypeError, KeyError, OverflowError):
        raise SourceAccessBlocked("source_access_guard_unavailable: Electro durable quota invalid") from None


def _mutate(token: str, *, reserve: bool, approval_epoch: float | None = None,
            refused: bool = False, retry_after: int | None = None, gap_seconds: float = GAP_SECONDS) -> None:
    try:
        with session_scope() as session:
            row = session.execute(
                select(AppSetting.id, AppSetting.value).where(AppSetting.key == STATE_KEY).with_for_update()
            ).one_or_none()
            if row is None:
                raise SourceAccessBlocked("source_access_guard_unavailable: Electro durable quota missing")
            now = _epoch_now()
            old = row.value
            state = _state(old, now)
            if reserve:
                if state["active"] is not None:
                    raise SourceAccessBlocked("retry cooldown: Electro unresolved request ownership; review required")
                refused_at = state["refused_at"]
                if refused_at is not None and (approval_epoch is None or approval_epoch <= refused_at):
                    raise SourceAccessBlocked("Electro provider refused access; renewed operator approval required")
                if state["retry_until"] is not None and now < state["retry_until"]:
                    raise SourceAccessBlocked("retry cooldown: Electro durable provider timeout")
                attempts = [t for t in state["attempts"] if t >= now - 86400]
                if len(attempts) >= DAY_LIMIT or sum(t >= now - 3600 for t in attempts) >= HOUR_LIMIT:
                    raise SourceAccessBlocked("retry cooldown: Electro durable provider page quota reached")
                if attempts and now - attempts[-1] < max(GAP_SECONDS, gap_seconds):
                    raise _Spacing(max(GAP_SECONDS, gap_seconds) - (now - attempts[-1]))
                state["attempts"] = attempts + [now]
                state["active"] = token
            else:
                if state["active"] != token:
                    raise SourceAccessBlocked("source_access_guard_unavailable: Electro durable request ownership changed")
                state["active"] = None
                # Shift the last timestamp to completion (only stricter than start).
                state["attempts"][-1] = now
                if refused:
                    state["refused_at"] = now
                    state["retry_until"] = max(state["retry_until"] or 0, now + max(900, retry_after or 0))
            result = session.execute(
                update(AppSetting).where(AppSetting.id == row.id, AppSetting.value == old)
                .values(value=json.dumps(state, separators=(",", ":"), sort_keys=True))
            )
            if result.rowcount != 1:
                raise SourceAccessBlocked("source_access_guard_unavailable: Electro durable quota changed")
    except SourceAccessBlocked:
        raise
    except Exception:
        raise SourceAccessBlocked("source_access_guard_unavailable: Electro durable quota unavailable") from None


def reserve_request(token: str, approval_epoch: float, *, deadline: float,
                    access_check: Callable[[], None], gap_seconds: float = GAP_SECONDS) -> None:
    while True:
        access_check()
        if time.monotonic() >= deadline:
            raise SourceAccessBlocked("retry cooldown: Electro durable request deadline")
        try:
            _mutate(token, reserve=True, approval_epoch=approval_epoch, gap_seconds=gap_seconds)
            return
        except _Spacing as wait:
            if time.monotonic() + wait.seconds >= deadline:
                raise SourceAccessBlocked("retry cooldown: Electro durable request deadline") from None
            time.sleep(max(0.001, wait.seconds))



def finish_request(token: str, *, refused: bool = False, retry_after: int | None = None) -> None:
    _mutate(token, reserve=False, refused=refused, retry_after=retry_after)

