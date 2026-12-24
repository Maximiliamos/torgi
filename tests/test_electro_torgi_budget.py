"""Offline boundary tests for the shared Electro request coordinator."""
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import Mock, patch

import asyncio
import pytest
import requests
from redis.exceptions import RedisError

from electro_torgi_fakes import offline_redis
from bankrotai.services import electro_torgi_request_budget as budget
from bankrotai.services.electro_torgi_access import (
    BROWSER_OBSERVATION, SOURCE, provider_response_failure,
)
from bankrotai.services.electro_torgi_verification import is_verification_document
from bankrotai.services.source_access_guard import SourceAccessBlocked
from bankrotai.services.source_resilience import classify_source_error
from bankrotai.connectors.etp_sources.electro_torgi import LISTING_URL, probe_public_catalogue
from bankrotai.connectors.etp_sources.common import SourceAccessError


def test_single_flight_and_spacing_shared_between_callers(offline_redis):
    with budget.electro_request_slot(lambda: None) as slot:
        assert offline_redis.get(budget.LEASE_KEY) == slot.token
        with pytest.raises(SourceAccessBlocked, match="lease busy"):
            with budget.electro_request_slot(lambda: None):
                pytest.fail("second request admitted")
    assert offline_redis.get(budget.LEASE_KEY) is None
    with budget.electro_request_slot(lambda: None):
        assert offline_redis.waits == [2.0]


def test_atomic_owner_release_after_expiry(offline_redis):
    with budget.electro_request_slot(lambda: None, gap_seconds=0) as old:
        offline_redis.advance(budget.LEASE_MS / 1000 + 1)
        with budget.electro_request_slot(lambda: None, gap_seconds=0) as new:
            old.release()
            assert offline_redis.get(budget.LEASE_KEY) == new.token
        assert offline_redis.get(budget.LEASE_KEY) is None


def test_cooldown_never_shortens_and_guard_rechecked(offline_redis):
    guard = Mock()
    with budget.electro_request_slot(guard) as slot:
        assert guard.call_count >= 3
        slot.note_refusal(7200)
        slot.note_refusal(10)
    assert offline_redis.pttl(budget.COOLDOWN_KEY) == 7_200_000
    with pytest.raises(SourceAccessBlocked, match="cooldown active"):
        with budget.electro_request_slot(guard):
            pytest.fail("cooling request admitted")
    assert offline_redis.get(budget.LEASE_KEY) is None


def test_durable_hold_rechecked_after_gap(offline_redis):
    with budget.electro_request_slot(lambda: None):
        pass
    def guard():
        if offline_redis.waits:
            raise SourceAccessBlocked("actual durable hold")
    with pytest.raises(SourceAccessBlocked, match="actual durable hold"):
        with budget.electro_request_slot(guard):
            pytest.fail("hold crossed")
    assert offline_redis.get(budget.LEASE_KEY) is None


def test_redis_failure_refuses_without_request_and_durable_guard_first(monkeypatch):
    redis = Mock(side_effect=RedisError("unavailable"))
    monkeypatch.setattr(budget, "_redis_client", redis)
    guard = Mock(side_effect=SourceAccessBlocked("DB unavailable"))
    with pytest.raises(SourceAccessBlocked, match="DB unavailable"):
        with budget.electro_request_slot(guard):
            pytest.fail("DB unavailable")
    redis.assert_not_called()
    with pytest.raises(SourceAccessBlocked, match="shared coordination unavailable"):
        with budget.electro_request_slot(lambda: None):
            pytest.fail("Redis unavailable")


def test_failed_cooldown_write_keeps_lease(offline_redis):
    with budget.electro_request_slot(lambda: None) as slot:
        original = offline_redis.eval
        def fail_cooldown(script, *args):
            if script == budget._COOLDOWN:
                raise RedisError()
            return original(script, *args)
        with patch.object(offline_redis, "eval", side_effect=fail_cooldown):
            slot.note_refusal(900)
        token = slot.token
    assert offline_redis.get(budget.LEASE_KEY) == token


@pytest.mark.parametrize("body", [
    "<html><title>Checking your browser...</title><body>Real-looking content</body></html>",
    "<html><div>\u041f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0430:</div></html>",
    "<html><h1>Verify that you are human</h1></html>",
    "<html><h1>Access denied</h1></html>",
    "<html><form action='/captcha'><input name='captcha'></form></html>",
])
def test_shared_detector_explicit_challenge(body):
    assert is_verification_document(body)
    assert is_verification_document(body.encode())


@pytest.mark.parametrize("body", [
    "<html><div>\u041f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u043a\u043e\u043d\u0442\u0440\u0430\u0433\u0435\u043d\u0442\u0430</div></html>",
    "<html><div>Help: checking your browser may be required.</div></html>",
    "<html><script>Checking your browser</script><div hidden>Checking your browser</div></html>",
    "<html><div>Lot description mentioning verify you are human as an example</div></html>",
    "<html><footer><input name='captcha'></footer><div>" + "real content " * 120 + "</div></html>",
    "<html><footer><input name='captcha'></footer><div>Short actual content</div></html>",
])
def test_shared_detector_does_not_match_unrelated_content(body):
    assert not is_verification_document(body)


