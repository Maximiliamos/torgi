from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from bankrotai.db import Base, SourceHealthState, utc_now
from bankrotai.services.source_resilience import (
    SOURCE_CIRCUIT_COOLDOWN_SECONDS,
    classify_source_error,
    record_source_outcome,
    record_source_probe,
    source_circuit_blocks,
    source_global_network_state,
    source_resilience_status,
    source_retry_decision,
    source_retry_delay_seconds,
    sources_due_for_probe,
)


def test_every_scheduled_etp_has_a_trusted_recovery_probe_endpoint():
    from bankrotai.services.scheduled_ingestion_modes import SCHEDULED_SOURCE_IDS
    from bankrotai.services.source_resilience import _SOURCE_PROBE_URLS
    assert SCHEDULED_SOURCE_IDS <= set(_SOURCE_PROBE_URLS)
    assert all(_SOURCE_PROBE_URLS[source].startswith('https://') for source in SCHEDULED_SOURCE_IDS)


def _sessions():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.mark.parametrize(
    ("message", "category", "operational", "retryable"),
    [
        ("socket.gaierror: Name or service not known", "dns", True, True),
        ("ConnectTimeout: connection timed out", "connect_timeout", True, True),
        ("ReadTimeout: read timed out", "read_timeout", True, True),
        ("SSLError: TLS handshake failed", "tls", True, True),
        ("ConnectionResetError: connection reset by peer", "network_failure", True, True),
        ("HTTP 429 too many requests", "http_429", True, True),
        ("HTTP 503 upstream unavailable", "http_5xx", True, True),
        ("HTTP 403 forbidden", "authentication", False, False),
        ("Fedresurs HTTP 451; request stopped", "access_limited", False, False),
        ("access_limited by upstream", "access_limited", False, False),
        ("source coverage guard rejected reconciliation", "coverage_guard", False, True),
        ("JSONDecodeError: unexpected payload", "parser_contract", False, True),
        ("source completed with 1 quarantined malformed record(s); archival forbidden", "parser_contract", False, True),
        ("test-source page has systemic malformed normalized records; quarantined=4", "parser_contract", False, True),
        ("M-ETS systemic detail verification failure: zero verified property lots in a selected catalogue page", "parser_contract", False, False),
        ("validation failed for payload", "validation", False, True),
        ("TypeError: connector contract bug", "internal_error", False, False),
    ],
)
def test_source_failure_classification(message, category, operational, retryable):
    value = classify_source_error(message)

    assert value.category == category
    assert value.operational is operational
    assert value.retryable is retryable


def test_operational_failures_open_only_the_source_circuit():
    factory = _sessions()
    now = utc_now().replace(tzinfo=None)
    with factory() as session:
        first = record_source_outcome(
            session,
            "bidexpert.ru",
            success=False,
            error="HTTP 503 upstream unavailable",
        )
        second = record_source_outcome(
            session,
            "bidexpert.ru",
            success=False,
            error="TLS handshake failed",
        )
        third = record_source_outcome(
            session,
            "bidexpert.ru",
            success=False,
            error="connection timed out",
        )
        session.commit()

        assert first["circuit_state"] == "closed"
        assert second["circuit_state"] == "closed"
        assert third["circuit_state"] == "open"
        assert third["consecutive_operational_failures"] == 3
        assert source_circuit_blocks(session, "bidexpert.ru") is True
        assert source_circuit_blocks(session, "torgi.gov.ru") is False

        after_cooldown = now + timedelta(seconds=SOURCE_CIRCUIT_COOLDOWN_SECONDS + 5)
        assert source_resilience_status(
            session,
            "bidexpert.ru",
            now=after_cooldown,
        )["circuit_state"] == "half_open"
        assert source_circuit_blocks(session, "bidexpert.ru", now=after_cooldown) is True
        assert sources_due_for_probe(session, now=after_cooldown) == ["bidexpert.ru"]


def test_semantic_failure_never_opens_network_circuit():
    factory = _sessions()
    with factory() as session:
        for _ in range(5):
            state = record_source_outcome(
                session,
                "torgi-russia.ru",
                success=False,
                error="source coverage guard rejected reconciliation",
            )
        session.commit()

    assert state["circuit_state"] == "closed"
    assert state["operational_failure"] is False
    assert state["consecutive_operational_failures"] == 0
    assert state["retryable"] is True


