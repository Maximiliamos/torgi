import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
import time

import pytest
from sqlalchemy import select

from bankrotai.db import SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services import direct_sale, linked_refresh
from bankrotai.services.map_auction_dates import needs_date_refresh
from bankrotai.services.sales_quality import scan
from bankrotai.services.source_auction_facts import auction_timing_kind
from test_gis_batch_persistence import make_lot, sessions

ID = "adec1d08-54e9-4284-a2f9-b1d103d5052f"
URL = "https://komission.vtb.ru/detail-page/" + ID
NOW = datetime.now(timezone.utc)


def card(raw):
    return SimpleNamespace(id=1, source_system="torgi-russia.ru", external_id="torgi-russia:123",
                           auction_type="Коммерческие торги", raw_data=raw,
                           application_start_at=None, application_deadline=None, auction_at=None)


@pytest.mark.parametrize("data", [
    {"trade_form": "Прямая продажа"}, {"saleMethod": "«Моя цена»"},
    {"raw": {"sale_method": {"name": "Продажа без торгов"}}},
    {"description": "Способ продажи: Моя цена"},
])
def test_direct_sale_counts(data):
    with sessions()() as db:
        persist_lot(db, make_lot("direct"))
        db.flush()
        row = db.scalar(select(SourceLot))
        row.auction_type = None
        row.application_deadline = row.application_start_at = row.auction_at = None
        row.raw_data = {**data, "map_auction_dates_refresh": {"source_system": row.source_system,
                        "external_id": row.external_id, "outcome": "no_date_found",
                        "unobserved_date_fields": ["auction_at"]}}
        db.flush()
        assert auction_timing_kind(row) == "direct_sale"
        assert not needs_date_refresh(row)
        counts = scan(db)["counts"][row.source_system]
        assert counts["active"] == 1
        for key in ("start_missing", "end_missing", "auction_missing", "unknown_no_clock", "date_unobserved"):
            assert counts[key] == 0


def test_no_guess_from_bank_or_prose():
    for data in ({"etp_url": URL}, {"description": "Ранее была прямая продажа"},
                 {"trade_form": "Аукцион", "saleMethod": "Моя цена"},
                 {"trade_form": "Публичное предложение"}):
        assert needs_date_refresh(card(data))


def test_vtb_clock_read_only_from_current_lot_description():
    from bankrotai.services.source_auction_facts import source_auction_date
    desc = ("Дата начала приема заявок: с 11.11.2026 12:00 по МСК;<br/>"
            "Дата и время окончания приема заявок: 16.12.2026 12:00 по МСК ;<br/>"
            "Начало подачи предложений о цене имущества 17.12.2026 12:00 по МСК;")
    html = ('<script>window.__NUXT__=(function(a,b){return {layout:"default",data:[{item:{rowId:b,'
            'description:"' + desc + '",saleMethod:a,images:[{description:"other"}]}}],error:null}}("Торги","' + ID + '"));</script>')
    clocks = {}
    assert direct_sale.parse_method(html, URL, schedule=clocks) == "Торги"
    assert len(clocks) == 3
    row = card({"etp_url": URL, direct_sale.KEY: dict(url=URL, source="torgi-russia.ru",
               external_id="torgi-russia:123", method="Торги", checked=NOW.isoformat(), schedule=clocks)})
    assert source_auction_date(row, "auction_at") == datetime(2026, 12, 17, 12)
    row.external_id = "another"
    assert not source_auction_date(row, "auction_at")
    assert not direct_sale.description_dates(desc.replace("17.12", "10.12"))
    assert not direct_sale.description_dates(desc.replace("по МСК", ""))
    assert not direct_sale.description_dates(desc + "<br/>" + desc)
    assert direct_sale.description_dates(desc.replace("по МСК", "(Московское время МСК)")
                                         .replace(": 16.12", ": по 16.12")) == clocks
    assert not direct_sale.parse_method(html.replace(ID, "wrong"), URL, schedule={})


def test_exact_vtb_item():
    html = ('<script>window.__NUXT__=(function(a,b){return {layout:"default",data:[{item:{rowId:b,'
            'saleMethod:a,status:"ok"}}],error:null}}("моя цена","' + ID + '"));</script>')
    assert direct_sale.parse_method(html, URL) == "моя цена"
    assert direct_sale.parse_method(html.replace(ID, "wrong"), URL) is None
    assert direct_sale.parse_method(html, URL.replace(".ru/", ".ru.invalid/")) is None
    assert direct_sale.parse_method(html.replace("saleMethod:a", 'description:",saleMethod:a,"'), URL) is None


def test_worker_reads_verified_method_and_rechecks(monkeypatch):
    factory = sessions()
    with factory() as db:
        persist_lot(db, make_lot("direct"))
        db.flush()
        row = db.scalar(select(SourceLot))
        row.source_system = "torgi-russia.ru"
        row.external_id = "torgi-russia:123"
        row.auction_type = "Открытый аукцион"
        row.application_start_at = row.application_deadline = row.auction_at = None
        row.raw_data = {"etp_url": URL}
        db.commit()
        entries = linked_refresh.pending([row], NOW)["vtb"]
    monkeypatch.setattr(direct_sale, "fetch_method", lambda url: ("моя цена", {}))
    worker = SimpleNamespace(session_factory=factory, deadline=time.monotonic()+80, limit_per_source=2,
                             _raise_if_stalled=lambda run: None, _await_with_lease_heartbeat=lambda run, task: task)
    assert asyncio.run(linked_refresh.refresh_methods(worker, "run", entries, lambda db, src: None)) == 1
    with factory() as db:
        row = db.scalar(select(SourceLot))
        assert auction_timing_kind(row) == "direct_sale"
        assert not linked_refresh.pending([row], datetime.now(timezone.utc))["vtb"]
        row.raw_data[direct_sale.KEY]["checked"] = (NOW - timedelta(hours=1)).isoformat()
        assert not linked_refresh.pending([row], NOW)["vtb"]
        row.raw_data[direct_sale.KEY]["method"] = None
        assert linked_refresh.pending([row], NOW)["vtb"]
        assert not linked_refresh.pending([row], NOW - timedelta(minutes=1))["vtb"]
        row.raw_data[direct_sale.KEY]["method"] = "Торги"
        assert auction_timing_kind(row) == "auction"
        row.raw_data[direct_sale.KEY]["method"] = "моя цена"
        row.raw_data[direct_sale.KEY]["checked"] = (NOW - timedelta(days=4)).isoformat()
        assert auction_timing_kind(row) == "auction"
        assert linked_refresh.pending([row], NOW)["vtb"]

def test_method_is_scoped_to_the_current_link():
    from bankrotai.services.source_verification_metadata import preserve_verification_metadata
    raw = {"etp_url": URL, direct_sale.KEY: {"url": URL, "method": "Моя цена", "source": "torgi-russia.ru",
          "external_id": "torgi-russia:123", "checked": NOW.isoformat()}}
    assert auction_timing_kind(card(preserve_verification_metadata({"etp_url": URL}, raw))) == "direct_sale"
    other = URL.replace("adec", "0000")
    assert direct_sale.KEY not in preserve_verification_metadata({"etp_url": other}, raw)
    assert auction_timing_kind(card({**raw, "etp_url": other})) != "direct_sale"
