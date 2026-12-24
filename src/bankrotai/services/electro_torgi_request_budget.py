"""Cross-process request coordination for the Electro public host.

This is not access permission. The caller must supply the durable DB guard;
each reservation checks it before Redis and immediately before the request.
"""
from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache
from uuid import uuid4

from redis import Redis
from redis.exceptions import RedisError

from bankrotai.core import get_settings
from bankrotai.services.source_access_guard import SourceAccessBlocked
from bankrotai.services import electro_torgi_durable_quota as durable

_PREFIX = "bankrotai:electro-torgi:public:v1"
LEASE_KEY = _PREFIX + ":lease"
COOLDOWN_KEY = _PREFIX + ":cooldown"
GAP_KEY = _PREFIX + ":gap"
LEASE_MS = 90_000
MIN_GAP_SECONDS = 10.0
DEFAULT_COOLDOWN_SECONDS = 900
GAP_ENV = "ELECTRO_TORGI_MIN_GAP_SECONDS"
# Check token, cooldown and gap atomically; renew the bounded lease immediately
# before the request. A persistent cooldown/gap is invalid and fails closed.
_RESERVE = """
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {-3, 0} end
local cool = redis.call("PTTL", KEYS[2])
if cool ~= -2 then return {-2, cool} end
local gap = redis.call("PTTL", KEYS[3])
if gap == -1 then return {-3, 0} end
if gap > 0 then return {0, gap} end
return {1, 0}
"""
_VALIDATE = """
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return -3 end
if redis.call("PTTL", KEYS[2]) ~= -2 then return -2 end
redis.call("PEXPIRE", KEYS[1], ARGV[2])
if tonumber(ARGV[3]) > 0 then redis.call("SET", KEYS[3], "1", "PX", ARGV[3]) end
return 1
"""
_RELEASE = """
if redis.call("GET", KEYS[1]) == ARGV[1] then return redis.call("DEL", KEYS[1]) end
return 0
"""
_COOLDOWN = """
local current = redis.call("PTTL", KEYS[1])
if current == -1 then return 0 end
if current < tonumber(ARGV[1]) then
  redis.call("SET", KEYS[1], "1", "PX", ARGV[1])
end
return 1
"""


@lru_cache(maxsize=2)
def _redis_client(url: str) -> Redis:
    return Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)


class RequestSlot:
    def __init__(self, client: Redis, token: str):
        self.client = client
        self.token = token
        self.release_allowed = True
        self.durable_reserved = False
        self.durable_finished = False

    def note_refusal(self, retry_after: int | None = None) -> None:
        # Never shorten a provider deadline, including an already-active hold.
        delay = max(DEFAULT_COOLDOWN_SECONDS, retry_after or 0)
        if self.durable_reserved:
            try:
                durable.finish_request(self.token, refused=True, retry_after=retry_after)
                self.durable_finished = True
            except SourceAccessBlocked:
                # An unresolved durable owner blocks every future attempt.
                self.release_allowed = False
        try:
            self.client.eval(_COOLDOWN, 1, COOLDOWN_KEY, delay * 1000)
        except RedisError:
            # Preserve the actual provider error for durable recording; retain
            # this lease until TTL rather than releasing into a failed cooldown.
            self.release_allowed = False

    def release(self) -> None:
        if self.release_allowed:
            try:
                self.client.eval(_RELEASE, 1, LEASE_KEY, self.token)
            except RedisError:
                # The bounded token expires. No owner-unsafe DEL or fallback.
                pass


def shared_gap_seconds() -> float:
    """An operator may configure a stricter, never lower, authorized spacing."""
    try:
        value = float(os.environ.get(GAP_ENV, str(MIN_GAP_SECONDS)))
    except (ValueError, TypeError):
        value = -1.0
    if not math.isfinite(value) or not MIN_GAP_SECONDS <= value <= 30:
        raise SourceAccessBlocked("source_access_guard_unavailable: invalid Electro minimum gap")
    return value