def test_success_closes_circuit_and_resets_operational_counter():
    factory = _sessions()
    with factory() as session:
        for _ in range(3):
            record_source_outcome(
                session,
                "lot-online.ru",
                success=False,
                error="HTTP 503 connection timeout",
            )
        recovered = record_source_outcome(
            session,
            "lot-online.ru",
            success=True,
            items_seen=123,
        )
        session.commit()

        row = session.scalar(
            select(SourceHealthState).where(SourceHealthState.source_system == "lot-online.ru")
        )

    assert recovered["circuit_state"] == "closed"
    assert recovered["consecutive_operational_failures"] == 0
    assert recovered["next_retry_at"] is None
    assert row is not None and row.items_seen == 123
    assert row.status == "healthy"


def test_probe_recovery_closes_circuit_without_claiming_data_freshness():
    factory = _sessions()
    with factory() as session:
        for _ in range(3):
            record_source_outcome(
                session,
                "bidexpert.ru",
                success=False,
                error="HTTP 503 upstream unavailable",
            )
        before = session.scalar(
            select(SourceHealthState).where(SourceHealthState.source_system == "bidexpert.ru")
        )
        assert before is not None and before.last_success_at is None

        status = record_source_probe(
            session,
            "bidexpert.ru",
            success=True,
        )
        session.commit()
        after = session.scalar(
            select(SourceHealthState).where(SourceHealthState.source_system == "bidexpert.ru")
        )

    assert status["circuit_state"] == "closed"
    assert status["last_probe_success_at"] is not None
    assert after is not None and after.last_success_at is None


def test_two_independent_operational_failures_open_short_global_circuit():
    factory = _sessions()
    with factory() as session:
        record_source_outcome(
            session,
            "bidexpert.ru",
            success=False,
            error="HTTP 503 upstream unavailable",
        )
        record_source_outcome(
            session,
            "lot-online.ru",
            success=False,
            error="TLS handshake failed",
        )
        session.commit()

        state = source_global_network_state(session)
        due = sources_due_for_probe(session)

    assert state["circuit_open"] is True
    assert state["degraded_source_count"] == 2
    assert set(state["degraded_sources"]) == {"bidexpert.ru", "lot-online.ru"}
    assert set(due) == {"bidexpert.ru", "lot-online.ru"}


def test_retry_jitter_is_bounded_and_stable_per_source():
    classification = classify_source_error("HTTP 503 upstream unavailable")

    first = source_retry_delay_seconds(classification, 1, jitter_key="bidexpert.ru")
    second = source_retry_delay_seconds(classification, 1, jitter_key="bidexpert.ru")

    assert first == second
    assert first is not None
    assert 60 <= first <= 66


def test_rate_limit_honors_retry_after_hint():
    classified = classify_source_error("HTTP 429 Too Many Requests; Retry-After: 420")

    assert classified.category == "http_429"
    assert classified.retry_after_seconds == 420


@pytest.mark.parametrize("recorder", [record_source_outcome, record_source_probe])
def test_fedresurs_long_retry_after_survives_persistence_and_blocks_web_search(recorder):
    from bankrotai.services.fedresurs_access import public_access_error

    factory = _sessions()
    before = utc_now().replace(tzinfo=None)
    with factory() as session:
        recorder(session, "fedresurs.ru", success=False,
                 error="Fedresurs HTTP 429; Retry-After: 1209600")
        session.commit()
    with factory() as session:
        state = source_resilience_status(session, "fedresurs.ru")
        assert state["next_retry_at"] >= before + timedelta(days=14)
        assert public_access_error(session) is not None
        assert "fedresurs.ru" not in sources_due_for_probe(session)


def test_retry_decision_separates_network_and_operator_action_errors():
    factory = _sessions()
    with factory() as session:
        timeout = source_retry_decision(
            session,
            "bidexpert.ru",
            error="HTTP 503 connection timeout",
        )
        auth = source_retry_decision(
            session,
            "bidexpert.ru",
            error="HTTP 403 forbidden",
        )

    assert timeout["schedule"] is True
    assert 60 <= timeout["countdown_seconds"] <= 66
    assert timeout["last_error_category"] == "http_5xx"
    assert auth["schedule"] is False
    assert auth["reason"] == "non_retryable"
    assert auth["last_error_category"] == "authentication"


def test_deterministic_mets_detail_contract_failure_is_not_retried():
    factory = _sessions()
    with factory() as session:
        decision = source_retry_decision(
            session,
            "m-ets.ru",
            error=(
                "M-ETS systemic detail verification failure: zero verified "
                "property lots in a selected catalogue page"
            ),
        )

    assert decision["schedule"] is False
    assert decision["reason"] == "non_retryable"
    assert decision["last_error_category"] == "parser_contract"


