from datetime import datetime
from unittest.mock import Mock

import pytest
import requests

from bankrotai.connectors.etp_sources.common import SourceAccessError
from bankrotai.connectors.etp_sources.sistematorg_contract import SistematorgReadonlyClient
from bankrotai.connectors.registry import connector_registry
from bankrotai.db import LotSyncRun, LotSyncSourceRun
from bankrotai.services.ingestion_recovery import fail_expired_runs
from test_persistent_ingestion import sessions  # noqa: F401


def test_sistematorg_transient_connection_recovers():
    session = requests.Session()
    response = Mock(status_code=200)
    session.get = Mock(side_effect=[requests.ConnectionError("DNS"), response])
    assert SistematorgReadonlyClient(session=session).fetch_catalogue_page(1) is response
    assert session.get.call_count == 2
    assert all(not call.kwargs["allow_redirects"] for call in session.get.call_args_list)


def test_utpl_stops_after_refusal(monkeypatch):
    client = connector_registry.create("utpl.ru")
    get = Mock(return_value=Mock(status_code=429))
    monkeypatch.setattr(client.session, "get", get)
    for _ in range(3):
        with pytest.raises(SourceAccessError, match="429"):
            client._read_request("get", client.profile.listing_url)
    assert get.call_count == 1


def test_legacy_orphans_only(sessions):
    end = datetime(2026, 12, 12)
    with sessions() as session:
        session.add(LotSyncRun(id="old", trigger_type="manual", status="failed", finished_at=end,
                              error_message="Synchronization lease expired before a new run was created"))
        session.flush()
        child = LotSyncSourceRun(sync_run_id="old", source_system="a", status="running")
        other = LotSyncSourceRun(sync_run_id="old", source_system="b", status="success")
        session.add_all([child, other])
        session.commit()
        fail_expired_runs(session, datetime(2026, 12, 20))
        session.commit()
        assert child.status == "failed" and child.finished_at == end
        assert other.status == "success"



def test_ruson_does_not_promote_quoted_historical_prices():
    from bankrotai.connectors.etp_sources.common import parse_listing_html
    profile = connector_registry.create("rus-on.ru").profile
    html = """<table><tr><th>Название</th><th>Начальная цена</th></tr>
        <tr><td><a href="/bankrot/lot_view.php?lot_nid=123456">Земельный участок</a>
        Начальная цена - 59 312 967,26 рублей.</td><td>53 381 670,53</td></tr></table>"""
    assert parse_listing_html(profile, html)[0].start_price == 53381670.53
    assert parse_listing_html(profile, html.replace("Начальная цена</th>", "Примечание</th>"))[0].start_price is None


def test_preflight_recovers_transient_dns_and_timeout_only(monkeypatch):
    from bankrotai.services import scheduled_source_preflight as check, source_resilience as health
    monkeypatch.setattr(check.time, "sleep", lambda _: None)
    dns = requests.ConnectionError("HTTPSConnectionPool(host='x', port=443): NameResolutionError: Failed to resolve")
    assert health.classify_source_error(dns).http_status is None
    probe = Mock(return_value={"success": True})
    monkeypatch.setattr(health, "probe_source_endpoint", probe)
    cdtrf = Mock(side_effect=[dns, {"success": True}])
    monkeypatch.setattr(check, "_probe_cdtrf", cdtrf)
    assert check._probe_one("cdtrf.ru")["success"]
    assert cdtrf.call_count == 2
    probe.side_effect = [{"success": False, "classification": {"category": "read_timeout"}}, {"success": True}]
    assert check._probe_one("ausib.ru")["success"]
    probe.side_effect = [{"success": False, "classification": {"category": "http_429"}}]
    assert not check._probe_one("ausib.ru")["success"]
    sleep = Mock()
    monkeypatch.setattr(check.time, "sleep", sleep)
    probe.side_effect = [{"success": False, "classification": {"category": "read_timeout"}}, {"success": True}]
    assert check._probe_one("akosta.info")["success"]
    sleep.assert_called_once_with(3.0)
    for status in (403, 429, 503):
        probe.side_effect = [{"success": False, "http_status": status, "classification": {"category": "read_timeout"}}]
        assert not check._probe_one("akosta.info")["success"]
