from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pytest

from sqlalchemy import select

from bankrotai.db import SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services.linked_refresh import pending, reconcile_gis, save
from bankrotai.services.linked_timing import GIS_PROOF, KEY, evidence, linked_observation, target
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


def test_roseltorg_offer_window_requires_matching_price_form_and_end():
    from decimal import Decimal

    row = card()
    row.source_system = "roseltorg.ru"
    row.external_id = "roseltorg.ru:24000004800000000048-1"
    row.auction_at = END + timedelta(days=2)
    row.start_price = Decimal("250000.00")
    url = "https://www.roseltorg.ru/procedure/24000004800000000048/1"
    receipt = dict(source_system=row.source_system, external_id=row.external_id, status="completed",
                   detail_url=url, source_url=url, observed_fields=["application_deadline", "auction_at"],
                   sha256="a"*64, observed_auction_type="Продажа посредством публичного предложения")
    row.raw_data = dict(individual_lot_identity_verified=True, map_auction_dates_refresh=receipt)
    start = datetime(2026, 12, 1, 8)
    identity = "torgi_gov:24000004800000000048_1"
    proof = dict(source_system="torgi.gov.ru", external_id=identity, kind="public_offer", conflicts=[],
                 fields=dict(application_start_at=start.isoformat(), application_deadline=END.isoformat()))
    official = SimpleNamespace(source_system="torgi.gov.ru", external_id=identity, lot_url=URL,
        is_active=True, is_archived=False, application_start_at=start, application_deadline=END,
        auction_at=None, start_price=row.start_price, auction_type=None,
        raw_data=dict(ingestion_observed_at=NOW.isoformat(), gis_exact_timing_v1=proof))
    assert save(row, target(row), official, NOW)
    assert source_auction_date(row, "application_start_at") == start
    assert "auction_at" not in evidence(row)
    from bankrotai.services.linked_gis_detail import publication

    official.raw_data.update(source="torgi_gov_detail_json", raw={"lotStatus": "APPLICATIONS_SUBMISSION"})
    official.start_price = 250000.0
    remote = publication(official, NOW)
    item = linked_observation(row, remote, NOW)
    assert item and item["offer_price"] == "250000.0"
    assert evidence(SimpleNamespace(**{**vars(row), "raw_data": {**row.raw_data, KEY: item}}))
    for bad in (None, 0, 250000.01, 250000.001):
        remote.start_price = bad
        assert not linked_observation(row, remote, NOW)
    official.auction_at = END + timedelta(hours=2)
    assert linked_observation(row, official, NOW) is None
    official.auction_at = None
    for field, value in [("start_price", 100), ("application_deadline", END + timedelta(hours=1))]:
        changed = SimpleNamespace(**{**vars(row), field: value})
        assert not evidence(changed) and not linked_observation(changed, official, NOW)
    receipt["observed_auction_type"] = "Аукцион"
    assert not evidence(row) and not linked_observation(row, official, NOW)


def test_exact_gis_competition_on_aggregator_requires_same_application_window():
    row = card()
    row.raw_data.update(gis_torgi_url=URL, trade_form=None)
    key = "24000004800000000048_1"
    payload = {"id": key, "biddForm": {"code": "EK", "name": "Электронный конкурс"},
               "biddStartTime": "2026-11-25T16:00:00Z", "biddEndTime": "2026-12-27T15:59:00Z"}
    row.application_start_at = datetime(2026, 11, 25, 19)
    row.application_deadline = datetime(2026, 12, 27, 18, 59)
    official = SimpleNamespace(source_system="torgi.gov.ru", external_id="torgi_gov:" + key, lot_url=URL,
        is_archived=False, application_start_at=row.application_start_at, application_deadline=row.application_deadline,
        auction_at=None, auction_type="Электронный конкурс", raw_data={"raw": payload})
    assert save(row, target(row), official, NOW)
    assert auction_timing_kind(row) == "competition"
    assert not source_auction_date(row, "auction_at")
    row.application_deadline += timedelta(minutes=1)
    assert not evidence(row)
    assert not linked_observation(row, official, NOW)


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
        other.application_start_at = datetime(2026, 12, 1, 8)
        other.application_deadline = END
        other.raw_data = {
            "raw": {"biddForm": {"code": "SMP"}},
            "gis_exact_timing_v1": {"source_system": "torgi.gov.ru", "external_id": other.external_id,
                                    "kind": "minimum_price", "conflicts": [],
                                    "fields": {"application_start_at": other.application_start_at.isoformat(),
                                               "application_deadline": END.isoformat()}},
        }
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


def _retained_exact_gis():
    exact = {
        "detail_identity_verified": True, "detail_external_id": "torgi-russia:123",
        "detail_enrichment_version": 8, "torgi_russia_url": "https://xn----etbpba5admdlad.xn--p1ai/lot/123",
        "gis_torgi_url": URL, "etp_url": "https://torgi.cdtrf.ru/trades/401390", "date_conflicts": [],
    }
    return {
        "verified_timing_links": exact,
        KEY: {"external_id": "torgi-russia:123", "url": URL, "checked": NOW.isoformat(),
              "application_deadline": END.isoformat(), "kind": "minimum_price",
              GIS_PROOF: {"version": 1, "external_id": "torgi_gov:24000004800000000048_1",
                          "kind": "minimum_price", "provenance": "exact_gis_receipt",
                          "fields": {"application_deadline": END.isoformat()}}},
    }


