from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import patch

import pytest
import requests
from electro_torgi_fakes import offline_redis
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from bankrotai.db import Base, SourceHealthState, utc_now
from bankrotai.connectors.etp_sources.electro_torgi import LISTING_URL, probe_public_catalogue
from bankrotai.services.electro_torgi_access import (
    APPROVAL_ENV, BROWSER_OBSERVATION, HOLD, HOLD_KEY, SOURCE, check_429, retry_after_seconds,
)
from bankrotai.services.source_resilience import (
    classify_source_error, probe_source_endpoint, record_source_outcome, record_source_probe,
    source_circuit_blocks, source_global_network_state, source_resilience_status,
    source_retry_decision, sources_due_for_probe,
)


@pytest.fixture()
def factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def response(body: str, delay: str | None = None) -> requests.Response:
    value = requests.Response()
    value.status_code = 429
    value.url = LISTING_URL
    value._content = body.encode()
    if delay is not None:
        value.headers["Retry-After"] = delay
    return value


def test_retry_after_formats_and_invalid_values():
    now = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    assert retry_after_seconds("7200", now=now) == 7200
    assert retry_after_seconds(format_datetime(now + timedelta(hours=2), usegmt=True), now=now) == 7200
    assert retry_after_seconds("0", now=now) == 0
    assert retry_after_seconds("-1", now=now) is None
    assert retry_after_seconds("12.5", now=now) is None
    assert retry_after_seconds(None, now=now) is None
    assert retry_after_seconds("not a date", now=now) is None


@pytest.mark.parametrize("delay", [None, "7200"])
def test_probe_plain_429_is_one_request_and_rate_limit(delay, monkeypatch, offline_redis):
    monkeypatch.setattr("bankrotai.services.electro_torgi_access.require_probe_access", lambda: None)
    from test_electro_torgi_browser import configure_browser_test, mock_browser
    configure_browser_test(monkeypatch, offline_redis)
    with mock_browser({LISTING_URL: (429, "<html>Too Many Requests</html>", {"retry-after": delay} if delay else {})}) as (page, _, _, _):
        result = probe_public_catalogue()
    assert page.calls == [LISTING_URL] and len(page.robots_calls) == 1
    classification = classify_source_error(str(result["error"]))
    assert result["success"] is False
    assert classification.category == "http_429"
    assert classification.retryable and classification.operational
    assert classification.retry_after_seconds == (7200 if delay else None)


def test_browser_verification_is_access_refusal_not_rate_limit():
    with pytest.raises(requests.HTTPError) as error:
        check_429(response("<html><div>Проверка браузера…</div><script>do_not_record()</script></html>", "1800"))
    value = classify_source_error(error.value)
    assert value.category == "access_limited" and value.http_status == 429
    assert not value.operational and not value.retryable
    assert value.retry_after_seconds == 1800
    assert "do_not_record" not in str(error.value)
    assert BROWSER_OBSERVATION in str(error.value)


@pytest.mark.parametrize("seconds", [None, 7200])
def test_probe_429_cooldown_does_not_shorten_requested_delay(factory, seconds):
    now = utc_now().replace(tzinfo=None)
    error = f"{SOURCE}: HTTP 429 from public GET" + (f"; Retry-After: {seconds}" if seconds else "")
    with factory() as session:
        state = record_source_probe(session, SOURCE, success=False, error=error)
        assert state["circuit_state"] == "open"
        expected = timedelta(seconds=seconds or 900)
        assert state["next_retry_at"] >= now + expected
        assert SOURCE not in sources_due_for_probe(session, now=now + timedelta(seconds=60))
        assert SOURCE in sources_due_for_probe(session, now=state["next_retry_at"] + timedelta(seconds=1))


def test_ingestion_429_open_circuit_preserves_provider_delay(factory):
    with factory() as session:
        for _ in range(3):
            state = record_source_outcome(session, SOURCE, success=False, error="HTTP 429; Retry-After: 7200")
        assert state["circuit_state"] == "open"
        assert state["next_retry_at"] >= utc_now().replace(tzinfo=None) + timedelta(seconds=7199)


def test_verification_persists_hold_and_never_opens_global_circuit(factory, monkeypatch):
    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    with factory() as session:
        state = record_source_probe(session, SOURCE, success=False, error=BROWSER_OBSERVATION + "; Retry-After: 1800")
        assert state["provider_access_hold"] is True
        assert state["last_error_category"] == "access_limited"
        assert not state["retryable"] and not state["operational_failure"]
        assert source_circuit_blocks(session, SOURCE)
        assert not source_retry_decision(session, SOURCE)["schedule"]
        assert SOURCE not in sources_due_for_probe(session, now=utc_now() + timedelta(days=1))
        assert not source_global_network_state(session)["circuit_open"]
        row = session.scalar(select(SourceHealthState).where(SourceHealthState.source_system == SOURCE))
        old_updated = row.updated_at
        old_probe = state["last_probe_at"]
        # A stale success cannot release the recorded provider restriction.
        record_source_outcome(session, SOURCE, success=True, items_seen=1)
        record_source_probe(session, SOURCE, success=True)
        assert row.updated_at == old_updated
        assert source_resilience_status(session, SOURCE)["last_probe_at"] == old_probe
        assert row.metadata_json[HOLD_KEY]
        assert row.status != "healthy"


