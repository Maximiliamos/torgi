import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bankrotai.connectors.etp_sources.common import SourceAccessError
from bankrotai.connectors.registry import connector_registry
from bankrotai.db import LotSyncSourceRun, SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services.ingestion import NationwideIngestionService, SourceSyncSpec

from test_persistent_ingestion import FakeConnector, lot, sessions  # noqa: F401
from test_roseltorg_lots import card


@pytest.mark.parametrize("failure", ["price", "identity", "access", "goods", "systemic_prices"])
def test_roseltorg_ingestion_isolates_only_sparse_unverified_start_prices(sessions, monkeypatch, failure):
    source_id = "roseltorg.ru"

    def ros_lot(number, price):
        item = lot(f"{source_id}:SALE-{number}-1", price=price)
        item.source = "roseltorg"
        item.source_system = source_id
        item.lot_url = item.source_url = f"https://www.roseltorg.ru/procedure/SALE-{number}/1"
        return item

    with sessions() as session:
        persist_lot(session, ros_lot(12, 424242), isolate_source=True)
        session.commit()

    rejected_numbers = range(12, 16) if failure in {"systemic_prices", "goods"} else (12,)
    listing = FakeConnector([[ros_lot(n, 100000) for n in rejected_numbers], [ros_lot(20, 28_205_000)]])
    connector = connector_registry.create(source_id)
    monkeypatch.setattr(connector, "search", listing.search)
    detail_requests = []

    def request(method, url, **kwargs):
        assert method == "get"
        number = int(url.split("/SALE-")[1].split("/")[0])
        detail_requests.append(number)
        html = card().replace("SALE-12", f"SALE-{number}")
        if number in rejected_numbers:
            if failure == "access":
                raise SourceAccessError("Unverified Roseltorg starting price")
            if failure == "goods":
                html = html.replace("77:02:0020008:2010", "").replace("Нежилое помещение", "Станок")
                html = html.replace('class="lot-sidebar__price"', 'class="other"').replace(
                    'class="lot__text"', 'class="lot__category">Производственное оборудование и станки</div>'
                    '<p class="lot-item__nmc">НМЦ не указано</p><div class="lot__text"')
            elif failure == "identity":
                html = html.replace(f"SALE-{number}", "SALE-999")
            else:
                html = html.replace("28 205 000 ,00 ₽", "Цена не опубликована")
        return SimpleNamespace(content=html.encode())

    monkeypatch.setattr(connector, "_read_request", request)
    service = NationwideIngestionService(sessions, connector_factory=lambda _: connector)
    run_id = service.create_run(triggered_by="test", trigger_type="manual", total_sources=1)
    output = asyncio.run(service.run(run_id, (
        SourceSyncSpec(source_id, {}, reconcile_missing=False, require_source_end=True),
    )))
    result = output["sources"][0]
    assert result["complete_source_run"] is False
    assert result["items_archived"] == 0
    if failure == "goods":
        assert 20 in detail_requests and not result["quarantined_records"] and not result["items_failed"]
    elif failure == "price":
        assert detail_requests == [12, 20]
        assert result["status"] == "partial"
        assert result["quarantine_reasons"] == {"Unverified Roseltorg starting price": 1}
        assert result["items_failed"] == 0
    else:
        assert set(detail_requests) == set(rejected_numbers)
        assert result["status"] == "failed"
        assert result["quarantined_records"] == (4 if failure == "systemic_prices" else 0)

    with sessions() as session:
        checkpoint = session.scalar(select(LotSyncSourceRun)).checkpoint_json
        if failure == "price":
            assert checkpoint["phase"] == "complete_with_quarantine"
        rows = {row.external_id: row for row in session.scalars(select(SourceLot)).all()}
        invalid = rows.pop(f"{source_id}:SALE-12-1")
        assert invalid.start_price == 424242
        assert invalid.last_sync_run_id != run_id
        assert set(rows) == ({f"{source_id}:SALE-20-1"} if failure in {"price", "goods"} else set())
        if rows:
            valid = next(iter(rows.values()))
            assert valid.start_price == 28205000
            assert valid.application_deadline == datetime(2027, 1, 25, 15, 0)
