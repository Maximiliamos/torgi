"""Regression cases from the nationwide catalogue walk."""
import asyncio
from types import SimpleNamespace

import pytest

from bankrotai.connectors.etp_sources.common import SourceAccessError, SourceSchemaError
from bankrotai.connectors.etp_sources.pagination import page_evidence
from bankrotai.connectors.registry.torgi_gov import TorgiGovConnector
from bankrotai.services.detail_freshness import refresh_detail_evidence
from bankrotai.services.ingestion_models import SourceSyncResult
from bankrotai.services.ingestion_quarantine import quarantine_detail_error
from bankrotai.services.source_resilience import classify_source_error
from test_gis_batch_persistence import make_lot


@pytest.mark.parametrize("source", ["arbbitlot.ru", "centerr.ru", "etpu.ru"])
def test_double_grid_pager_requires_agreement(source):
    pager = """<table><tr><td class="pager"><span>Страницы:</span>
      <a href="javascript:__doPostBack('grid$ctl1','')">&lt;&lt;</a>
      <a href="javascript:__doPostBack('grid$ctl2','')">25</a><span>26</span></td></tr></table>"""
    assert page_evidence(source, pager * 2, 26, None, None, 9) == "terminal"
    for other in (pager.replace("25", "27"), pager.replace("26", "25"),
                  pager.replace("</td>", "<a>&gt;&gt;</a></td>"), pager.replace("__doPostBack", "bad")):
        assert page_evidence(source, pager + other, 26, None, None, 9) == "unknown"


def test_recover_shifted_gis_boundary_once_without_claiming_completeness(monkeypatch):
    client = TorgiGovConnector()
    calls = []

    def fetch(filters, jobs):
        calls.extend(jobs)
        return [([SimpleNamespace(external_id=str(len(calls)) + str(n))], {
            "page_number": n - 1, "total_pages": 2, "has_more": n == 1,
            "raw_page_signature": str(n), "raw_page_identities": ["overlap", str(n)],
            "catalogue_pagination": "more" if n == 1 else "terminal",
        }) for _, _, n in jobs]

    monkeypatch.setattr(client, "_run_jobs", fetch)
    first = client._search_batch(None, [("7", "9")], None)
    second = client._search_batch(None, [], first.next_cursor)
    assert second.next_cursor and second.metadata["catalogue_pagination"] == "unknown"
    repair = client._search_batch(None, [], second.next_cursor)
    assert [j[-1] for j in calls] == [1, 2, 1, 2]
    assert not repair.next_cursor and len(repair.items) == 2
    assert all(sub["repair"] for sub in repair.metadata["page_manifest"])
    assert repair.metadata["catalogue_pagination"] == "unknown"


def test_access_limit_stops_waiting_detail_requests():
    calls = []

    async def enrich(lot):
        calls.append(lot.external_id)
        raise SourceAccessError("utpl.ru: provider returned HTTP 429")

    async def check():
        signal = asyncio.Event()
        client = SimpleNamespace(enrich_lot=enrich)
        for error in (SourceAccessError, RuntimeError):
            with pytest.raises(error):
                await refresh_detail_evidence(make_lot("123"), client, asyncio.Semaphore(1), signal)
        assert len(calls) == 1

    asyncio.run(check())


def test_retry_network_only_and_isolate_invalid_offer():
    assert classify_source_error("M-ETS detail network failure; no source reconciliation").retryable
    result = SourceSyncResult("etp-profit.ru")
    assert quarantine_detail_error(result, make_lot("123"), SourceSchemaError("Invalid Profit schedule row"))
    assert not quarantine_detail_error(result, make_lot("123"), SourceAccessError("HTTP 403"))
    assert result.quarantined_records == 1


def test_long_walk_starts_early_ignoring_exact_card_checks():
    from datetime import timedelta
    from bankrotai.db import LotSyncRun, LotSyncSourceRun, utc_now
    from bankrotai.services.scheduled_ingestion_modes import longest_walks_first
    from test_gis_batch_persistence import sessions

    now = utc_now()
    specs = tuple(SimpleNamespace(source_id=s) for s in ("a", "b", "c"))
    with sessions()() as session:
        for i, (trigger, source) in enumerate((("manual_full", "c"), ("auction_dates", "b"))):
            session.add(LotSyncRun(id=str(i), trigger_type=trigger, status="failed"))
            session.flush()
            session.add(LotSyncSourceRun(sync_run_id=str(i), source_system=source, status="failed",
                                         started_at=now - timedelta(hours=i+1), finished_at=now))
        session.flush()
        assert [s.source_id for s in longest_walks_first(session, specs)] == ["c", "a", "b"]
