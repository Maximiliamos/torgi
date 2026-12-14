from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from bankrotai.db import SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services.linked_refresh import pending, reconcile_gis, save
from bankrotai.services.linked_timing import KEY, evidence, linked_observation, target
from bankrotai.services.source_auction_facts import auction_timing_kind, source_auction_date
from test_gis_batch_persistence import make_lot, sessions

URL = "https://torgi.gov.ru/new/public/lots/lot/24000004800000000048_1/(lotInfo:info)?fromRec=false"
NOW = datetime.now(timezone.utc)
END = datetime(2027, 1, 15, 9)


def card():
    return SimpleNamespace(id=1, source_system="torgi-russia.ru", external_id="torgi-russia:123",
        application_start_at=None, application_deadline=END, auction_at=None, is_archived=False,
        auction_type=None, raw_data={"detail_identity_verified": True, "detail_enrichment_version": 7,
            "application_deadline": END.isoformat(), "detail_external_id": "torgi-russia:123",
            "etp_url": "https://torgi.cdtrf.ru/trades/401390",
            "trade_form": "Открытый аукцион с закрытой формой представления предложений о цене"})


def trade():
    return dict(verified_detail=True, trade_id="401390", trade_type="Открытый аукцион",
        application_start="10.12.2026 09:00", application_end="15.01.2027 09:00", result_time="18.01.2027 10:00")


def test_sealed_result_is_separate_and_expires():
    row = card()
    assert save(row, target(row), trade(), NOW)
    assert source_auction_date(row, "application_start_at") == datetime(2026, 12, 10, 9)
    assert row.application_start_at is None
    assert auction_timing_kind(row) == "sealed_bids"
    assert evidence(row)["result_at"] == "2027-01-18T10:00:00"
    assert source_auction_date(row, "auction_at") is None
    assert not pending([row], NOW)["cdtrf.ru"]
    row.raw_data[KEY]["checked"] = (NOW - timedelta(days=4)).isoformat()
    assert not evidence(row)
    assert auction_timing_kind(row) == "auction"


def test_reject_foreign_trade_conflict_or_untrusted_link():
    row = card()
    for change in ({"trade_id": "42"}, {"application_end": "15.01.2027 09:01"},
                   {"verified_detail": False}, {"result_time": "12.01.2027 10:00"}):
        assert linked_observation(row, {**trade(), **change}, NOW) is None
    row.raw_data["date_conflicts"] = ["auction_at"]
    assert not target(row)
    row.raw_data["date_conflicts"] = []
    row.raw_data["etp_url"] += "?trade=1"
    assert not target(row)


def test_open_auction_only_uses_explicit_clock():
    row = card()
    row.raw_data["trade_form"] = "Открытый аукцион"
    assert save(row, target(row), trade(), NOW)
    assert auction_timing_kind(row) == "auction"
    assert source_auction_date(row, "auction_at") is None
    assert save(row, target(row), {**trade(), "auction_start": "16.01.2027 10:00"}, NOW)
    assert source_auction_date(row, "auction_at") == datetime(2027, 1, 16, 10)
    row.raw_data["etp_url"] += "0"
    assert source_auction_date(row, "auction_at") is None


def test_exact_gis_lot_reconciliation_and_sibling_rejection():
    factory = sessions()
    with factory() as db:
        lot = make_lot("torgi-russia:123", "torgi-russia.ru")
        lot.raw_data = {**card().raw_data, "gis_torgi_url": URL, "trade_form": None}
        lot.application_deadline = END
        persist_lot(db, lot)
        other = make_lot("torgi_gov:24000004800000000048_1")
        other.lot_url = other.source_url = URL
        other.raw_data = {"raw": {"biddForm": {"code": "SMP"}}}
        other.application_start_at = datetime(2026, 12, 1, 8)
        other.application_deadline = END
        persist_lot(db, other)
        db.commit()
        entries = pending(db.scalars(select(SourceLot)), NOW)["torgi.gov.ru"]
    assert len(entries) == 1
    assert reconcile_gis(factory, entries, NOW) == 1
    with factory() as db:
        row = db.get(SourceLot, entries[0][0])
        assert auction_timing_kind(row) == "minimum_price"
        assert not source_auction_date(row, "auction_at")
        assert source_auction_date(row, "application_start_at") == datetime(2026, 12, 1, 8)
        official = db.scalar(select(SourceLot).where(SourceLot.source_system == "torgi.gov.ru"))
        official.lot_url = URL.replace("_1/", "_2/")
        assert linked_observation(row, official, NOW) is None
