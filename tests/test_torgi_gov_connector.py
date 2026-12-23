from __future__ import annotations

import asyncio

import requests

from bankrotai.connectors.registry.torgi_gov import TorgiGovConnector
from bankrotai.scraper_contracts import TorgiGovSearchFilters


def test_gis_connector_paginates_root_categories_independently() -> None:
    connector = TorgiGovConnector()
    calls: list[tuple[str | None, int, int]] = []

    def fake_search(filters):
        calls.append((filters.category_code, filters.page, filters.page_size))
        total_pages = 2 if filters.category_code == "903" else 1
        return [], {"has_more": filters.page < total_pages, "total_pages": total_pages}

    for client in connector._batch_clients:
        client.search_lots = fake_search
    filters = TorgiGovSearchFilters(category_code="903,7,2", page=1, page_size=100)

    async def exercise() -> list[dict]:
        metadata = []
        cursor = None
        while True:
            page = await connector.search(filters, cursor)
            metadata.append(page.metadata)
            if page.next_cursor is None:
                break
            cursor = page.next_cursor
        return metadata

    metadata = asyncio.run(exercise())

    assert sorted(calls) == sorted([
        ("903", 1, 100),
        ("903", 2, 100),
        ("8", 1, 100),
        ("9", 1, 100),
        ("10", 1, 100),
        ("11", 1, 100),
        ("12", 1, 100),
        ("2", 1, 100),
    ])
    assert sum(item["pages_fetched"] for item in metadata) == 8
    assert {
        group: sum(item["category_pages"].get(group, 0) for item in metadata)
        for group in ("903", "7", "2")
    } == {"903": 2, "7": 5, "2": 1}


def test_gis_connector_keeps_legacy_single_category_cursor() -> None:
    connector = TorgiGovConnector()
    calls = []

    def fake_search(filters):
        calls.append((filters.category_code, filters.page))
        return [], {"has_more": filters.page == 1}

    connector.client.search_lots = fake_search
    filters = TorgiGovSearchFilters(category_code="2", page=1)

    first = asyncio.run(connector.search(filters))
    second = asyncio.run(connector.search(filters, first.next_cursor))

    assert first.next_cursor == "2"
    assert second.next_cursor is None
    assert calls == [("2", 1), ("2", 2)]

def test_gis_connector_retries_transient_connection_abort() -> None:
    connector = TorgiGovConnector(concurrency=1, requests_per_second=1000)
    attempts = 0

    def flaky_search(filters):
        nonlocal attempts
        attempts += 1
        if attempts < 5:
            raise requests.ConnectionError(
                "('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))"
            )
        return [], {"has_more": False, "total_pages": 1}

    connector._batch_clients[0].search_lots = flaky_search
    filters = TorgiGovSearchFilters(category_code="2", page=1)

    results = connector._run_jobs(filters, [("2", "2", 1)])

    assert results == [([], {"has_more": False, "total_pages": 1})]
    assert attempts == 5


def test_gis_connector_does_not_retry_non_transient_error() -> None:
    connector = TorgiGovConnector(concurrency=1, requests_per_second=1000)
    attempts = 0

    def broken_search(filters):
        nonlocal attempts
        attempts += 1
        raise ValueError("invalid response payload")

    connector._batch_clients[0].search_lots = broken_search
    filters = TorgiGovSearchFilters(category_code="2", page=1)

    try:
        connector._run_jobs(filters, [("2", "2", 1)])
    except ValueError as exc:
        assert str(exc) == "invalid response payload"
    else:
        raise AssertionError("non-transient connector failure must propagate")

    assert attempts == 1

def test_gis_connector_exposes_bounded_exact_id_detail_without_auto_enrichment() -> None:
    connector = TorgiGovConnector()
    sentinel = object()
    calls = []

    def fake_fetch(external_id):
        calls.append(external_id)
        return sentinel

    connector.client.fetch_lot_detail = fake_fetch
    result = asyncio.run(connector.fetch_lot("torgi_gov:21000004710000027207_1"))

    assert result is sentinel
    assert calls == ["torgi_gov:21000004710000027207_1"]
    assert "detail" in connector.capabilities
    assert "detail_enrichment" not in connector.capabilities



