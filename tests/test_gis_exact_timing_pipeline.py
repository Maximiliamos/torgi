from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from bankrotai import api
from bankrotai.db import Base, MapTile, ProcessedLot, SourceLot
from bankrotai.logic import persist_lot
from bankrotai.scrapers import TorgiGovClient, TorgiGovClientError
from bankrotai.services.batch_persistence import persist_changed_lots_batch
from bankrotai.services.map_auction_dates import apply_dates, needs_date_refresh
from bankrotai.services.map_builder import build_map_dataset
from bankrotai.services.map_view import build_map_lot_detail


IDs = ("22000149210000004582_1", "22000149210000004583_1", "22000149210000004584_1",
       "22000149210000004629_1")


def _auction(native: str, late: bool = False) -> dict:
    # Public source-shaped fixture from the observed GIS schema and clocks.
    # No user/organizer/contact data from the original publication is used.
    notice, number = native.split("_")
    return {
        "id": native, "noticeNumber": notice, "lotNumber": number,
        "lotName": "Земельный участок", "subjectRFName": "Ярославская область",
        "address": "Ярославская область, город Ярославль, улица Свободы, дом 1",
        "cadastralNumber": f"76:23:010101:{int(notice[-4:])}",
        "biddForm": {"code": "EA", "name": "Электронный аукцион"},
        "lotStatus": {"code": "APPLICATIONS_SUBMISSION"},
        "typeTransaction": {"code": "SALE"}, "priceMin": 800605,
        "biddStartTime": "2026-12-14T14:00:00Z" if late else "2026-12-07T14:00:00Z",
        "biddEndTime": "2027-01-15T07:00:00Z" if late else "2027-01-08T07:00:00Z",
        "auctionStartDate": "2027-01-21T06:00:00Z" if late else "2027-01-14T06:00:00Z",
        "summationDate": "2027-01-24T06:00:00Z",
    }


def _fetch(monkeypatch, native: str, data: dict):
    client = TorgiGovClient()
    def response(url, *, timeout):
        assert url == f"https://torgi.gov.ru/new/api/public/lotcards/{native}"
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    monkeypatch.setattr(client.session, "get", response)
    return client.fetch_lot_detail("torgi_gov:" + native)


@pytest.fixture
def factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


def _persist(session, lot, writer):
    if writer == "batch":
        persist_changed_lots_batch(session, [lot], run_id="exact-gis-fixture")
    else:
        persist_lot(session, lot)
    row = session.scalar(select(ProcessedLot).where(ProcessedLot.external_id == lot.external_id))
    assert row is not None
    return row


@pytest.mark.parametrize("writer", ["legacy", "batch"])
def test_exact_gis_clocks_survive_storage_and_detail_endpoint_without_collapsing_lots(factory, monkeypatch, writer):
    expected = {}
    with factory() as session:
        for index, native in enumerate(IDs):
            late = index == 3
            lot = _fetch(monkeypatch, native, _auction(native, late=late))
            card = _persist(session, lot, writer)
            card.current_geo_lat, card.current_geo_lon = 57.6261 + index * 0.0001, 39.8845
            card.current_geo_source, card.current_geo_confidence = "manual", "high"
            timing = (
                "2026-12-14T17:00:00+03:00", "2027-01-15T10:00:00+03:00", "2027-01-21T09:00:00+03:00",
            ) if late else (
                "2026-12-07T17:00:00+03:00", "2027-01-08T10:00:00+03:00", "2027-01-14T09:00:00+03:00",
            )
            expected[card.id] = (lot.external_id, timing)
            source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == card.id))
            assert source is not None and source.source_status == "active" and not needs_date_refresh(source)
            assert source.auction_at.isoformat() == timing[2].removesuffix("+03:00")
        session.commit()

    @contextmanager
    def use_fixture_session():
        with factory() as session:
            yield session

    monkeypatch.setattr(api, "read_session_scope", use_fixture_session)
    result = build_map_dataset(factory)
    assert result["promotion_status"] == "published" and result["point_count"] == 4
    with factory() as session:
        tiles = session.scalars(select(MapTile).where(MapTile.dataset_id == result["current_dataset_id"], MapTile.z == 12))
        features = {f["properties"]["lotId"]: f for tile in tiles for f in tile.payload_json["yandex"]["features"]}
        assert set(features) == set(expected)
        for marker_id in features:
            identity, timing = expected[marker_id]
            payload = api.get_map_lot(marker_id)
            assert payload["external_id"] == identity
            assert tuple(payload[k] for k in ("application_start_at", "application_deadline", "auction_at")) == timing
            assert "auction_at" not in features[marker_id]["properties"]  # hydrate via exact marker id, not stale tiles


@pytest.mark.parametrize("writer", ["legacy", "batch", "dates_only"])
@pytest.mark.parametrize("issue", ["clock_conflict", "minimum_price"])
def test_exact_gis_non_event_or_conflict_cannot_export_old_clock(factory, monkeypatch, writer, issue):
    native = IDs[1]
    with factory() as session:
        first = _fetch(monkeypatch, native, _auction(native))
        card = _persist(session, first, "legacy")
        source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == card.id))
        assert source is not None and source.auction_at is not None
        latest = _auction(native)
        if issue == "clock_conflict":
            latest["biddingDate"] = "2027-01-14T07:00:00Z"
        else:
            latest["biddForm"] = {"code": "SMP", "name": "Продажа по минимально допустимой цене"}
        observed = _fetch(monkeypatch, native, latest)
        assert observed.auction_at is None
        if writer == "dates_only":
            apply_dates(session, source_id=source.id, detail=observed, fetched_at=datetime(2026, 12, 18, tzinfo=timezone.utc))
        else:
            _persist(session, observed, writer)
        session.expire_all()
        stored = session.get(SourceLot, source.id)
        assert stored.auction_at == datetime(2027, 1, 14, 9)  # historical for investigation only
        payload = build_map_lot_detail(session, card.id)
        assert payload["auction_at"] is None
        assert payload["application_deadline"] == "2027-01-08T10:00:00+03:00"
        assert needs_date_refresh(stored) is (issue == "clock_conflict")


