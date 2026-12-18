from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from bankrotai.services import etp_parser_checklist as checklist


@pytest.fixture(autouse=True)
def allow_synthetic_provider_access(monkeypatch):
    monkeypatch.setattr(checklist, "source_access_block_reason", lambda _source: None)



def _lot(source: str, ident: str = "lot-1", **overrides):
    data = dict(
        external_id=ident,
        source_system=source,
        start_price=100_000.0,
        current_price=None,
        auction_status="active",
        category="land",
        detail_level="search",
    )
    data.update(overrides)
    return SimpleNamespace(**data)


class FakeConnector:
    capabilities = frozenset({"search", "fetch_lot"})

    def __init__(self, source: str):
        self.source = source
        self.calls = 0

    async def search(self, _filters, _cursor=None):
        self.calls += 1
        return SimpleNamespace(
            items=[_lot(self.source, f"lot-{self.calls}")],
            next_cursor=None,
            metadata={},
        )

    async def fetch_lot(self, external_id: str):
        return _lot(self.source, external_id, detail_level="detail")



def test_missing_detail_capability_is_not_false_failure(monkeypatch):
    class ListingOnly(FakeConnector):
        capabilities = frozenset({"search"})

    monkeypatch.setattr(
        checklist, "_connector", lambda source: (ListingOnly(source), object())
    )
    result = asyncio.run(checklist.diagnose_source("etpu.ru", access_guard=lambda _source: None))
    assert result["stages"]["individual_detail"]["state"] == checklist.NOT_APPLICABLE
    assert result["stages"]["detail_identity"]["state"] == checklist.NOT_APPLICABLE
    assert result["first_failure"] is None



def test_detail_identity_mismatch_never_counts_as_pass(monkeypatch):
    class WrongIdentity(FakeConnector):
        async def fetch_lot(self, _external_id: str):
            return _lot(self.source, "wrong-id", detail_level="detail")

    monkeypatch.setattr(
        checklist, "_connector", lambda source: (WrongIdentity(source), object())
    )
    result = asyncio.run(checklist.diagnose_source("etpu.ru", access_guard=lambda _source: None))
    assert result["stages"]["detail_identity"]["state"] == checklist.FAIL
    assert result["stages"]["individual_detail"]["state"] != checklist.PASS
    assert result["first_failure"]["stage"] == "detail_identity"



def test_terminal_page_with_next_cursor_fails_closed(monkeypatch):
    class Contradiction(FakeConnector):
        async def search(self, _filters, _cursor=None):
            return SimpleNamespace(
                items=[_lot(self.source)],
                next_cursor="2",
                metadata={"source_end_verified": True},
            )

    monkeypatch.setattr(
        checklist, "_connector", lambda source: (Contradiction(source), object())
    )
    result = asyncio.run(checklist.diagnose_source("etpu.ru"))
    assert result["stages"]["last_page_proven"]["state"] == checklist.FAIL
    assert result["first_failure"]["category"] == "terminal_page_has_next_cursor"



def test_partial_detail_success_is_never_green(monkeypatch):
    class PartiallyBroken(FakeConnector):
        async def search(self, _filters, _cursor=None):
            return SimpleNamespace(
                items=[_lot(self.source, "lot-1"), _lot(self.source, "lot-2")],
                next_cursor=None,
                metadata={},
            )

        async def fetch_lot(self, external_id: str):
            if external_id == "lot-2":
                raise ValueError("broken detail")
            return _lot(self.source, external_id, detail_level="detail")

    monkeypatch.setattr(
        checklist, "_connector", lambda source: (PartiallyBroken(source), object())
    )
    result = asyncio.run(checklist.diagnose_source("etpu.ru", detail_probes=2, access_guard=lambda _source: None))
    assert result["stages"]["individual_detail"]["state"] == checklist.FAIL
    assert result["stages"]["individual_detail_price"]["state"] == checklist.NOT_TESTED
    assert result["stages"]["individual_detail_status"]["state"] == checklist.NOT_TESTED


def test_complete_registry_in_priority_order_without_omitting_legacy_etp():
    from bankrotai.connectors.registry import connector_registry

    sources = checklist.registered_source_ids()
    assert sources[:5] == ("torgi.gov.ru", "torgi-russia.ru", "bidexpert.ru", "lot-online.ru", "tbankrot.ru")
    assert set(sources) == set(connector_registry.source_ids())
    assert len(sources) == len(set(sources))
    assert set(checklist.source_ids()) <= set(sources)
    assert "fedresurs.ru" in sources