def test_status_classification_and_durable_signal():
    for status in (200, 429):
        reason = provider_response_failure(status, "<title>Checking your browser</title>", "1800")
        error = classify_source_error(reason)
        assert error.category == "access_limited" and error.http_status == status
        assert error.retry_after_seconds == 1800 and not error.retryable
    reason = provider_response_failure(429, "Too Many Requests", "1800")
    error = classify_source_error(reason)
    assert error.category == "http_429" and error.retryable and error.retry_after_seconds == 1800


def _response(status, body, *, delay=None):
    value = requests.Response()
    value.url = LISTING_URL
    value.status_code = status
    value._content = body.encode()
    if delay is not None:
        value.headers["Retry-After"] = delay
    return value


def test_probe_and_http_collection_share_cooldown(monkeypatch, offline_redis):
    from bankrotai.connectors.etp_sources.electro_torgi_adapter import ElectroTorgiConnector
    monkeypatch.setattr("bankrotai.services.electro_torgi_access.require_probe_access", lambda: None)
    monkeypatch.setattr("bankrotai.services.source_access_guard.require_source_access", lambda _source: None)
    with patch("requests.get", return_value=_response(200, "<h1>Checking your browser</h1>")) as get:
        result = probe_public_catalogue()
    get.assert_called_once()
    assert result["classification"]["category"] == "access_limited"
    assert result["classification"]["http_status"] == 200
    assert offline_redis.pttl(budget.COOLDOWN_KEY) == 900_000

    class TestConnector(ElectroTorgiConnector):
        profile = replace(ElectroTorgiConnector.profile, status="candidate", blocked_reason=None)
    connector = TestConnector()
    with patch.object(connector.session, "get") as get:
        with pytest.raises(SourceAccessBlocked, match="cooldown active"):
            asyncio.run(connector.search({}))
        get.assert_not_called()


def test_http_detail_refusal_durable_marker_no_further_requests(monkeypatch, offline_redis):
    from bankrotai.connectors.etp_sources.electro_torgi_adapter import ElectroTorgiConnector
    from test_electro_torgi_catalogue import listing
    monkeypatch.setattr("bankrotai.services.source_access_guard.require_source_access", lambda _source: None)

    class TestConnector(ElectroTorgiConnector):
        profile = replace(ElectroTorgiConnector.profile, status="candidate", blocked_reason=None)
    connector = TestConnector()
    with patch.object(connector.session, "get", side_effect=[
        _response(200, listing()), _response(200, "<h1>Checking your browser</h1>"),
    ]) as get:
        with pytest.raises(SourceAccessError, match="HTTP 200 provider browser verification") as exc:
            asyncio.run(connector.search({}))
        assert classify_source_error(exc.value).category == "access_limited"
        assert get.call_count == 2
    assert offline_redis.pttl(budget.COOLDOWN_KEY) == 900_000

def test_cooldown_rechecked_if_it_appears_while_db_guard_runs(offline_redis):
    calls = 0
    def guard():
        nonlocal calls
        calls += 1
        if calls == 3:
            offline_redis.set(budget.COOLDOWN_KEY, "1", px=900_000)
    with pytest.raises(SourceAccessBlocked, match="cooldown active"):
        with budget.electro_request_slot(guard):
            pytest.fail("new cooldown crossed")
    assert offline_redis.get(budget.LEASE_KEY) is None


def test_probe_direct_durable_guard_refuses_without_redis_or_http(monkeypatch):
    guard = Mock(side_effect=SourceAccessBlocked("source_access_guard_unavailable"))
    redis = Mock()
    monkeypatch.setattr("bankrotai.services.electro_torgi_access.require_probe_access", guard)
    monkeypatch.setattr(budget, "_redis_client", redis)
    with patch("requests.get") as get:
        result = probe_public_catalogue()
    get.assert_not_called()
    redis.assert_not_called()
    assert result["classification"]["category"] == "access_guard_unavailable"


def test_challenge_heading_not_suppressed_by_valid_looking_catalogue():
    from test_electro_torgi_catalogue import listing
    assert is_verification_document("<h1>Checking your browser</h1>" + listing())

@pytest.mark.parametrize("configured", ["0", "-1", "nan", "31", "invalid"])
def test_invalid_operator_gap_fails_closed(monkeypatch, configured):
    monkeypatch.setenv(budget.GAP_ENV, configured)
    with pytest.raises(SourceAccessBlocked, match="invalid Electro minimum gap"):
        with budget.electro_request_slot(lambda: None):
            pytest.fail("invalid spacing admitted")


def test_stricter_configured_gap_is_shared(monkeypatch, offline_redis):
    monkeypatch.setenv(budget.GAP_ENV, "10")
    with budget.electro_request_slot(lambda: None):
        pass
    with budget.electro_request_slot(lambda: None):
        pass
    assert offline_redis.waits == [10.0]
