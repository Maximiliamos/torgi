"""Read-only ETP diagnostic stage checklist regression tests."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from bankrotai.services import etp_parser_checklist as checklist


@pytest.fixture(autouse=True)
def allow_synthetic_provider_access(monkeypatch):
    monkeypatch.setattr(checklist, "source_access_block_reason", lambda _source: None)



def _lot(source: str, ident: str = "lot-1", **overrides):
    data = {
        "source_system": source,
        "external_id": ident,
        "start_price": 120000.0,
        "current_price": None,
        "auction_status": "active",
        "category": "land",
    }
    data.update(overrides)
    return SimpleNamespace(**data)


class FakeConnector:
    capabilities = frozenset({"search", "fetch_lot"})

    def __init__(self, source: str, *, broken_second: bool = False,
                 duplicate: bool = False):
        self.source = source
        self.broken_second = broken_second
        self.duplicate = duplicate
        self.session = SimpleNamespace(close=lambda: None)

    async def search(self, filters, cursor=None):
        if cursor is None:
            return SimpleNamespace(
                items=[_lot(self.source)],
                next_cursor="2",
                metadata={"complete_source_inventory": False},
            )
        if self.broken_second:
            raise ValueError("changed listing schema")
        return SimpleNamespace(
            items=[_lot(self.source, "lot-1" if self.duplicate else "lot-2")],
            next_cursor=None,
            metadata={"complete_source_inventory": False},
        )

    async def fetch_lot(self, external_id):
        return _lot(self.source, external_id, detail_level="detail")


def test_registry_exactly_22_including_lot_online():
    sources = checklist.source_ids()
    assert len(sources) == 22
    assert len(set(sources)) == 22
    assert "lot-online.ru" in sources


def test_live_sample_exposes_unknown_terminal_page_without_claiming_import(monkeypatch):
    source = "etpu.ru"
    monkeypatch.setattr(
        checklist, "_connector",
        lambda s: (FakeConnector(s), object()),
    )
    result = asyncio.run(checklist.diagnose_source(
        source, pause_seconds=1.0, access_guard=lambda _source: None,
    ))
    stages = result["stages"]
    assert result["pages_checked"] == 2
    assert result["sample_lots"] == 2
    assert stages["pagination_next"]["state"] == checklist.PASS
    assert stages["last_page_proven"]["state"] == checklist.NOT_TESTED
    assert stages["individual_detail"]["state"] == checklist.PASS
    assert stages["detail_identity"]["state"] == checklist.PASS
    assert stages["cookie_or_tutorial_modal"]["state"] == checklist.NOT_APPLICABLE
    assert result["production_approved"] is False
    assert result["database_writes"] == result["map_writes"] == 0


def test_second_page_failure_records_exact_stage_and_page(monkeypatch):
    monkeypatch.setattr(
        checklist, "_connector",
        lambda s: (FakeConnector(s, broken_second=True), object()),
    )
    item = asyncio.run(checklist.diagnose_source("etpu.ru", access_guard=lambda _source: None))
    assert item["first_failure"]["stage"] == "pagination_next"
    assert item["first_failure"]["page"] == 2
    assert item["stages"]["pagination_next"]["state"] == checklist.FAIL


def test_cross_page_duplicate_rejected(monkeypatch):
    monkeypatch.setattr(
        checklist, "_connector",
        lambda s: (FakeConnector(s, duplicate=True), object()),
    )
    item = asyncio.run(checklist.diagnose_source("etpu.ru"))
    assert item["first_failure"]["stage"] == "stable_lot_ids"
    assert item["stages"]["stable_lot_ids"]["state"] == checklist.FAIL


def test_blocked_profile_does_not_attempt_network(monkeypatch):
    def should_not_connect(_source):
        raise AssertionError("blocked profile must not make a request")
    monkeypatch.setattr(checklist, "_connector", should_not_connect)
    item = asyncio.run(checklist.diagnose_source("rts-tender.ru"))
    assert item["stages"]["transport"]["state"] == checklist.BLOCKED
    assert item["sample_lots"] == 0
    assert item["database_writes"] == 0


def test_bounded_args_reject_unsafe_scan():
    for kwargs in ({"max_pages": 3}, {"detail_probes": 3}, {"pause_seconds": 0}):
        try:
            asyncio.run(checklist.diagnose_source("etpu.ru", **kwargs))
            assert False, kwargs
        except ValueError:
            pass


def test_fast_source_is_bounded_without_terminal_requirement():
    from bankrotai.services.ingestion import (
        default_source_specs, fast_source_specs,
    )
    full = next(x for x in default_source_specs()
                if x.source_id == "torgi-russia.ru")
    fast = next(x for x in fast_source_specs(gis_publish_date_from="2026-11-01")
                if x.source_id == "torgi-russia.ru")
    assert full.require_source_end is True
    assert full.reconcile_missing is False
    assert fast.max_batches == 1
    assert fast.require_source_end is False
    assert fast.reconcile_missing is False


def test_diagnose_all_progress_includes_per_stage_state(monkeypatch, capsys):
    monkeypatch.setattr(
        checklist, "_connector",
        lambda source: (FakeConnector(source, broken_second=True), object()),
    )
    result = asyncio.run(checklist.diagnose_all(
        ("etpu.ru",), max_pages=2, detail_probes=0, pause_seconds=1.0,
    ))
    import json
    line = capsys.readouterr().out.strip().splitlines()[-1]
    progress = json.loads(line)
    assert progress["source"] == "etpu.ru"
    assert progress["failure"]["stage"] == "pagination_next"
    assert progress["stage_states"]["pagination_next"] == checklist.FAIL
    assert progress["pages_checked"] == 1
    assert progress["sample_lots"] == 1
    assert result["database_writes"] == result["map_writes"] == 0


def test_sberbank_filtered_page_can_advance_to_property_without_claiming_terminal(monkeypatch):
    class FilteredFirst(FakeConnector):
        async def search(self, filters, cursor=None):
            if cursor is None:
                return SimpleNamespace(items=[],next_cursor='2',metadata={
                    'api_total_is_source_end':True,'terminal_page':18})
            return await super().search(filters,cursor)
    monkeypatch.setattr(checklist,'_connector',lambda source:(FilteredFirst(source),object()))
    item=asyncio.run(checklist.diagnose_source('sberbank-ast.ru', access_guard=lambda _source: None))
    assert item['pages_checked']==2 and item['sample_lots']==1
    assert item['stages']['lot_discovery']['state']==checklist.PASS
    assert item['stages']['last_page_proven']['state']==checklist.NOT_TESTED
    assert item['first_failure'] is None


def test_empty_sberbank_page_without_source_count_proof_still_fails(monkeypatch):
    class Unproven(FakeConnector):
        async def search(self, filters, cursor=None):
            return SimpleNamespace(items=[],next_cursor='2',metadata={})
    monkeypatch.setattr(checklist,'_connector',lambda source:(Unproven(source),object()))
    item=asyncio.run(checklist.diagnose_source('sberbank-ast.ru'))
    assert item['first_failure']['category']=='empty_page'


def test_dynamic_source_gate_blocks_before_catalogue_request(monkeypatch):
    connector = FakeConnector("etpu.ru")
    monkeypatch.setattr(checklist, "_connector", lambda _source: (connector, object()))
    result = asyncio.run(checklist.diagnose_source(
        "etpu.ru", access_guard=lambda _source: "manual_pause",
    ))
    assert result["pages_checked"] == 0
    assert result["sample_lots"] == 0
    assert result["stages"]["transport"]["state"] == checklist.BLOCKED
    assert result["first_failure"]["category"] == "source_access_gate"
    assert result["first_failure"]["block_reason"] == "manual_pause"


def test_source_gate_is_rechecked_before_detail_request(monkeypatch):
    class CountingConnector(FakeConnector):
        detail_calls = 0

        async def search(self, filters, cursor=None):
            # Isolate the detail-stage gate: no next-page request should consume
            # the second guard check before the individual-detail probe.
            return SimpleNamespace(
                items=[_lot(self.source)],
                next_cursor=None,
                metadata={"complete_source_inventory": False},
            )

        async def fetch_lot(self, external_id):
            self.detail_calls += 1
            return await super().fetch_lot(external_id)

    connector = CountingConnector("etpu.ru")
    calls = {"count": 0}

    def guard(_source):
        calls["count"] += 1
        return None if calls["count"] == 1 else "circuit_open"

    monkeypatch.setattr(checklist, "_connector", lambda _source: (connector, object()))
    result = asyncio.run(checklist.diagnose_source(
        "etpu.ru", max_pages=1, access_guard=guard,
    ))
    assert result["pages_checked"] == 1
    assert connector.detail_calls == 0
    assert result["stages"]["individual_detail"]["state"] == checklist.BLOCKED
    assert result["first_failure"]["category"] == "source_access_gate"
