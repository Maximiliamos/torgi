"""Deterministic shared Redis stand-in; never connect to configured Redis."""
from __future__ import annotations

from types import SimpleNamespace
from threading import RLock

import pytest

from bankrotai.services import electro_torgi_request_budget as budget


class FakeRedis:
    def __init__(self):
        self.now = 100.0
        self.values = {}
        self.lock = RLock()
        self.waits = []

    def advance(self, seconds):
        self.waits.append(seconds)
        self.now += seconds

    def _value(self, key):
        value = self.values.get(key)
        if value is not None and value[1] is not None and self.now >= value[1] - 1e-8:
            del self.values[key]
            return None
        return value

    def set(self, key, value, *, nx=False, px=None):
        with self.lock:
            if nx and self._value(key) is not None:
                return False
            self.values[key] = (value, self.now + px / 1000 if px is not None else None)
            return True

    def get(self, key):
        value = self._value(key)
        return value[0] if value else None

    def pttl(self, key):
        value = self._value(key)
        if value is None:
            return -2
        if value[1] is None:
            return -1
        return round((value[1] - self.now) * 1000)

    def eval(self, script, nkeys, *args):
        keys = args[:nkeys]
        argv = args[nkeys:]
        with self.lock:
            if script == budget._RESERVE:
                lease, cool, gap = keys
                token = argv[0]
                if self.get(lease) != token:
                    return [-3, 0]
                cooldown = self.pttl(cool)
                if cooldown != -2:
                    return [-2, cooldown]
                wait = self.pttl(gap)
                if wait == -1:
                    return [-3, 0]
                if wait > 0:
                    return [0, wait]
                return [1, 0]
            if script == budget._VALIDATE:
                lease, cool, gap = keys
                token, lease_ms, gap_ms = argv
                if self.get(lease) != token:
                    return -3
                if self.pttl(cool) != -2:
                    return -2
                self.set(lease, token, px=lease_ms)
                if gap_ms > 0:
                    self.set(gap, "1", px=gap_ms)
                return 1
            if script == budget._RELEASE:
                if self.get(keys[0]) != argv[0]:
                    return 0
                del self.values[keys[0]]
                return 1
            if script == budget._COOLDOWN:
                current = self.pttl(keys[0])
                if current == -1:
                    return 0
                if current < argv[0]:
                    self.set(keys[0], "1", px=argv[0])
                return 1
            if script.startswith('return redis.call("GET", KEYS[1])'):
                return int(self.get(keys[0]) == argv[0])
            raise AssertionError("Unexpected Redis script")


@pytest.fixture(autouse=True)
def offline_redis(monkeypatch):
    client = FakeRedis()
    monkeypatch.setattr(budget, "_redis_client", lambda _url: client)
    monkeypatch.setattr(budget, "time", SimpleNamespace(monotonic=lambda: client.now, sleep=client.advance))
    return client
