from datetime import datetime

from bankrotai.db import SourceLot
from bankrotai.services.auction_expiry import elapsed, local_clock


def lot():
    return SourceLot(id=5, external_id="lot", source_system="demo", source_status="active",
                     auction_type="Открытый аукцион", auction_at=datetime(2026, 12, 30, 10), raw_data={})


def test_moscow_day_boundary_and_explicit_extension():
    row = lot()
    before = local_clock(datetime(2026, 12, 30, 20, 59, 59))
    after = local_clock(datetime(2026, 12, 30, 21))
    assert elapsed(row, before) is None
    assert elapsed(row, after) == "auction_day_elapsed_msk"
    row.raw_data = {"auction_end_at": "2026-12-31T10:00:00+03:00"}
    assert elapsed(row, after) is None
    assert elapsed(row, datetime(2026, 12, 31, 10)) == "auction_end_elapsed"


def test_skip_non_auctions_pauses_and_conflicts():
    now = datetime(2026, 12, 31)
    for field, value in (("auction_type", "public_offer"), ("auction_type", "Конкурс"),
                         ("source_status", "paused"), ("source_system", "tbankrot.ru"),
                         ("source_system", "fedresurs.ru"), ("auction_at", None),
                         ("public_offer_schedule", [{"price": 2}]),
                         ("raw_data", {"date_conflicts": ["auction_at"]}),
                         ("raw_data", {"trade_form": "Публичное предложение"})):
        row = lot()
        setattr(row, field, value)
        assert elapsed(row, now) is None


def test_archive_rejects_conflicting_or_explicitly_inapplicable_clocks():
    now = datetime(2026, 12, 31, 12)
    row = lot()
    row.raw_data = {"auction_at_applicable": False}
    assert elapsed(row, now) is None
    receipt = {"version": 1, "external_id": row.external_id, "source_system": row.source_system,
               "source_lot_id": row.id, "auction_end_at": "2026-12-30T11:00:00+03:00"}
    row.raw_data = {"auction_end_at": "2027-01-02T10:00:00+03:00", "map_auction_dates_refresh": receipt}
    assert elapsed(row, now) is None
    receipt["auction_end_at"] = None
    assert elapsed(row, now) is None
    receipt["auction_end_at"] = row.raw_data["auction_end_at"]
    assert elapsed(row, now) is None
    assert elapsed(row, datetime(2027, 1, 2, 10)) == "auction_end_elapsed"


def test_suspended_rescheduled_and_accepting_publications_are_not_expired():
    now = datetime(2026, 12, 31, 12)
    for status in ("paused", "suspended", "postponed", "rescheduled", "unknown"):
        row = lot()
        row.source_status = status
        assert elapsed(row, now) is None
    row = lot()
    row.auction_at = datetime(2027, 1, 1, 10)
    assert elapsed(row, now) is None
    row = lot()
    row.application_deadline = datetime(2027, 1, 1, 10)
    assert elapsed(row, now) is None
    row = lot()
    row.next_price_reduction_at = datetime(2027, 1, 1, 10)
    assert elapsed(row, now) is None
