from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
import requests
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bankrotai.db import Base, SourceHealthState
from bankrotai.scraper_contracts import TorgiRussiaSearchFilters
from bankrotai.services.map_auction_dates import source_access_error
from bankrotai.services.source_resilience import (
    probe_source_endpoint, record_source_outcome, record_source_probe,
    source_circuit_blocks, source_global_network_blocks, source_resilience_status,
    source_retry_decision, sources_due_for_probe,
)
from bankrotai.services.torgi_russia_access import APPROVAL_ENV, HOLD, REFUSAL_KEY, SOURCE, TorgiRussiaAccessRefused
from bankrotai.services.torgi_russia_health import probe_torgi_russia_catalogue
from bankrotai.torgi_russia import BASE_URL, PUBLIC_API_SEARCH_URL, TorgiRussiaClient


def response(url, code):
    item = requests.Response()
    item.status_code, item.url = code, url
    item._content = b"<html>sample</html>"
    return item


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def test_header_preserving_no_retry_for_exact_first_party_refusal(monkeypatch):
    client = TorgiRussiaClient()
    calls = []

    def denied(url, **kwargs):
        calls.append(url)
        result = response(url, 403)
        result.headers["Retry-After"] = "60"
        return result

    monkeypatch.setattr(client.session, "get", denied)
    monkeypatch.setattr(client.session, "post", denied)
    monkeypatch.setattr("bankrotai.torgi_russia.time.sleep", lambda *_: pytest.fail("403 must not sleep or retry"))
    for read, url in ((lambda: client._get_with_retry(BASE_URL + "/lot/102"), BASE_URL + "/lot/102"),
                      (lambda: client._post_json_with_retry(PUBLIC_API_SEARCH_URL, payload={}), PUBLIC_API_SEARCH_URL)):
        with pytest.raises(TorgiRussiaAccessRefused) as reported:
            read()
        assert reported.value.response.status_code == 403
        assert reported.value.response.headers["Retry-After"] == "60"
        assert calls[-1] == url
    assert len(calls) == 2


def test_title_recovery_stops_the_page_on_first_refusal(monkeypatch):
    client = TorgiRussiaClient()
    calls = []
    monkeypatch.setattr(client, "_extract_next_flight_text", lambda *_: "test")
    items = [{"id": 101, "title": ""}, {"id": 102, "title": ""}]
    metadata = {"has_more": False, "total_pages": 1, "total": 2}
    monkeypatch.setattr(client, "_extract_named_json_value", lambda _, field: items if field == "initialLots" else metadata)
    monkeypatch.setattr(client, "parse_next_search_payload", lambda *args, **kwargs: (items, metadata))

    def get(url, **kwargs):
        calls.append(url)
        return response(url, 200 if len(calls) == 1 else 403)

    monkeypatch.setattr(client.session, "get", get)
    with pytest.raises(TorgiRussiaAccessRefused):
        client.search_lots(TorgiRussiaSearchFilters())
    assert len(calls) == 2
    assert calls[1].endswith("/lot/101")


def test_foreign_refusal_is_not_attributed_to_torgi_russia(monkeypatch):
    client = TorgiRussiaClient()
    monkeypatch.setattr(client.session, "get", lambda *a, **k: response("https://m-ets.ru/item/102", 403))
    with pytest.raises(requests.HTTPError) as reported:
        client._get_with_retry("https://m-ets.ru/item/102")
    assert not isinstance(reported.value, TorgiRussiaAccessRefused)


def test_probe_reports_only_stable_status_and_sanitized_error(monkeypatch):
    def denied(*a, **kw):
        raise TorgiRussiaAccessRefused(response(BASE_URL + "/search?secret=never-log", 403))

    monkeypatch.setattr(TorgiRussiaClient, "search_lots", denied)
    data = probe_torgi_russia_catalogue()
    assert data["http_status"] == 403 and not data["success"]
    assert data["error"] == "Torgi Russia provider refused HTTP 403"


def test_durable_hold_blocks_only_this_source_and_requires_new_operator_approval(session, monkeypatch):
    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    denied = TorgiRussiaAccessRefused(response(BASE_URL + "/lot/102", 403))
    status = record_source_outcome(session, SOURCE, success=False, error=denied)
    assert status["provider_access_hold"] and not status["retryable"] and not status["operational_failure"]
    now = datetime.now(timezone.utc)
    assert source_circuit_blocks(session, SOURCE, now=now + timedelta(days=1))
    assert SOURCE not in sources_due_for_probe(session, now=now + timedelta(days=1))
    assert not source_retry_decision(session, SOURCE, error="temporary timeout")["schedule"]
    assert not source_circuit_blocks(session, "torgi.gov.ru")
    assert not source_global_network_blocks(session)
    assert source_access_error(session, SOURCE) == HOLD

    @contextmanager
    def read_scope():
        yield session

    monkeypatch.setattr("bankrotai.db.read_session_scope", read_scope)
    monkeypatch.setattr("bankrotai.services.torgi_russia_health.probe_torgi_russia_catalogue",
                        lambda **_: pytest.fail("hold may not automatically probe"))
    assert probe_source_endpoint(SOURCE)["error"] == HOLD
    record_source_probe(session, SOURCE, success=True)  # A passive observation is not an approval.
    assert source_resilience_status(session, SOURCE)["provider_access_hold"]
    refused = session.scalar(select(SourceHealthState).where(SourceHealthState.source_system == SOURCE))
    stamp = refused.metadata_json[REFUSAL_KEY]
    monkeypatch.setenv(APPROVAL_ENV, stamp)
    assert source_circuit_blocks(session, SOURCE)
    monkeypatch.setenv(APPROVAL_ENV, (now + timedelta(microseconds=1)).isoformat())
    assert not source_circuit_blocks(session, SOURCE)
    # The dates gate keeps the old authentication failure until a fresh,
    # operator-authorized health observation independently succeeds.
    assert source_access_error(session, SOURCE) is not None
    record_source_probe(session, SOURCE, success=True)
    assert source_access_error(session, SOURCE) is None
    # A later refusal wins over the explicit older approval.
    record_source_probe(session, SOURCE, success=False, error="Torgi Russia provider refused HTTP 403")
    assert source_circuit_blocks(session, SOURCE)