def test_gis_future_clock_cannot_reopen_cancelled_lot(factory, monkeypatch):
    data = _auction(IDs[1])
    data["lotStatus"] = {"code": "CANCELED", "name": "Отменено"}
    data["recommendations"] = [{"lotStatus": {"code": "APPLICATIONS_SUBMISSION"}}]
    with factory() as session:
        lot = _fetch(monkeypatch, IDs[1], data)
        card = _persist(session, lot, "legacy")
        source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == card.id))
        assert source is not None and source.is_archived and card.is_archived
        assert source.auction_at == datetime(2027, 1, 14, 9)


def test_gis_exact_detail_rejects_matching_id_only_inside_foreign_payload(monkeypatch):
    with pytest.raises(TorgiGovClientError, match="identity mismatch"):
        _fetch(monkeypatch, IDs[1], {"related": {"id": IDs[1], "auctionStartDate": "2027-01-14T06:00:00Z"}})


def test_gis_result_clock_is_not_fallback_for_absent_auction(factory, monkeypatch):
    native = IDs[-1]
    data = _auction(native, late=True)
    data.pop("auctionStartDate")
    data["biddForm"] = {"code": "EA"}
    with factory() as session:
        lot = _fetch(monkeypatch, native, data)
        card = _persist(session, lot, "legacy")
        payload = build_map_lot_detail(session, card.id)
        assert payload["auction_timing_kind"] == "auction"
        assert payload["auction_at"] is None


def test_new_exact_gis_observation_replaces_old_conflict_but_shallow_list_cannot(factory, monkeypatch):
    native = IDs[1]
    with factory() as session:
        expected = _auction(native)
        card = _persist(session, _fetch(monkeypatch, native, expected), "legacy")
        conflict = {**expected, "biddingDate": "2027-01-14T07:00:00Z"}
        _persist(session, _fetch(monkeypatch, native, conflict), "legacy")
        partial = TorgiGovClient()._normalize_api_lot({k: v for k, v in expected.items() if k != "auctionStartDate"})
        _persist(session, partial, "legacy")
        assert build_map_lot_detail(session, card.id)["auction_at"] is None
        _persist(session, _fetch(monkeypatch, native, expected), "legacy")
        assert build_map_lot_detail(session, card.id)["auction_at"] == "2027-01-14T09:00:00+03:00"


@pytest.mark.parametrize("writer", ["legacy", "batch"])
@pytest.mark.parametrize(
    ("title", "description", "expected"),
    [
        (
            "Нежилое помещение",
            "Нежилое помещение, назначение - нежилое, местонахождение: "
            "Ярославская обл., г. Ярославль, пр-д Мышкинский, д. 10, помещ. 72. "
            "Собственник имущества - Организация.",
            "Ярославская обл., г. Ярославль, пр-д Мышкинский, д. 10, помещ. 72",
        ),
        (
            "Продажа земельного участка с описанием местоположения: Российская Федерация, "
            "Ярославская область, городской округ город Ярославль, город Ярославль, улица Районная, за домом 16",
            "Российская Федерация, Ярославская область, городской округ город Ярославль, "
            "город Ярославль, улица Районная, за домом 16",
            "Российская Федерация, Ярославская область, городской округ город Ярославль, "
            "город Ярославль, улица Районная, за домом 16",
        ),
    ],
)
def test_exact_gis_assembles_gis_only_address_and_hydrates_map(
    factory, monkeypatch, writer, title, description, expected,
):
    native = IDs[1]
    old = _auction(native)
    old.pop("address")
    data = {**old, "lotName": title, "lotDescription": description}
    with factory() as session:
        card = _persist(session, _fetch(monkeypatch, native, old), writer)
        assert card.address is None
        card_id = card.id
        _persist(session, _fetch(monkeypatch, native, data), writer)
        session.expire_all()
        result = build_map_lot_detail(session, card_id)
        assert result["address"] == expected
        assert result["auction_at"] == "2027-01-14T09:00:00+03:00"


@pytest.mark.parametrize(
    ("patch", "expected"),
    [
        ({"lotDescription": "Помещение (https://invest76.ru/real-estates/adres/)"}, None),
        ({"recommendations": [{"lotDescription": "местонахождение: "
                               "Ярославская обл., г. Ярославль, ул. Кирпичная, д. 9"}]}, None),
        ({"lotDescription": "местонахождение: г. Москва, ул. Тверская, д. 9"}, None),
        ({"lotDescription": "местонахождение: Ярославская обл., г. Ярославль, ул. Кирпичная, д. 9; "
                            "местонахождение: Ярославская обл., г. Ярославль, ул. Кирпичная, д. 11"}, None),
        ({"lotDescription": "местонахождение: Ярославская обл., г. Ярославль, ул. Кирпичная, д. 9",
          "cadastralNumber": "76:23:010101:123, 76:23:010101:456"}, None),
        ({"address": "Ярославская обл., г. Ярославль, ул. Кирпичная, д. 9. Ссылка на объект торгов https://invest76.ru/a/"},
         "Ярославская обл., г. Ярославль, ул. Кирпичная, д. 9"),
    ],
)
def test_gis_location_recovery_rejects_unsafely_scoped_address(monkeypatch, patch, expected):
    native = IDs[0]
    data = _auction(native)
    data.pop("address")
    data.update(patch)
    assert _fetch(monkeypatch, native, data).address == expected
