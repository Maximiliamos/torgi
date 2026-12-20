from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.bidexpert import BidExpertClient
from bankrotai.db import Base, SourceLot
from bankrotai.logic import persist_lot
from bankrotai.scrapers import TorgiGovClient
from bankrotai.services.bidexpert_gis_evidence import KEY
from bankrotai.services.map_view import build_map_lot_detail

_NATIVE = "22000149210000004629_1"
_NOTICE = _NATIVE.split("_")[0]
_CAD = ["76:09:160101:1207", "76:09:160101:53"]


def _bid(card_id="1156573", goes_to=_NATIVE, *, anchor_in_card=True, deadline="07:00"):
    anchor = f'<a gotoclicksource="torgigovrulot" gotoid="{goes_to}">Ссылка на первоисточник</a>'
    return BidExpertClient().parse_detail_html(f"""
        <title>Лот №{card_id}</title>
        <div class="section-title">Нежилое здание и земельный участок</div>
        <div class="bid-card">
            <div class="bid-card-content-item">
                <b class="title">Описание лота:</b><div class="content">Нежилое здание {_CAD[0]} и земельный участок {_CAD[1]}</div>
            </div>
            <div class="bid-card-content-item">
                <b class="title">Форма проведения торгов:</b><div class="content">Электронный аукцион</div>
            </div>
            {anchor if anchor_in_card else ''}
        </div>
        <div class="stages-list">
            <div class="stage-item">
                <span class="title">Приём заявок</span>
                <div class="date-item"><span class="prefix">с</span><time class="date">14-12-2026, 14:00</time></div>
                <div class="date-item"><span class="prefix">по</span><time class="date">15-01-2027, {deadline}</time></div>
            </div>
            <div class="stage-item"><span class="title">Дата проведения торгов</span><time class="date">21-01-2027, 06:00</time></div>
        </div>
        <footer>{'' if anchor_in_card else anchor}</footer>
        """, lot_id=card_id, endpoint=f"https://bidexpert.ru/bids/lot/?n={card_id}")


def _gis():
    return TorgiGovClient()._normalize_api_lot({
        "id": _NATIVE, "noticeNumber": _NOTICE, "lotNumber": "1", "lotStatus": "APPLICATIONS_SUBMISSION",
        "lotName": "Нежилое здание и земельный участок",
        "lotDescription": f"Здание {_CAD[0]}; участок {_CAD[1]}",
        "biddForm": {"name": "Аукцион"}, "priceMin": 800605,
        "biddStartTime": "2026-12-14T14:00:00Z",
        "biddEndTime": "2027-01-15T07:00:00Z",
        "auctionStartDate": "2027-01-21T06:00:00Z",
    })


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as active:
        yield active


def _persist(session, lot):
    return persist_lot(session, replace(lot, auction_status="active", start_price=Decimal("800605")), isolate_source=True)


def test_two_exact_publications_share_display_key_source_links_and_gis_clocks(session):
    bid = _bid()
    assert bid.raw_data[KEY]["gis_id"] == f"torgi_gov:{_NATIVE}"
    mirror, official = _persist(session, bid), _persist(session, _gis())
    left = build_map_lot_detail(session, mirror.id)
    right = build_map_lot_detail(session, official.id)
    assert left["publication_identity_key"] == right["publication_identity_key"]
    assert left["source_url"].startswith("https://bidexpert.ru/")
    assert left["gis_torgi_url"] == right["source_url"]
    for detail in (left, right):
        assert {item["processed_lot_id"] for item in detail["sources"]} == {mirror.id, official.id}
        assert detail["application_start_at"] == "2026-12-14T17:00:00+03:00"
        assert detail["application_deadline"] == "2027-01-15T10:00:00+03:00"
        assert detail["auction_at"] == "2027-01-21T09:00:00+03:00"
        assert detail["auction_timing_kind"] == "auction"
    assert mirror.duplicate_of_id is None and official.duplicate_of_id is None
    persisted = session.query(SourceLot).filter_by(processed_lot_id=mirror.id).one()
    assert persisted.application_deadline == datetime(2027, 1, 15, 7)
    assert persisted.notice_number == _NOTICE