def test_recovery_requires_approval_and_waits_for_stated_delay(factory, monkeypatch):
    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    with factory() as session:
        state = record_source_probe(session, SOURCE, success=False, error=BROWSER_OBSERVATION + "; Retry-After: 1800")
        after = state["next_retry_at"] + timedelta(seconds=1)
        assert SOURCE not in sources_due_for_probe(session, now=after)
        monkeypatch.setenv(APPROVAL_ENV, (state["last_probe_at"] - timedelta(seconds=1)).isoformat() + "Z")
        assert SOURCE in sources_due_for_probe(session, now=after)
        assert SOURCE not in sources_due_for_probe(session, now=after - timedelta(minutes=5))
        assert SOURCE in sources_due_for_probe(session, now=after)
        monkeypatch.setattr("bankrotai.services.source_resilience.utc_now", lambda: after)
        recovered = record_source_probe(session, SOURCE, success=True)
        assert not recovered["provider_access_hold"]
        assert recovered["last_error_category"] is None
        row = session.scalar(select(SourceHealthState).where(SourceHealthState.source_system == SOURCE))
        assert row.metadata_json[HOLD_KEY]  # retained historical provider observation
        assert row.status != "healthy"  # source reachability is not a full pass


@pytest.mark.parametrize("error", [BROWSER_OBSERVATION, f"{SOURCE}: HTTP 429; Retry-After: 7200"])
def test_direct_recovery_endpoint_does_not_probe_held_or_cooling_source(factory, monkeypatch, error):
    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    with factory() as session:
        state = record_source_probe(session, SOURCE, success=False, error=error)

        @contextmanager
        def read_scope():
            yield session

        monkeypatch.setattr("bankrotai.db.read_session_scope", read_scope)
        with patch("bankrotai.connectors.etp_sources.electro_torgi.probe_public_catalogue") as probe:
            result = probe_source_endpoint(SOURCE)
        assert result["success"] is False
        probe.assert_not_called()
        assert classify_source_error(str(result["error"])).retryable is False
        # Recording the gate refusal does not pretend a fresh source request.
        current = record_source_probe(session, SOURCE, success=False, error=str(result["error"]))
        assert current["last_probe_at"] == state["last_probe_at"]
        assert current["last_error_category"] == state["last_error_category"]

@pytest.mark.parametrize("record", [record_source_probe, record_source_outcome])
def test_http200_challenge_persists_hold_across_fresh_redis_state(factory, monkeypatch, record):
    from bankrotai.services.electro_torgi_access import provider_response_failure
    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    error = provider_response_failure(200, "<h1>Checking your browser</h1>")
    with factory() as session:
        state = record(session, SOURCE, success=False, error=error)
        session.commit()
        assert state["provider_access_hold"] and state["last_error_category"] == "access_limited"
    # New session and empty Redis do not erase the DB provider hold.
    with factory() as session:
        @contextmanager
        def read_scope():
            yield session
        monkeypatch.setattr("bankrotai.db.read_session_scope", read_scope)
        with patch("requests.get") as get:
            result = probe_public_catalogue()
        get.assert_not_called()
        assert result["classification"]["category"] == "access_limited"
        assert not source_retry_decision(session, SOURCE)["schedule"]
        assert source_resilience_status(session, SOURCE)["provider_access_hold"]


@pytest.mark.parametrize("record", [record_source_probe, record_source_outcome])
def test_original_approval_resumes_after_minimum_cooldown(factory, monkeypatch, record):
    from bankrotai.services import map_auction_dates as dates

    monkeypatch.setenv(APPROVAL_ENV, "2025-01-01T00:00:00Z")
    with factory() as session:
        record(session, SOURCE, success=False, error=BROWSER_OBSERVATION)
        row = session.scalar(select(SourceHealthState).where(SourceHealthState.source_system == SOURCE))
        observed = datetime.fromisoformat(row.metadata_json[HOLD_KEY]).replace(tzinfo=None)
        before = observed + timedelta(seconds=899)
        after = observed + timedelta(seconds=901)
        assert source_resilience_status(session, SOURCE, now=before)["provider_access_hold"]
        assert not source_resilience_status(session, SOURCE, now=after)["provider_access_hold"]
        monkeypatch.setattr("bankrotai.services.source_resilience.utc_now", lambda: after)
        monkeypatch.setattr(dates, "utc_now", lambda: after)
        assert dates.source_access_error(session, SOURCE) is None
        record(session, SOURCE, success=False, error="HTTP 403 access denied")
        assert dates.source_access_error(session, SOURCE) is not None


def test_legacy_browser_refusal_with_initial_browser_approval(factory, monkeypatch):
    from bankrotai.services import map_auction_dates as dates

    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    monkeypatch.setenv("ELECTRO_TORGI_BROWSER_ACCESS_APPROVED_AT", "2025-01-01T00:00:00Z")
    with factory() as session:
        observed = datetime(2025, 1, 2)
        session.add(SourceHealthState(source_system=SOURCE, last_error=BROWSER_OBSERVATION,
                                      last_failure_at=observed, metadata_json={"last_error_category": "access_limited"}))
        session.flush()
        assert source_resilience_status(session, SOURCE, now=observed)["provider_access_hold"]
        assert dates.source_access_error(session, SOURCE) is None