def test_gis_explicit_count_proof_is_independent_of_overlap_or_terminal_flag() -> None:
    """Use actual API normalization; per-category count proof must match raw IDs."""
    def raw_lot(identifier):
        return {"id": identifier, "lotName": "Земельный участок", "categoryCode": "903",
                "lotStatus": "PUBLISHED", "priceMin": 100}

    async def exercise(first_total, second_total, second_ids):
        connector = TorgiGovConnector(concurrency=1, requests_per_second=1000)

        def mock(params):
            page = int(params["page"])
            if params["catCode"] == "2":
                return {"content": [], "totalElements": 0, "totalPages": 0, "number": 0, "last": True}
            ids = ["A", "B"] if page == 0 else second_ids
            result = {"content": [raw_lot(value) for value in ids], "totalPages": 2,
                      "number": page, "last": page == 1}
            total = first_total if page == 0 else second_total
            if total is not None:
                result["totalElements"] = total
            return result

        for client in connector._batch_clients:
            client._request_json = mock
        filters = TorgiGovSearchFilters(category_code="903,2", page_size=2)
        first = await connector.search(filters)
        second = await connector.search(filters, first.next_cursor)
        assert second.next_cursor is None
        assert not connector.safe_for_reconciliation
        return first, second

    for first_total, second_total, ids, expected_issue in (
        (3, 4, ["C", "D"], "advertised_total_changed"),
        (4, 4, ["C"], "terminal_unique_count_mismatch"),
        (4, 4, ["C", "C"], "terminal_unique_count_mismatch"),
        (4, 4, ["C", "D"], None),
        (None, None, ["C", "D"], None),  # preserve legacy explicit terminal semantics
    ):
        first, second = asyncio.run(exercise(first_total, second_total, ids))
        evidence = second.metadata["page_manifest"][0]
        assert evidence["count_proof_issue"] == expected_issue
        assert evidence["advertised_total"] == second_total
        if second_total is not None:
            assert evidence["unique_ids_seen"] == 2 + len(set(ids))
        assert second.metadata["catalogue_pagination"] == ("unknown" if expected_issue else "terminal")
        assert first.metadata["page_manifest"][-1]["category"] == "2"
        assert first.metadata["page_manifest"][-1]["advertised_total"] == 0
        assert first.metadata["page_manifest"][-1]["unique_ids_seen"] == 0
        assert {lot.external_id for lot in second.items} == {f"torgi_gov:{value}" for value in ids}


def test_gis_offset_repair_never_certifies_an_overlapping_catalogue() -> None:
    """A stable-looking boundary replay cannot retroactively prove the original offset walk."""
    connector = TorgiGovConnector(concurrency=1, requests_per_second=1000)
    observed = {}

    def mock(params):
        category = params["catCode"]
        page = int(params["page"])
        if category == "2":
            return {"content": [], "totalElements": 0, "totalPages": 0, "number": 0, "last": True}
        key = (category, page)
        observed[key] = observed.get(key, 0) + 1
        ids = ["A", "B"] if page == 0 else (["B", "C"] if observed[key] == 1 else ["C", "D"])
        return {"content": [{"id": value, "lotName": "Земельный участок", "categoryCode": "903",
                            "lotStatus": "PUBLISHED", "priceMin": 100} for value in ids],
                "totalElements": 4, "totalPages": 2, "number": page, "last": page == 1}

    for client in connector._batch_clients:
        client._request_json = mock

    async def exercise():
        filters = TorgiGovSearchFilters(category_code="903,2", page_size=2)
        pages, cursor = [], None
        while True:
            batch = await connector.search(filters, cursor)
            pages.append(batch)
            cursor = batch.next_cursor
            if cursor is None:
                return pages

    first, affected, repair_first, repair_last = asyncio.run(exercise())
    assert first.metadata["catalogue_pagination"] == "more"
    receipt = affected.metadata["page_manifest"][0]
    assert receipt["boundary_overlap"] and not receipt["repair"]
    assert affected.metadata["catalogue_pagination"] == "unknown"
    assert all(batch.metadata["page_manifest"][0]["repair"] for batch in (repair_first, repair_last))
    assert all(batch.metadata["catalogue_pagination"] == "unknown" for batch in (repair_first, repair_last))
    assert repair_last.next_cursor is None
    assert observed == {("903", 0): 2, ("903", 1): 2}