def _same_catalogue(**fields):
    return {"catalogue_date_evidence": {"version": 1, "external_id": "torgi-russia:123", "fields": fields}}


@pytest.mark.parametrize("version", [8, 9])
def test_exact_gis_link_survives_catalogue_only_ingestion_without_refreshing_receipt_age(version):
    from bankrotai.services.source_verification_metadata import ingestion_metadata

    old = _retained_exact_gis()
    old["verified_timing_links"]["detail_enrichment_version"] = version
    raw = ingestion_metadata(_same_catalogue(), old, run_id="catalogue", observed_at=NOW + timedelta(hours=5))
    assert raw["verified_timing_links"]["gis_torgi_url"] == URL
    assert "etp_url" not in raw["verified_timing_links"]
    assert raw[KEY]["checked"] == old[KEY]["checked"]
    row = card()
    row.application_deadline = None
    row.raw_data = raw
    assert target(row) == ("torgi.gov.ru", "torgi_gov:24000004800000000048_1", URL)
    assert source_auction_date(row, "application_deadline") == END


def test_catalogue_rejects_retained_link_when_identity_is_uncertain_or_fresh_proof_conflicts():
    from bankrotai.services.source_verification_metadata import preserve_verification_metadata

    old = _retained_exact_gis()
    for incoming in (
        {"catalogue_date_evidence": {"version": 1, "external_id": "torgi-russia:124", "fields": {}}},
        {**_same_catalogue(), "date_conflicts": ["auction_at"]},
        {**_same_catalogue(), "trade_link": URL.replace("_1/", "_2/")},
        {**_same_catalogue(), "gis_torgi_url": URL.replace("_1/", "_2/"),
         "detail_identity_verified": True, "detail_external_id": "torgi-russia:123"},
    ):
        assert "verified_timing_links" not in preserve_verification_metadata(incoming, old)
        assert KEY not in preserve_verification_metadata(incoming, old)
    old["verified_timing_links"]["torgi_russia_url"] += "4"
    assert "verified_timing_links" not in preserve_verification_metadata(_same_catalogue(), old)


def test_disagreeing_catalogue_clock_retires_overlay_but_not_its_exact_official_target():
    from bankrotai.services.source_verification_metadata import preserve_verification_metadata

    raw = preserve_verification_metadata(
        _same_catalogue(application_deadline="2027-01-15T10:00:00"), _retained_exact_gis(),
    )
    assert raw["verified_timing_links"]["gis_torgi_url"] == URL
    assert KEY not in raw

def _official_zero_cohort(raw):
    return SimpleNamespace(
        source_system="torgi.gov.ru", external_id="torgi_gov:24000004800000000048_1",
        lot_url=URL, raw_data=raw, is_archived=False, application_start_at=None,
        application_deadline=END, auction_at=None, auction_type=None,
    )


def test_linked_deadline_requires_exact_native_gis_proof():
    parent = card()
    parent.application_deadline = None
    parent.raw_data = {**parent.raw_data, "gis_torgi_url": URL, "trade_form": None}
    # A scalar retained in a local row, without an exact native payload or
    # timing receipt, used to be displayed as if independently verified.
    assert linked_observation(parent, _official_zero_cohort({"raw": {"biddEndTime": "2027-01-15T06:00:00Z"}}), NOW) is None
    payload = {"id": "24000004800000000048_1", "biddEndTime": "2027-01-15T06:00:00Z"}
    official = _official_zero_cohort({"raw": payload})
    assert save(parent, target(parent), official, NOW)
    assert source_auction_date(parent, "application_deadline") == END
    assert evidence(parent)[GIS_PROOF]["provenance"] == "exact_gis_raw_reparse"
    assert parent.application_deadline is None
    # Existing unproven GIS overlays are no longer displayed.
    del parent.raw_data[KEY][GIS_PROOF]
    assert source_auction_date(parent, "application_deadline") is None


@pytest.mark.parametrize("change", [
    {"raw": {"id": "24000004800000000048_2", "biddEndTime": "2027-01-15T06:00:00Z"}},
    {"raw": {"id": "24000004800000000048_1", "biddEndTime": "2027-01-15T09:00:00Z"}},
    {"raw": {"id": "24000004800000000048_1", "biddEndTime": "2027-01-15"}},
    {"date_conflicts": ["application_deadline"]},
    {"gis_exact_timing_v1": {"source_system": "torgi.gov.ru", "external_id": "foreign", "fields": {}, "conflicts": []}},
    {"gis_exact_timing_v1": {"source_system": "torgi.gov.ru", "external_id": "torgi_gov:24000004800000000048_1",
                             "fields": {"application_deadline": "2027-01-15T09:00:00"},
                             "conflicts": ["application_deadline"]}},
])
def test_gis_raw_and_receipt_reject_identity_time_and_schema_conflicts(change):
    parent = card()
    parent.application_deadline = None
    parent.raw_data = {**parent.raw_data, "gis_torgi_url": URL, "trade_form": None}
    official = _official_zero_cohort({
        "raw": {"id": "24000004800000000048_1", "biddEndTime": "2027-01-15T06:00:00Z"}, **change,
    })
    assert linked_observation(parent, official, NOW) is None