@pytest.mark.parametrize("mismatch", ["cadastre", "clocks", "anchor", "official_lot", "bad_zone", "multiple_mirrors"])
def test_unrelated_or_contradictory_event_never_links(session, mismatch):
    bid = _bid(anchor_in_card=mismatch != "anchor", deadline="07:30" if mismatch == "clocks" else "07:00")
    gis = _gis()
    if mismatch == "cadastre":
        bid.raw_data[KEY]["cadastral_numbers"] = [_CAD[0]]
    if mismatch == "official_lot":
        gis.raw_data["raw"]["lotNumber"] = "2"
    if mismatch == "bad_zone":
        gis.raw_data["raw"]["auctionStartDate"] = "2027-01-21T09:00:00"
    mirror, official = _persist(session, bid), _persist(session, gis)
    if mismatch == "multiple_mirrors":
        _persist(session, _bid("1156574"))
    left, right = build_map_lot_detail(session, mirror.id), build_map_lot_detail(session, official.id)
    assert left["publication_identity_key"] is None
    assert len(left["sources"]) == len(right["sources"]) == 1
    # A card-scoped native source URL is useful even if the clocks or
    # asset identity do not support grouping/copying data.
    assert bool(left["gis_torgi_url"]) is (mismatch != "anchor")


def test_catalogue_refresh_keeps_index_but_exact_detail_retraction_unlinks(session):
    bid = _bid()
    mirror, official = _persist(session, bid), _persist(session, _gis())
    catalogue = replace(bid, raw_data={"cadastral_numbers": _CAD}, detail_level="search")
    _persist(session, catalogue)
    assert len(build_map_lot_detail(session, official.id)["sources"]) == 2
    _persist(session, _bid(anchor_in_card=False))
    assert len(build_map_lot_detail(session, mirror.id)["sources"]) == 1
    assert len(build_map_lot_detail(session, official.id)["sources"]) == 1


def test_explicit_mirror_clock_zone_conflict_does_not_link(session):
    bid = _bid(deadline="07:00 (МСК)")
    assert bid.raw_data[KEY]["declared_zone"] == "moscow"
    mirror, official = _persist(session, bid), _persist(session, _gis())
    assert len(build_map_lot_detail(session, official.id)["sources"]) == 1
    assert len(build_map_lot_detail(session, mirror.id)["sources"]) == 1


def test_independently_stored_notice_is_not_overwritten_by_derived_mirror_hint(session):
    bid = _bid()
    known_notice = "21010149210000004630"
    mirror = _persist(session, replace(bid, notice_number=known_notice, raw_data={"cadastral_numbers": _CAD}))
    _persist(session, bid)
    source = session.query(SourceLot).filter_by(processed_lot_id=mirror.id).one()
    assert source.notice_number == known_notice
    official = _persist(session, _gis())
    assert len(build_map_lot_detail(session, official.id)["sources"]) == 1


def test_changed_exact_stored_gis_clock_cannot_be_overridden_by_a_stale_mirror(session):
    mirror, official = _persist(session, _bid()), _persist(session, _gis())
    row = session.query(SourceLot).filter_by(processed_lot_id=official.id).one()
    row.application_deadline = datetime(2027, 1, 15, 11)
    assert len(build_map_lot_detail(session, mirror.id)["sources"]) == 1
    assert len(build_map_lot_detail(session, official.id)["sources"]) == 1


@pytest.mark.parametrize("reason", ["no_asset", "wrong_endpoint", "catalogue"])
def test_exact_bidexpert_original_button_does_not_certify_group_or_borrow_dates(session, reason):
    bid = _bid()
    bid.raw_data[KEY] = None
    if reason == "wrong_endpoint":
        bid.raw_data["raw_endpoint"] = "https://bidexpert.ru/bids/lot/?n=1234"
    if reason == "catalogue":
        bid.raw_data["source"] = "bidexpert_catalogue"
    mirror = _persist(session, bid)
    official = _persist(session, _gis())
    detail = build_map_lot_detail(session, mirror.id)
    assert bool(detail["gis_torgi_url"]) is (reason == "no_asset")
    assert detail["publication_identity_key"] is None
    assert len(detail["sources"]) == 1
    assert detail["auction_at"] != build_map_lot_detail(session, official.id)["auction_at"]


