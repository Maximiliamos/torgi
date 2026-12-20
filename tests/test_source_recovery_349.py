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