def test_catalogue_consistency_failures_are_parser_contract_not_network_outage():
    for message in (
        "M-ETS reported total changed during ingestion",
        "Torgi Russia public search dropped malformed lot records",
        "M-ETS terminal identity count differs from total",
    ):
        value = classify_source_error(message)
        assert value.category == "parser_contract"
        assert value.operational is False
        assert value.retryable is True


def test_approved_etp_sources_have_recovery_probe_urls():
    from bankrotai.services import source_resilience

    for source in ("m-ets.ru", "cdtrf.ru", "nistp.ru"):
        assert source in source_resilience._SOURCE_PROBE_URLS
        assert source_resilience._SOURCE_PROBE_URLS[source].startswith("https://")



@pytest.mark.parametrize(
    ("message", "category"),
    [
        ("Source paused; automatic date refresh deferred", "manual_pause"),
        ("Catalogue paused; scheduled date refresh deferred", "manual_pause"),
        ("Global source network circuit; date refresh deferred", "global_circuit_cooldown"),
        ("Provider circuit cooldown; date refresh deferred", "source_circuit_cooldown"),
        ("Provider retry delay; date refresh deferred", "retry_cooldown"),
        ("source_access_guard_unavailable", "access_guard_unavailable"),
    ],
)
def test_access_gate_and_cooldown_are_not_provider_outages(message, category):
    value = classify_source_error(message)
    assert value.category == category
    assert value.operational is False
    assert value.retryable is False


def test_schema_mismatch_and_data_disagreement_are_distinct():
    schema = classify_source_error("source schema mismatch: expected lot table")
    conflict = classify_source_error("detail lot identity mismatch between catalogue and detail")
    assert schema.category == "schema_mismatch"
    assert schema.operational is False
    assert schema.retryable is True
    assert conflict.category == "data_disagreement"
    assert conflict.operational is False
    assert conflict.retryable is False

def test_fedresurs_source_circuit_cooldown_preserves_the_original_429_circuit(monkeypatch):
    from bankrotai.services.fedresurs_access import APPROVAL_ENV, public_access_error

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    factory = _sessions()
    with factory() as session:
        for _ in range(3):
            record_source_outcome(
                session,
                "fedresurs.ru",
                success=False,
                error="Fedresurs HTTP 429; retry-after: 7200",
            )
        before = source_resilience_status(session, "fedresurs.ru")
        blocked = public_access_error(session)
        assert blocked == "Fedresurs access_limited: source circuit cooldown"

        after = record_source_outcome(
            session,
            "fedresurs.ru",
            success=False,
            error=blocked,
        )

    assert before["circuit_state"] == "open"
    assert after["circuit_state"] == "open"
    assert after["circuit_open_until"] == before["circuit_open_until"]
    assert after["next_retry_at"] == before["next_retry_at"]
    assert after["consecutive_operational_failures"] == 3
    assert after["last_error_category"] == "http_429"
    assert after["last_gate_block_category"] == "source_circuit_cooldown"


def test_fedresurs_access_approval_gate_does_not_count_as_a_provider_failure():
    factory = _sessions()
    with factory() as session:
        before = record_source_outcome(
            session,
            "fedresurs.ru",
            success=False,
            error="HTTP 503 upstream unavailable",
        )
        after = record_source_outcome(
            session,
            "fedresurs.ru",
            success=False,
            error="Fedresurs access_limited: automatic bulk access not approved",
        )

    assert after["consecutive_operational_failures"] == before["consecutive_operational_failures"]
    assert after["last_error_category"] == "http_5xx"
    assert after["last_gate_block_category"] == "access_limited"


@pytest.mark.parametrize("message", [
    "Source paused; automatic date refresh deferred",
    "Catalogue paused; scheduled date refresh deferred",
])
def test_retry_decision_blocks_manual_pause_without_scheduling_a_request(message):
    factory = _sessions()
    with factory() as session:
        decision = source_retry_decision(
            session,
            "bidexpert.ru",
            error=message,
        )

    assert decision["schedule"] is False
    assert decision["reason"] == "access_gate_blocked"
    assert decision["gate_block_category"] == "manual_pause"


