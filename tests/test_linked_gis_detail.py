import asyncio
from types import SimpleNamespace
import time

import pytest
from sqlalchemy import select

from bankrotai.db import SourceLot
from bankrotai.logic import persist_lot
from bankrotai.scrapers import TorgiGovClient
from bankrotai.services.linked_gis_detail import refresh_missing
from bankrotai.services.linked_refresh import pending, reconcile_gis, save
from bankrotai.services.source_auction_facts import source_auction_date
from test_gis_batch_persistence import make_lot, sessions
from test_linked_timing import card, URL, END, NOW


@pytest.mark.parametrize("case", ["dns", "timeout", "paused", "persistent"])
def test_retry_only_resolution_failure_once(monkeypatch, case):
    import socket
    import requests
    from bankrotai.services.linked_gis_detail import _read_detail

    calls = []

    def fetch(identity):
        calls.append(identity)
        if case == "timeout":
            raise requests.Timeout()
        if len(calls) == 1 or case == "persistent":
            raise requests.ConnectionError() from socket.gaierror()
        return "ok"

    async def sleep(delay):
        assert delay == 3

    monkeypatch.setattr(asyncio, "sleep", sleep)
    worker = SimpleNamespace(session_factory=sessions(), interval=1, _raise_if_stalled=lambda run: None,
                             _await_with_lease_heartbeat=lambda run, task: task)
    read = _read_detail(worker, "run", SimpleNamespace(fetch_lot_detail=fetch), "id", "roseltorg.ru",
                        lambda db, source: case == "paused", time.monotonic() + 60)
    if case == "dns":
        assert asyncio.run(read) == "ok"
    else:
        with pytest.raises(requests.RequestException):
            asyncio.run(read)
    assert calls == ["id"] * (2 if case in {"dns", "persistent"} else 1)


@pytest.mark.parametrize("case", ["valid", "paused", "other", "closed", "conflict"])
def test_missing_official_read_is_exact_and_never_ingests_new_lots(monkeypatch, case):
    factory = sessions()
    with factory() as db:
        lot = make_lot("torgi-russia:123", "torgi-russia.ru")
        lot.raw_data = {**card().raw_data, "gis_torgi_url": URL, "trade_form": None}
        lot.application_deadline = END
        lot.application_start_at = None
        persist_lot(db, lot)
        db.commit()
        entries = pending(db.scalars(select(SourceLot)), NOW)["torgi.gov.ru"]
    missing = []
    assert reconcile_gis(factory, entries, NOW, missing) == 0
    assert len(missing) == 1
    calls = []

    def fetch(self, identity):
        calls.append(identity)
        other = make_lot(identity if case != "other" else identity + "2")
        other.lot_url = URL
        other.application_start_at = END.replace(day=2)
        other.application_deadline = END if case != "conflict" else END.replace(day=3)
        other.raw_data = {
            "source": "torgi_gov_detail_json",
            "raw": {"lotStatus": "CLOSED" if case == "closed" else "APPLICATIONS_SUBMISSION"},
            "gis_exact_timing_v1": {"source_system": "torgi.gov.ru", "external_id": other.external_id,
                                    "kind": "minimum_price", "conflicts": [],
                                    "fields": {"application_start_at": other.application_start_at.isoformat(),
                                               "application_deadline": other.application_deadline.isoformat()}}}
        return other

    monkeypatch.setattr(TorgiGovClient, "fetch_lot_detail", fetch)
    worker = SimpleNamespace(session_factory=factory, deadline=time.monotonic()+80, limit_per_source=2,
                             _raise_if_stalled=lambda run: None, _await_with_lease_heartbeat=lambda run, task: task)
    asyncio.run(refresh_missing(worker, "run", missing, lambda db, src: case == "paused", save))
    assert len(calls) == int(case != "paused")
    with factory() as db:
        row = db.scalars(select(SourceLot)).one()
        assert row.application_start_at is None
        assert source_auction_date(row, "application_start_at") == (END.replace(day=2) if case == "valid" else None)
