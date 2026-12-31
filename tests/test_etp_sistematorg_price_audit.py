"""Sistematorg price diagnosis is read-only and does not infer multi-lot values."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from bankrotai.services.etp_sistematorg_price_audit import audit_price_evidence


class FakeConnector:
    def __init__(self):
        self.detail_ids = []

    async def search(self, _filters):
        return SimpleNamespace(items=[
            SimpleNamespace(external_id="sistematorg.com:1",
                            raw_data={"reported_trade_lots": 2}),
            SimpleNamespace(external_id="sistematorg.com:2",
                            raw_data={"reported_trade_lots": 1}),
            SimpleNamespace(external_id="sistematorg.com:3",
                            raw_data={"reported_trade_lots": None}),
        ])

    async def fetch_lot(self, external_id):
        self.detail_ids.append(external_id)
        return SimpleNamespace(start_price=1_200_000, current_price=None)


def test_probe_only_requests_single_lot_detail_and_does_not_write():
    connector = FakeConnector()
    result = asyncio.run(audit_price_evidence(connector=connector))
    assert connector.detail_ids == ["sistematorg.com:2"]
    assert result["catalogue_trade_rows"] == 3
    assert result["multiple_or_unknown_lots"] == 2
    assert result["single_lot_detail_with_labelled_price"] == 1
    assert result["production_database_writes"] == 0
    assert result["archival_allowed"] is False
    assert result["coverage_complete"] is False


@pytest.mark.parametrize("limit, delay", [(0, 1), (21, 1), (1, 0.1)])
def test_probe_rejects_unsafe_budgets(limit, delay):
    with pytest.raises(ValueError):
        asyncio.run(audit_price_evidence(
            connector=FakeConnector(), max_details=limit, delay_seconds=delay,
        ))


def test_legacy_procedure_report_does_not_alias_even_a_single_lot():
    from bankrotai.services.etp_sistematorg_price_audit import inspect_legacy_procedure_html
    html = ("Всего лотов: 1. "
            "Лот № 1: Земельный участок "
            "Номер лота: 1 Наименование имущества: Земельный участок "
            "Начальная цена: 10 994 000.00 руб. "
            "Статус торгов: Торги приостановлены").encode()
    result = inspect_legacy_procedure_html(legacy_external_id="sistematorg.com:32968", html=html)
    assert not result["alias_verified"]
    assert result["production_database_writes"] == 0
    assert result["candidates"][0]["external_id"] == "sistematorg.com:32968:1"
    assert result["candidates"][0]["start_price"] == 10994000
    assert result["candidates"][0]["auction_status"] == "paused"
    with pytest.raises(ValueError):
        inspect_legacy_procedure_html(legacy_external_id="sistematorg.com:32968:1", html=html)


def test_match_legacy_candidate_requires_historical_identity_and_unique_cadastral_evidence():
    from copy import deepcopy
    from bankrotai.services.etp_sistematorg_price_audit import match_legacy_candidate
    legacy = "sistematorg.com:32968"
    exact = legacy + ":1"
    url = "https://sistematorg.com/trade_view.php?trade_nid=32968"
    cad = "76:12:0000123:456"
    row = {"external_id": exact, "category": "land", "cadastral_number": cad,
           "cadastral_numbers": [cad], "individual_identity_verified": True,
           "declared_detail_lot_count": 1, "observed_detail_lot_count": 1}
    report = {"source": "sistematorg.com", "legacy_external_id": legacy, "source_url": url, "candidates": [row]}
    historical = {"source_system": "sistematorg.com", "external_id": legacy, "source_url": url,
                  "category": "land", "cadastral_number": cad, "cadastral_numbers": [cad],
                  "cadastral_number_verified": True, "raw_data": {"trade_id": "32968", "lot_id": "1",
                   "individual_lot_identity_verified": True, "per_lot_detail_verified": True,
                   "declared_detail_lot_count": 1, "observed_detail_lot_count": 1}}
    result = match_legacy_candidate(report, historical, existing_exact_ids=set())
    assert result["candidate_external_id"] == exact and result["status"] == "candidate_for_review"
    assert result["alias_verified"] is False and result["production_database_writes"] == 0
    assert match_legacy_candidate(report, historical, existing_exact_ids={exact})["reason"] == "exact_identity_already_exists"
    for field in ("cadastral_number_verified", "source_url", "raw_data"):
        bad = deepcopy(historical)
        bad.pop(field)
        assert match_legacy_candidate(report, bad, existing_exact_ids=set())["status"] == "unresolved"
    ambiguous = deepcopy(report)
    ambiguous["candidates"].append(dict(row, external_id=legacy + ":2"))
    assert match_legacy_candidate(ambiguous, historical, existing_exact_ids=set())["status"] == "unresolved"
    foreign = deepcopy(report)
    foreign["candidates"][0]["external_id"] = "sistematorg.com:999:1"
    assert match_legacy_candidate(foreign, historical, existing_exact_ids=set())["status"] == "unresolved"
