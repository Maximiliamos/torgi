from __future__ import annotations

import time
from dataclasses import replace

import pytest

from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector
from bankrotai.services import fedresurs_property_search as search


def lot(number, prefix="06"):
    return FedresursBiddingsConnector._normalize(
        "0bfb1414-f35a-4333-90b1-4cc43f356eee", {}, {},
        {"number": number, "tradeObject": f"Земельный участок, кадастровый номер {prefix}:04:0200003:{number}", "startPrice": 100},
    )


@pytest.fixture(autouse=True)
def reset_jobs():
    with search._LOCK:
        for job in search._JOBS.values():
            job.cancelled = True
        search._JOBS.clear()
    yield
    with search._LOCK:
        for job in search._JOBS.values():
            job.cancelled = True
        search._JOBS.clear()


def snapshot(**kwargs):
    return search.property_search_snapshot(region="Республика Ингушетия", search="", price_min=None, price_max=None, include_closed=False, page_size=15, cursor=kwargs.get("cursor"))


def test_asset_region_rejects_yakutia_despite_ingush_debtor_and_organizer():
    foreign = lot(1, "14")
    foreign.raw_data["card"] = {"debtor": {"region": "Республика Ингушетия"}}
    foreign.description += " Организатор торгов: Республика Ингушетия"
    assert search.asset_region_codes(foreign) == {"14"}
    assert search.asset_region_codes(lot(2)) == {"06"}
    unknown = replace(foreign, cadastral_number=None, raw_data={}, address=None,
                      description="Автомобиль. Организатор торгов: Республика Ингушетия")
    assert search.asset_region_codes(unknown) == set()


def test_provider_region_code_does_not_replace_property_code():
    class Client:
        def _get_regions(self):
            return [{"code": "6", "description": "Республика Ингушетия"},
                    {"code": "94", "description": "Луганская народная республика"}]
    assert search.resolve_property_region(Client(), "Республика Ингушетия").source_code == "6"
    assert search.resolve_property_region(Client(), "06").code == "06"
    assert search.resolve_property_region(Client(), "94").code == "81"


def test_aggregates_fifteen_lots_from_different_biddings_and_continues(monkeypatch):
    def batches(*_args):
        for number in range(1, 21):
            yield [lot(number)], 1, 0
    monkeypatch.setattr(search, "_lazy_batches", batches)
    items, meta = snapshot()
    deadline = time.monotonic() + 3
    while meta["search_state"] == "running" and time.monotonic() < deadline:
        time.sleep(.01)
        items, meta = snapshot()
    assert len(items) == 15
    assert meta["search_state"] == "ready"
    assert snapshot()[1]["search_state"] == "ready"
    assert meta["has_more"] is True
    next_cursor = meta["next_cursor"]
    items2, meta2 = snapshot(cursor=next_cursor)
    deadline = time.monotonic() + 5
    while meta2["search_state"] == "running" and time.monotonic() < deadline:
        time.sleep(.01)
        items2, meta2 = snapshot(cursor=next_cursor)
    assert len(items2) == 5
    assert len({x.external_id for x in items + items2}) == 20
    assert meta2["total"] == 20
    assert meta2["search_state"] == "complete"
    with search._LOCK:
        search._JOBS.clear()
    with pytest.raises(ValueError, match="устарела"):
        snapshot(cursor=next_cursor)


def test_transport_failure_is_visible_and_does_not_claim_empty_complete(monkeypatch):
    def fail(*_args):
        raise RuntimeError("Fedresurs HTTP 403; request stopped")
        yield  # pragma: no cover
    monkeypatch.setattr(search, "_lazy_batches", fail)
    _, meta = snapshot()
    for _ in range(50):
        if meta["search_state"] == "failed":
            break
        time.sleep(.01)
        _, meta = snapshot()
    assert meta["search_state"] == "failed"
    assert meta["total"] is None
    assert "403" in meta["warnings"][0]


def test_candidate_pages_filter_asset_location_and_exhaust_nested_lots():
    from uuid import UUID
    rows = [dict(number=n, tradeObject=f"Земельный участок, {prefix}:04:0200003:{n}", startPrice=100)
            for n, prefix in [(1, "14"), *[(n, "06") for n in range(2, 19)]]]
    guid = str(UUID(int=1))

    class Client(FedresursBiddingsConnector):
        def _get(self, path, params=None):
            if path == "biddings":
                return {"pageData": [{"guid": guid}], "found": 1}
            if path.endswith("/lots"):
                offset, size = params["offset"], params["limit"]
                return {"pageData": rows[offset:offset+size], "found": len(rows)}
            return {}
    selected = search.PropertyRegion("06", "Республика Ингушетия", "6", ("Ингушетия",))
    batches = list(search.candidate_batches(Client(), selected, "", False, None, None))
    accepted = [item for items, _, _ in batches for item in items]
    assert len(accepted) == 17
    assert len({x.external_id for x in accepted}) == 17
    assert all(search.asset_region_codes(x) == {"06"} for x in accepted)


@pytest.mark.parametrize("failure", ["short_catalogue", "drifting_catalogue", "short_lots", "drifting_lots", "empty_lots"])
def test_incomplete_or_drifting_pages_do_not_certify_search_complete(failure):
    from uuid import UUID
    from bankrotai.connectors.registry.fedresurs_public import FedresursPublicError

    class Client(FedresursBiddingsConnector):
        def _get(self, path, params=None):
            offset = (params or {}).get("offset", 0)
            if path == "biddings":
                total = 16 if failure in {"short_catalogue", "drifting_catalogue"} else 1
                count = 14 if failure == "short_catalogue" else min(15, total-offset)
                return {"pageData": [{"guid": str(UUID(int=n+1))} for n in range(offset, offset+count)],
                        "found": total + int(offset > 0 and failure == "drifting_catalogue")}
            if path.endswith("/lots"):
                total = 16 if failure in {"short_lots", "drifting_lots"} else 0 if failure == "empty_lots" else 1
                count = 14 if failure == "short_lots" else min(15, total-offset)
                return {"pageData": [{"number": n+1, "tradeObject": "Земельный участок 06:04:0200003:12"} for n in range(offset, offset+count)],
                        "found": total + int(offset > 0 and failure == "drifting_lots")}
            return {}
    with pytest.raises(FedresursPublicError, match="непол|изменил"):
        list(search.candidate_batches(Client(), None, "", False, None, None))