@contextmanager
def electro_request_slot(
    access_check: Callable[[], None], *, gap_seconds: float | None = None,
    deadline: float | None = None, approval_epoch: float | None = None,
) -> Iterator[RequestSlot]:
    if gap_seconds is None:
        gap_seconds = shared_gap_seconds()
    if not math.isfinite(gap_seconds) or not 0 <= gap_seconds <= 30:
        raise ValueError("Invalid Electro request interval")
    access_check()
    until = min(deadline, time.monotonic() + 30) if deadline is not None else time.monotonic() + 30
    try:
        client = _redis_client(get_settings().redis_url)
        token = uuid4().hex
        if not client.set(LEASE_KEY, token, nx=True, px=LEASE_MS):
            raise SourceAccessBlocked("retry cooldown: Electro request lease busy")
    except (RedisError, TypeError, ValueError):
        raise SourceAccessBlocked("source_access_guard_unavailable: Electro shared coordination unavailable") from None
    slot = RequestSlot(client, token)
    try:
        while True:
            # Durable provider hold remains authoritative after waiting for
            # another worker's minimum spacing. Recovery probes use their
            # existing scoped guard which admits a due half-open probe only.
            if time.monotonic() >= until:
                raise SourceAccessBlocked("retry cooldown: Electro request budget expired")
            access_check()
            try:
                result, wait_ms = client.eval(
                    _RESERVE, 3, LEASE_KEY, COOLDOWN_KEY, GAP_KEY, token,
                )
            except RedisError:
                raise SourceAccessBlocked("source_access_guard_unavailable: Electro shared coordination unavailable") from None
            if result == 1:
                access_check()
                # A DB read may run slowly; validate ownership/cooldown and
                # reserve the start gap immediately before the request.
                try:
                    validated = client.eval(
                        _VALIDATE, 3, LEASE_KEY, COOLDOWN_KEY, GAP_KEY,
                        token, LEASE_MS, math.ceil(gap_seconds * 1000),
                    )
                except RedisError:
                    raise SourceAccessBlocked("source_access_guard_unavailable: Electro shared coordination unavailable") from None
                if validated == -2:
                    raise SourceAccessBlocked("retry cooldown: Electro provider cooldown active")
                if validated != 1 or time.monotonic() >= until:
                    raise SourceAccessBlocked("retry cooldown: Electro request lease expired")
                break
            if result == -2:
                raise SourceAccessBlocked("retry cooldown: Electro provider cooldown active")
            if result != 0:
                raise SourceAccessBlocked("source_access_guard_unavailable: Electro request lease invalid")
            wait = max(0.001, wait_ms / 1000)
            if time.monotonic() + wait >= until:
                raise SourceAccessBlocked("retry cooldown: Electro request budget expired")
            time.sleep(wait)
        if approval_epoch is not None:
            durable.reserve_request(token, approval_epoch, deadline=until, access_check=access_check, gap_seconds=gap_seconds)
            slot.durable_reserved = True
            # Recheck source guard, Redis ownership and cooldown after DB reservation.
            # If anything fails, no network and the durable owner remains blocked.
            access_check()
            try:
                validated = client.eval(
                    _VALIDATE, 3, LEASE_KEY, COOLDOWN_KEY, GAP_KEY,
                    token, LEASE_MS, math.ceil(gap_seconds * 1000),
                )
            except RedisError:
                raise SourceAccessBlocked("source_access_guard_unavailable: Electro shared coordination unavailable") from None
            if validated != 1 or time.monotonic() >= until:
                raise SourceAccessBlocked("retry cooldown: Electro request lease expired")
        yield slot
        if slot.durable_reserved and not slot.durable_finished:
            durable.finish_request(token)
            slot.durable_finished = True
    finally:
        if slot.durable_reserved and not slot.durable_finished:
            # Unknown completion cannot automatically release the durable owner.
            slot.release_allowed = False
        slot.release()