def test_probe_gate_does_not_overwrite_provider_failure_or_circuit_deadline(monkeypatch):
    from bankrotai.services.fedresurs_access import APPROVAL_ENV, public_access_error

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    factory = _sessions()
    with factory() as session:
        for _ in range(3):
            record_source_outcome(
                session,
                "fedresurs.ru",
                success=False,
                error="Fedresurs HTTP 429; retry-after: 7200",
            )
        before = source_resilience_status(session, "fedresurs.ru")
        blocked = public_access_error(session)
        after = record_source_probe(
            session,
            "fedresurs.ru",
            success=False,
            error=blocked,
        )

    assert after["circuit_state"] == "open"
    assert after["circuit_open_until"] == before["circuit_open_until"]
    assert after["last_error_category"] == "http_429"
    assert after["last_gate_block_category"] == "source_circuit_cooldown"

def test_successful_source_observation_clears_stale_gate_diagnostic(monkeypatch):
    from bankrotai.services.fedresurs_access import APPROVAL_ENV, public_access_error

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    factory = _sessions()
    with factory() as session:
        for _ in range(3):
            record_source_outcome(
                session,
                "fedresurs.ru",
                success=False,
                error="Fedresurs HTTP 429; retry-after: 7200",
            )
        blocked = public_access_error(session)
        record_source_outcome(session, "fedresurs.ru", success=False, error=blocked)
        recovered = record_source_outcome(session, "fedresurs.ru", success=True)

    assert recovered["circuit_state"] == "closed"
    assert recovered["last_gate_block_category"] is None
    assert recovered["last_gate_block_at"] is None

def test_source_health_api_exposes_gate_diagnostic_separately_from_provider_error():
    from bankrotai.services.quality import list_source_health

    factory = _sessions()
    with factory() as session:
        for _ in range(3):
            record_source_outcome(
                session,
                "fedresurs.ru",
                success=False,
                error="Fedresurs HTTP 429; retry-after: 7200",
            )
        record_source_outcome(
            session,
            "fedresurs.ru",
            success=False,
            error="Fedresurs access_limited: source circuit cooldown",
        )
        item = list_source_health(session)[0]

    assert item.last_error_category == "http_429"
    assert item.last_gate_block_category == "source_circuit_cooldown"
    assert item.last_gate_block_at is not None
    assert item.last_gate_block_reason

def test_fedresurs_retry_after_gate_is_not_counted_as_a_second_provider_429(monkeypatch):
    from bankrotai.services.fedresurs_access import APPROVAL_ENV, public_access_error

    monkeypatch.setenv(APPROVAL_ENV, "2026-01-01T00:00:00+00:00")
    factory = _sessions()
    with factory() as session:
        first = record_source_outcome(
            session,
            "fedresurs.ru",
            success=False,
            error="Fedresurs HTTP 429; retry-after: 7200",
        )
        blocked = public_access_error(session)
        assert blocked is not None and "retry cooldown" in blocked
        assert classify_source_error(blocked).category == "retry_cooldown"
        after = record_source_outcome(
            session,
            "fedresurs.ru",
            success=False,
            error=blocked,
        )

    assert after["consecutive_operational_failures"] == first["consecutive_operational_failures"] == 1
    assert after["last_error_category"] == "http_429"
    assert after["last_gate_block_category"] == "retry_cooldown"
    assert after["next_retry_at"] == first["next_retry_at"]


@pytest.mark.parametrize("recorder", [record_source_outcome, record_source_probe])
def test_catalogue_pause_across_sources_cannot_open_an_outage_circuit(recorder):
    factory = _sessions()
    error = "Catalogue paused; scheduled date refresh deferred"
    with factory() as session:
        for source in ("bidexpert.ru", "lot-online.ru"):
            for _ in range(3):
                state = recorder(session, source, success=False, error=error)
            assert state["circuit_state"] == "closed"
            assert state["consecutive_operational_failures"] == 0
            assert state["operational_failure"] is False
            assert state["last_gate_block_category"] == "manual_pause"
            assert state["last_error_category"] is None
        assert source_global_network_state(session)["circuit_open"] is False

        # A local hold cannot erase an independent real network observation.
        original = record_source_outcome(session, "bidexpert.ru", success=False, error="HTTP 503 upstream unavailable")
        paused = recorder(session, "bidexpert.ru", success=False, error=error)
        assert paused["last_error_category"] == original["last_error_category"] == "http_5xx"
        assert paused["consecutive_operational_failures"] == original["consecutive_operational_failures"] == 1
        assert paused["last_operational_failure_at"] == original["last_operational_failure_at"]
        assert source_global_network_state(session)["circuit_open"] is False
