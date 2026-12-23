from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from bankrotai.connectors.etp_sources import alfalot
from bankrotai.connectors.etp_sources.alfalot_audit import canonical_lot_url
from bankrotai.connectors.registry import connector_registry
from bankrotai.db import LotSyncRun, LotSyncSourceRun, utc_now
from bankrotai.services.ingestion_incremental import apply_page_metadata, checkpoint_payload
from bankrotai.services.ingestion_models import SourceSyncResult
from bankrotai.services.reliability import reliability_sources
from test_reliability_source_inventory import _isolate_source_registry, _sessions


def row(index, title="Право требования задолженности"):
    uid = f"test-{index}"
    return {"uuid": uid, "lotLink": canonical_lot_url("LT:" + uid),
            "type": "DEBTOR_SALE", "identifier": "12345678AA", "lotNumber": index + 1,
            "title": title}


def page(rows, total):
    rows = list(rows)
    return SimpleNamespace(json=lambda: {"list": rows, "totalCount": total, "count": len(rows)},
                           url=alfalot.API_URL)


def connector(monkeypatch, responses):
    client = connector_registry.create("alfalot.ru")
    responses = iter(responses)
    monkeypatch.setattr(client, "_request", lambda _: next(responses))
    return client


def test_catalogue_proof_is_only_terminal_and_counts_every_raw_id(monkeypatch):
    client = connector(monkeypatch, [page([row(i) for i in range(20)], 21), page([row(20)], 21)])
    first = asyncio.run(client.search({}))
    assert first.next_cursor == "2"
    assert first.metadata["source_scope"] is None
    final = asyncio.run(client.search({}, first.next_cursor))
    assert final.next_cursor is None
    assert final.metadata["source_scope"] == alfalot.PROVEN_CATALOGUE_SCOPE
    assert final.metadata["progress_current"] == final.metadata["progress_total"] == 21
    assert final.metadata["safe_for_archival"] is False
    assert not client.safe_for_reconciliation


def test_zero_returned_raw_rows_is_proven_by_provider_total(monkeypatch):
    client = connector(monkeypatch, [page([], 0)])
    final = asyncio.run(client.search({}))
    assert final.metadata["source_scope"] == alfalot.PROVEN_CATALOGUE_SCOPE
    assert final.metadata["terminal_verified"] is True


@pytest.mark.parametrize("reason", ["changed_total", "unknown", "mixed", "repeat", "resumed"])
def test_scope_rejects_incomplete_or_unclassified_raw_walk(monkeypatch, reason):
    total = 22 if reason == "changed_total" else 21
    first_rows = [row(i) for i in range(20)]
    if reason == "unknown":
        first_rows[0] = row(0, "Имущество")
    if reason == "mixed":
        first_rows[0] = row(0, "Оборудование и здание")
    last_rows = [row(20)]
    if reason == "repeat":
        last_rows = [row(0)]
    client = connector(monkeypatch, [page(first_rows, total), page(last_rows, 21)]
                       if reason != "resumed" else [page(last_rows, 21)])
    if reason == "resumed":
        final = asyncio.run(client.search({}, "2"))
    else:
        first = asyncio.run(client.search({}))
        if reason == "repeat":
            with pytest.raises(alfalot.SourceSchemaError, match="repeated individual"):
                asyncio.run(client.search({}, first.next_cursor))
            return
        final = asyncio.run(client.search({}, first.next_cursor))
    assert final.metadata["source_scope"] is None


def test_unverified_detail_status_is_not_a_complete_scope(monkeypatch):
    client = connector(monkeypatch, [page([row(0, "Квартира")], 1)])
    detail = SimpleNamespace(raw_data={"detail_identity_verified": True})
    async def fetch(_):
        return detail
    monkeypatch.setattr(client, "fetch_lot", fetch)
    monkeypatch.setattr(alfalot, "is_sale_real_estate_lot", lambda _: True)
    final = asyncio.run(client.search({}))
    assert len(final.items) == 1
    assert final.metadata["source_scope"] is None


@pytest.mark.parametrize(("overrides", "pages", "age", "expected"), [
    ({}, 2, 1, True),
    ({"source_scope": None}, 2, 1, False),
    ({"progress_current": 20}, 2, 1, False),
    ({"full_walk_requested": False}, 2, 1, False),
    ({"review_pending": 1}, 2, 1, False),
    ({"quarantined_records": 1}, 2, 1, False),
    ({"resumed_from_run_id": "old"}, 2, 1, False),
    ({"connector_checkpoint": {"page": 2}}, 2, 1, False),
    ({}, 1, 1, False),
    ({}, 2, 15, False),
])
def test_only_fresh_explicit_scope_counts_as_green_not_archival(monkeypatch, overrides, pages, age, expected):
    source = "alfalot.ru"
    _isolate_source_registry(monkeypatch, configured=(source,), registered=(source,))
    result = SourceSyncResult(source, status="success", phase="complete", full_walk_requested=True,
                              catalogue_end_reached=True, progress_current=21, progress_total=21)
    apply_page_metadata(result, {"source_scope": alfalot.PROVEN_CATALOGUE_SCOPE}, None)
    receipt = checkpoint_payload(result)
    assert receipt["source_scope"] == alfalot.PROVEN_CATALOGUE_SCOPE
    with _sessions()() as session:
        now = utc_now() - timedelta(hours=age)
        session.add(LotSyncRun(id="catalogue", trigger_type="scheduled_incr", status="success",
                              created_at=now, started_at=now, finished_at=now))
        session.flush()
        session.add(LotSyncSourceRun(sync_run_id="catalogue", source_system=source,
                    status="success", started_at=now, finished_at=now, pages_scanned=pages,
                    complete_source_run=False, checkpoint_json={**receipt, **overrides}))
        session.commit()
        health = reliability_sources(session)
        source_row = next(v for v in health["items"] if v["canonical_id"] == source)
        assert bool(health["healthy"]) is expected
        assert source_row["acceptance_catalogue_fresh"] is expected
        assert source_row["last_complete_success_at"] is None
        assert source_row["coverage_status"] == "missing"
