"""Server-issued anonymous cookies may initialize only the same public HTTPS GET."""
from dataclasses import replace

import pytest
import requests

from bankrotai.connectors.etp_sources.ausib import AusibConnector
from bankrotai.connectors.etp_sources.common import SourceAccessError, SourceSchemaError
from bankrotai.connectors.etp_sources.profiles import PROFILES

URL = "https://ausib.ru/etp/trade/list.html"
PROFILE = next(p for p in PROFILES if p.source_id == "ausib.ru")


def response(status=302, location=URL, cookie=True):
    result = requests.Response()
    result.status_code, result.url = status, URL
    result._content = b"public response"
    result.headers["Location"] = location
    if cookie:
        result.cookies.set("__hash_", "synthetic-server-cookie")
    return result


def connector(monkeypatch, responses):
    class Source(AusibConnector):
        profile = PROFILE
    source, calls = Source(), []

    def request(session, method, url, **kwargs):
        assert session is source.session
        assert method == "get" and url == URL and kwargs["allow_redirects"] is False
        result = responses[len(calls)]
        calls.append(url)
        session.cookies.update(result.cookies)  # Normal requests.Session behavior.
        return result

    monkeypatch.setattr("bankrotai.connectors.etp_sources.ausib.request_with_retries", request)
    return source, calls


def test_cookie_self_redirect_replays_once_without_changing_user_agent(monkeypatch):
    source, calls = connector(monkeypatch, [response(), response(200, cookie=False)])
    agent = source.session.headers["User-Agent"]
    result = source._read_request("get", URL, timeout=1)
    assert result.status_code == 200 and calls == [URL, URL]
    assert source.session.cookies["__hash_"] == "synthetic-server-cookie"
    assert source.session.headers["User-Agent"] == agent


@pytest.mark.parametrize("location", ["https://elsewhere.example/", "http://ausib.ru/etp/trade/list.html",
    "https://ausib.ru/authentication/login-page.html", URL + "?page=2"])
def test_other_destinations_are_not_followed(monkeypatch, location):
    source, calls = connector(monkeypatch, [response(location=location)])
    with pytest.raises(SourceAccessError, match="redirect"):
        source._read_request("get", URL, timeout=1)
    assert calls == [URL]


def test_repeated_self_redirect_is_not_an_infinite_retry(monkeypatch):
    source, calls = connector(monkeypatch, [response(), response()])
    with pytest.raises(SourceAccessError, match="redirect"):
        source._read_request("get", URL, timeout=1)
    assert len(calls) == 2


@pytest.mark.parametrize("status", [401, 403, 429])
def test_access_and_rate_refusals_are_not_replayed(monkeypatch, status):
    source, calls = connector(monkeypatch, [response(status)])
    with pytest.raises(SourceAccessError, match=str(status)):
        source._read_request("get", URL, timeout=1)
    assert len(calls) == 1


def test_no_cookie_means_no_public_session_replay(monkeypatch):
    source, calls = connector(monkeypatch, [response(cookie=False)])
    with pytest.raises(SourceAccessError, match="redirect"):
        source._read_request("get", URL, timeout=1)
    assert len(calls) == 1


def test_profile_block_and_nonpublic_paths_cannot_dispatch(monkeypatch):
    source, calls = connector(monkeypatch, [])
    with pytest.raises(SourceSchemaError):
        source._read_request("get", "https://ausib.ru/authentication/login-page.html")
    source.profile = replace(PROFILE, blocked_reason="Operator access hold")
    with pytest.raises(SourceAccessError, match="Operator access hold"):
        source._read_request("get", URL)
    assert calls == []


def test_recovery_probe_uses_catalogue_contract_instead_of_head(monkeypatch):
    from bankrotai.services import source_resilience
    observed = []
    def probe(**kwargs):
        observed.append(kwargs)
        return {"success": True, "source_system": "ausib.ru", "verified_details": 0}
    monkeypatch.setattr("bankrotai.connectors.etp_sources.ausib.probe_public_catalogue", probe)
    monkeypatch.setattr(source_resilience, "urlopen", lambda *a, **k: pytest.fail("Cookie-less HEAD must not recover this source"))
    result = source_resilience.probe_source_endpoint("ausib.ru", timeout_seconds=2)
    assert result["success"] and result["verified_details"] == 0
    assert observed == [{"timeout_seconds": 2}]


def test_http_200_interstitial_is_not_a_healthy_catalogue(monkeypatch):
    from bankrotai.connectors.etp_sources.ausib import probe_public_catalogue
    monkeypatch.setattr(AusibConnector, "_request", lambda *a, **k: response(200, cookie=False))
    result = probe_public_catalogue()
    assert result["success"] is False
    assert "no verified public catalogue" in result["error"]


def test_known_http_200_access_interstitial_does_not_replay_or_recover(monkeypatch):
    interstitial = response(200, cookie=False)
    interstitial._content = b'<head><meta name="robots" content="noindex, noarchive"></head><div class="gorizontal-vertikal"></div>'
    source, calls = connector(monkeypatch, [interstitial])
    with pytest.raises(SourceAccessError, match="access interstitial") as error:
        source._read_request("get", URL, timeout=1)
    from bankrotai.services.source_resilience import classify_source_error
    assert classify_source_error(error.value).category == "access_limited"
    assert calls == [URL]