def test_gis_and_bidexpert_detail_alias_reaches_exact_fetch(monkeypatch):
    class DetailAlias(FakeConnector):
        capabilities = frozenset({"search", "detail"})

        def __init__(self, source):
            super().__init__(source)
            self.details = []

        async def fetch_lot(self, external_id):
            self.details.append(external_id)
            return await super().fetch_lot(external_id)

    connectors = {}

    def open_connector(source):
        connector = DetailAlias(source)
        connectors[source] = connector
        return connector, object()

    monkeypatch.setattr(checklist, "_connector", open_connector)
    for source in ("torgi.gov.ru", "bidexpert.ru"):
        result = asyncio.run(checklist.diagnose_source(source, max_pages=1))
        assert connectors[source].details == ["lot-1"]
        assert result["stages"]["detail_identity"]["state"] == checklist.PASS


def test_in_place_enrichment_cannot_change_identity_without_detection(monkeypatch):
    class MutatingEnrichment(FakeConnector):
        capabilities = frozenset({"search", "detail_enrichment"})

        async def enrich_lot(self, lot):
            lot.external_id = "other-lot"
            lot.detail_level = "detail"
            return lot

    monkeypatch.setattr(checklist, "_connector", lambda source: (MutatingEnrichment(source), object()))
    result = asyncio.run(checklist.diagnose_source("torgi-russia.ru", max_pages=1))
    assert result["stages"]["detail_identity"]["state"] == checklist.FAIL
    assert result["first_failure"]["category"] == "detail_lot_identity_mismatch"


def test_blocked_core_source_never_constructs_connector(monkeypatch):
    def forbidden(_source):
        raise AssertionError("constructor must not run when operator has paused a source")

    monkeypatch.setattr(checklist, "_connector", forbidden)
    result = asyncio.run(checklist.diagnose_source("tbankrot.ru", access_guard=lambda _: "operator_paused"))
    assert result["stages"]["transport"]["state"] == checklist.BLOCKED
    assert result["first_failure"]["block_reason"] == "operator_paused"
    assert result["database_writes"] == result["map_writes"] == 0



@pytest.mark.parametrize("value", [0, -100, True, "NaN", "Infinity"])
def test_diagnostic_cannot_pass_on_a_non_price(value):
    assert not checklist._has_price(_lot("bidexpert.ru", start_price=value))


def test_inline_detail_is_reused_without_replaying_a_whole_catalogue(monkeypatch):
    class InlineAudit:
        async def audit_sample(self, *, detail, before_request):
            before_request()
            assert detail
            before_request()
            return SimpleNamespace(next_cursor="2", items=[_lot("alfalot.ru", detail_level="detail")],
                                   metadata={"audit_catalogue_rows": 20, "audit_candidate_count": 4,
                                             "audit_detail_observed": True, "audit_detail_external_id": "lot-1"})

    monkeypatch.setattr(checklist, "_connector", lambda _: (InlineAudit(), object()))
    calls = []
    result = asyncio.run(checklist.diagnose_source(
        "alfalot.ru", access_guard=lambda source: calls.append(source)))
    assert calls == ["alfalot.ru"] * 3
    assert result["pages_checked"] == result["sample_lots"] == 1
    assert result["catalogue_rows_observed"] == 20
    assert result["stages"]["individual_detail"]["state"] == checklist.PASS
    assert result["stages"]["last_page_proven"]["state"] == checklist.NOT_TESTED


def test_inline_audit_cannot_claim_an_unbound_detail(monkeypatch):
    class UnboundAudit:
        async def audit_sample(self, **_options):
            return SimpleNamespace(next_cursor=None, items=[_lot("fabrikant.ru", detail_level="detail")],
                                   metadata={"audit_catalogue_rows": 4, "audit_candidate_count": 1,
                                             "audit_detail_observed": True, "audit_detail_external_id": "sibling"})

    monkeypatch.setattr(checklist, "_connector", lambda _: (UnboundAudit(), object()))
    result = asyncio.run(checklist.diagnose_source("fabrikant.ru"))
    assert result["stages"]["detail_identity"]["state"] == checklist.FAIL
    assert result["stages"]["individual_detail_price"]["state"] != checklist.PASS