def test_date_worker_saves_navigation_without_grouping_receipt_and_exact_detail_can_retract_it(session):
    from bankrotai.services.bidexpert_gis_evidence import NAVIGATION_KEY
    from bankrotai.services.map_auction_dates import apply_dates

    detail = _bid()
    detail.raw_data[KEY] = None  # No independently comparable asset set.
    listing = replace(detail, detail_level="search", raw_data={"source": "bidexpert_catalogue"})
    mirror = _persist(session, listing)
    row = session.query(SourceLot).filter_by(processed_lot_id=mirror.id).one()
    checked = datetime.now(timezone.utc)
    assert build_map_lot_detail(session, mirror.id)["gis_torgi_url"] is None
    apply_dates(session, source_id=row.id, detail=detail, fetched_at=checked)
    assert KEY not in row.raw_data
    assert row.raw_data[NAVIGATION_KEY]["gis_id"] == f"torgi_gov:{_NATIVE}"
    assert build_map_lot_detail(session, mirror.id)["gis_torgi_url"]
    assert build_map_lot_detail(session, mirror.id)["publication_identity_key"] is None
    _persist(session, listing)
    assert build_map_lot_detail(session, mirror.id)["gis_torgi_url"]
    apply_dates(session, source_id=row.id, detail=_bid(anchor_in_card=False),
                fetched_at=checked + timedelta(seconds=1))
    assert build_map_lot_detail(session, mirror.id)["gis_torgi_url"] is None


@pytest.mark.parametrize("transaction,deadline,expected", [
    ("sale", "07:00", True), ("lease", "07:00", False), ("sale", "07:01", False),
])
def test_bidexpert_zero_only_uses_exact_matching_official_sale(session, transaction, deadline, expected):
    from bankrotai.services.bidexpert_exact_card_facts import apply_bidexpert_card_facts

    detail = replace(_bid(deadline=deadline), auction_status="active")
    detail.raw_data["initial_price_state"] = "zero"
    mirror = persist_lot(session, detail, isolate_source=True)
    gis = _gis()
    gis.raw_data["raw"]["typeTransaction"] = transaction
    _persist(session, gis)
    session.flush()
    row = session.query(SourceLot).filter_by(processed_lot_id=mirror.id).one()
    changes = apply_bidexpert_card_facts(session, source_id=row.id, detail=detail,
                                         fetched_at=datetime.now(timezone.utc), run_id="review")
    assert ("start_price" in changes) == expected
    if expected:
        assert row.start_price == mirror.start_price == Decimal("800605")
        assert row.raw_data["verified_source_fields"]["start_price"]["official_field"] == "priceMin"


def test_verified_detail_clock_for_price_only_cannot_mask_another_official_lot(session):
    from bankrotai.services.bidexpert_gis_evidence import _gis_schedule

    peer = _persist(session, _gis())
    row = session.query(SourceLot).filter_by(processed_lot_id=peer.id).one()
    raw = row.raw_data
    del raw["raw"]["auctionStartDate"]
    shared = dict(source_system=row.source_system, external_id=row.external_id, source_url=row.source_url,
                  sha256="f" * 64, checked_at_utc="2026-12-20T08:00:00+00:00")
    raw["map_auction_dates_refresh"] = dict(shared, status="completed", source_lot_id=row.id,
        processed_lot_id=peer.id, detail_url=row.source_url, observed_fields=["auction_at"])
    proof = dict(shared, evidence_kind="parsed_exact_source_dates", value=row.auction_at.isoformat())
    raw["verified_source_fields"] = {"auction_at": proof}
    assert _gis_schedule(row) is None
    assert _gis_schedule(row, for_price=True)["auction_at"] == row.auction_at
    proof["external_id"] = "torgi_gov:22000149210000004629_2"
    assert _gis_schedule(row, for_price=True) is None
