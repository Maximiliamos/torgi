from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, LotGeoSnapshot, ProcessedLot, SourceLot
from bankrotai.services.map_view import (
    build_map_lot_detail,
    build_map_lot_statistics,
    build_map_lots_response,
    extract_map_image_urls,
)


def test_map_images_accept_only_public_http_urls_and_remove_duplicates() -> None:
    raw = {
        "photos": [
            {"url": "https://example.test/one.jpg"},
            {"thumbnail": "//example.test/two.jpg"},
            {"image_url": "javascript:alert(1)"},
            {"photo_url": "file:///private/photo.jpg"},
            {"url": "https://example.test/one.jpg"},
        ]
    }

    assert extract_map_image_urls(raw) == [
        "https://example.test/one.jpg",
        "https://example.test/two.jpg",
    ]


def test_map_payload_lists_every_publication_merged_into_primary_lot() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        primary = ProcessedLot(
            external_id="primary",
            source="test",
            source_system="tbankrot.ru",
            title="Основная публикация",
            description="",
            category="land",
            current_price=Decimal("1000000"),
            lot_url="https://example.test/procedures/190/1",
            cadastral_number="76:23:010101:101",
            auction_status="active",
            current_geo_lat=57.6,
            current_geo_lon=39.8,
            current_geo_source="test",
            current_geo_confidence="high",
        )
        session.add(primary)
        session.flush()
        duplicate = ProcessedLot(
            external_id="duplicate",
            source="test",
            source_system="torgi.gov.ru",
            title="Публикация ГИС Торги",
            description="",
            category="land",
            current_price=Decimal("1100000"),
            lot_url="https://example.test/procedures/190/1",
            cadastral_number="76:23:010101:101",
            auction_status="active",
            duplicate_of_id=primary.id,
        )
        session.add(duplicate)
        session.flush()
        canonical = CanonicalLot(
            canonical_key="map-group", legacy_processed_lot_id=primary.id, title=primary.title, category="land"
        )
        session.add(canonical)
        session.flush()
        session.add_all(
            [
                SourceLot(
                    canonical_lot_id=canonical.id,
                    processed_lot_id=primary.id,
                    source_system="tbankrot.ru",
                    external_id="primary",
                    source_url="https://example.test/tbankrot",
                    application_deadline=datetime(2026, 8, 23, 19, 30),
                    auction_at=datetime(2026, 8, 25, 10),
                    procedure_number="own-auction",
                    current_price=Decimal("1000000"),
                    next_interval_price=Decimal("950000"),
                    next_price_reduction_at=datetime(2026, 8, 24, 10, 0),
                    raw_data={"minimum_price": 500000, "image_urls": ["https://example.test/own.jpg"],
                              "verified_source_fields": {"current_price": {"value": "1E+6",
                                  "sha256": "a"*64, "checked_at_utc": "2026-08-22T12:00:00+00:00"}}},
                    last_seen_at=datetime(2026, 8, 22, 12, 0),
                ),
                SourceLot(
                    canonical_lot_id=canonical.id,
                    processed_lot_id=duplicate.id,
                    source_system="torgi.gov.ru",
                    external_id="duplicate",
                    source_url="https://example.test/gis",
                    application_deadline=datetime(2030, 1, 1),
                    auction_at=datetime(2030, 1, 2),
                    procedure_number="different-auction",
                    raw_data={"image_urls": ["https://example.test/other.jpg"]},
                ),
                LotGeoSnapshot(
                    lot_id=primary.id,
                    geo_source="test",
                    geo_method="fixture",
                    geo_confidence="high",
                    centroid_lat=57.6,
                    centroid_lon=39.8,
                ),
            ]
        )
        session.commit()
        primary_id = primary.id
        duplicate_id = duplicate.id

        response = build_map_lots_response(session, city_slug=None, include_archived=False, limit=100)
        detail = build_map_lot_detail(session, primary_id)
        duplicate_detail = build_map_lot_detail(session, duplicate_id)
        assert duplicate_detail is not None and detail is not None
        assert duplicate_detail["publication_identity_key"] == detail["publication_identity_key"]
        assert len(detail["publication_identity_key"]) == 64
        # Even a persisted duplicate link must not put another lot's card in the UI.
        duplicate.lot_url = "https://example.test/procedures/190/1#different-lot"
        duplicate.cadastral_numbers = ["76:23:010101:101", "76:23:010101:102"]
        hidden = build_map_lot_detail(session, primary_id)
        other = build_map_lot_detail(session, duplicate_id)
        assert hidden is not None and other is not None
        assert [item["processed_lot_id"] for item in hidden["sources"]] == [primary_id]
        assert other["publication_identity_key"] != hidden["publication_identity_key"]

    assert response["total"] == 1
    assert detail is not None
    publications = detail["sources"]
    assert [item["processed_lot_id"] for item in publications] == [primary_id, duplicate_id]
    assert [item["is_primary"] for item in publications] == [True, False]
    assert [item["url"] for item in publications] == [
        "https://example.test/tbankrot",
        "https://example.test/gis",
    ]
    assert detail["application_deadline"] == "2026-08-23T19:30:00+03:00"
    assert detail["auction_at"] == "2026-08-25T10:00:00+03:00"
    assert detail["procedure_number"] == "own-auction"
    assert detail["image_urls"] == ["https://example.test/own.jpg"]
    assert detail["gis_torgi_url"] is None
    assert detail["minimum_price"] == 500000
    assert detail["price_observed_at"] == "2026-08-22T12:00:00Z"
    assert detail["next_interval_price"] == 950000
    assert detail["next_price_reduction_at"] == "2026-08-24T10:00:00+03:00"


def test_missing_exact_source_does_not_borrow_another_publication_facts():
    from bankrotai.services.map_view import _map_lot_payload
    lot = ProcessedLot(id=1, external_id="own", source_system="own.ru", source="own", title="Участок",
                       description="", category="land", source_url="https://own.ru/1")
    other = ProcessedLot(id=2, external_id="other", source_system="other.ru", title="Другие торги")
    source = SourceLot(external_id="other", source_system="other.ru", source_url="https://other.ru/2",
                       application_deadline=datetime(2030, 1, 1), auction_at=datetime(2030, 1, 2),
                       procedure_number="other-procedure", raw_data={"minimum_price": 500, "image_urls": ["https://other.ru/photo.jpg"]})
    geo = LotGeoSnapshot(centroid_lat=57, centroid_lon=39)
    detail = _map_lot_payload(lot, geo, [(other, source)])
    assert detail["application_deadline"] is detail["auction_at"] is detail["procedure_number"] is None
    assert detail["minimum_price"] is None
    assert detail["price_observed_at"] is None
    assert detail["image_urls"] == []
    assert detail["source_url"] == "https://own.ru/1"
    assert len(detail["sources"]) == 1


@pytest.mark.parametrize("current", [None, (58.0, 40.0)])
def test_map_detail_cannot_revive_an_invalidated_historical_geo(current):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = ProcessedLot(source="test", source_system="test", external_id="stale-geo", title="Участок",
                           category="land", current_geo_lat=current[0] if current else None,
                           current_geo_lon=current[1] if current else None,
                           current_geo_source="nspd", current_geo_confidence="high")
        session.add(lot)
        session.flush()
        session.add(LotGeoSnapshot(lot_id=lot.id, centroid_lat=57.0, centroid_lon=39.0,
                                   geometry_json={"type": "Point", "coordinates": [39.0, 57.0]},
                                   geo_source="old", geo_method="fixture", geo_confidence="high", metadata_json={"old_asset": True}))
        session.commit()
        result = build_map_lot_detail(session, lot.id)
        if current is None:
            assert result is not None
            assert result["lat"] is None and result["lon"] is None
            assert result["geometry"] is None
            assert result["geo_source"] is None
        else:
            assert result["lat"] == 58.0 and result["lon"] == 40.0
            assert result["geometry"] is None
            assert result["geo_source"] == "nspd"
        assert not session.new and not session.dirty
    engine.dispose()


def test_map_detail_displays_initial_price_when_current_price_is_not_published() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = ProcessedLot(
            external_id="cdtrf:391603",
            source="cdtrf.ru",
            source_system="cdtrf.ru",
            title="Квартира в Каспийске",
            description="",
            category="apartment",
            start_price=Decimal("7254000"),
            current_price=None,
            auction_status="active",
            current_geo_lat=42.9085,
            current_geo_lon=47.6157,
            current_geo_source="address",
            current_geo_confidence="high",
        )
        session.add(lot)
        session.flush()
        session.add(LotGeoSnapshot(
            lot_id=lot.id,
            geo_source="address",
            geo_method="fixture",
            geo_confidence="high",
            centroid_lat=42.9085,
            centroid_lon=47.6157,
        ))
        session.commit()
        lot_id = lot.id

        detail = build_map_lot_detail(session, lot_id)

    assert detail is not None
    assert detail["current_price"] is None
    assert detail["start_price"] == 7_254_000
    assert detail["sources"][0]["price"] == 7_254_000


@pytest.mark.parametrize(
    ("limit", "expected_returned", "expected_truncated"),
    [(2, 2, True), (3, 3, False), (4, 3, False)],
)
def test_map_payload_reports_viewport_truncation(
    limit: int,
    expected_returned: int,
    expected_truncated: bool,
) -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for index in range(3):
            lot = ProcessedLot(
                external_id=f"viewport-{index}",
                source="test",
                source_system="test",
                title=f"Лот {index}",
                description="",
                category="land",
                auction_status="active",
                current_geo_lat=57.6 + index / 100,
                current_geo_lon=39.8 + index / 100,
                current_geo_source="test",
                current_geo_confidence="high",
            )
            session.add(lot)
            session.flush()
            session.add(
                LotGeoSnapshot(
                    lot_id=lot.id,
                    geo_source="test",
                    geo_method="fixture",
                    geo_confidence="high",
                    centroid_lat=57.6 + index / 100,
                    centroid_lon=39.8 + index / 100,
                )
            )
        session.commit()

        response = build_map_lots_response(
            session,
            city_slug=None,
            include_archived=False,
            limit=limit,
        )

    assert response["returned"] == expected_returned
    assert response["limit"] == limit
    assert response["truncated"] is expected_truncated




@pytest.mark.parametrize("terminal_status", ["closed", "completed", "finished", "expired", "cancelled"])
def test_active_map_hides_terminal_status_even_if_archive_flag_lags(terminal_status: str) -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = ProcessedLot(
            external_id=f"terminal-{terminal_status}",
            source="rus-on",
            source_system="rus-on.ru",
            title="Завершённый лот",
            description="",
            category="real_estate",
            auction_status=terminal_status,
            is_archived=False,
            current_geo_lat=55.79,
            current_geo_lon=38.44,
            current_geo_source="address",
            current_geo_confidence="high",
        )
        session.add(lot)
        session.flush()
        session.add(LotGeoSnapshot(
            lot_id=lot.id,
            geo_source="address",
            geo_method="fixture",
            geo_confidence="high",
            centroid_lat=55.79,
            centroid_lon=38.44,
        ))
        session.commit()

        active = build_map_lots_response(
            session, city_slug=None, include_archived=False, limit=100,
        )
        history = build_map_lots_response(
            session, city_slug=None, include_archived=True, limit=100,
        )

    assert active["items"] == []
    assert [item["status"] for item in history["items"]] == [terminal_status]


def test_map_filters_by_subject_and_start_price_in_database() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        fixtures = (
            ("yaroslavl-low", "76", "500000", 57.6, 39.8),
            ("yaroslavl-high", "76", "1500000", 57.7, 39.9),
            ("moscow-low", "77", "700000", 55.7, 37.6),
        )
        for external_id, region_code, start_price, lat, lon in fixtures:
            lot = ProcessedLot(
                external_id=external_id,
                source="test",
                source_system="test",
                title=external_id,
                description="",
                category="real_estate",
                region_code=region_code,
                start_price=Decimal(start_price),
                auction_status="active",
                current_geo_lat=lat,
                current_geo_lon=lon,
                current_geo_source="test",
                current_geo_confidence="high",
            )
            session.add(lot)
            session.flush()
            session.add(LotGeoSnapshot(
                lot_id=lot.id,
                geo_source="test",
                geo_method="fixture",
                geo_confidence="high",
                centroid_lat=lat,
                centroid_lon=lon,
            ))
        session.commit()

        response = build_map_lots_response(
            session,
            city_slug=None,
            region_code="76",
            max_start_price=1_000_000,
            include_archived=False,
            limit=100,
        )

    assert response["total"] == 1
    assert [item["title"] for item in response["items"]] == ["yaroslavl-low"]
    assert response["items"][0]["start_price"] == 500000.0
    assert response["items"][0]["region_code"] == "76"


def test_map_response_reuses_precomputed_statistics_across_viewports() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = ProcessedLot(
            external_id="cached-statistics",
            source="test",
            source_system="test",
            title="Лот",
            description="",
            category="land",
            auction_status="active",
            current_geo_lat=57.6,
            current_geo_lon=39.8,
            current_geo_source="test",
            current_geo_confidence="high",
        )
        session.add(lot)
        session.flush()
        session.add(LotGeoSnapshot(
            lot_id=lot.id,
            geo_source="test",
            geo_method="fixture",
            geo_confidence="high",
            centroid_lat=57.6,
            centroid_lon=39.8,
        ))
        session.commit()

        statistics = build_map_lot_statistics(session, city_slug=None)
        first = build_map_lots_response(
            session,
            city_slug=None,
            west=39,
            south=57,
            east=40,
            north=58,
            statistics=statistics,
        )
        second = build_map_lots_response(
            session,
            city_slug=None,
            west=38,
            south=56,
            east=41,
            north=59,
            statistics=statistics,
        )

    assert statistics["total"] == 1
    assert first["total"] == second["total"] == 1
    assert first["mapped_total"] == second["mapped_total"] == 1
    assert first["items"][0]["id"] == second["items"][0]["id"]


def test_map_response_can_defer_cold_full_dataset_statistics() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = ProcessedLot(
            external_id="deferred-statistics",
            source="test",
            source_system="test",
            title="Visible lot",
            description="",
            category="land",
            auction_status="active",
            current_geo_lat=57.6,
            current_geo_lon=39.8,
            current_geo_source="test",
            current_geo_confidence="high",
        )
        session.add(lot)
        session.flush()
        session.add(LotGeoSnapshot(
            lot_id=lot.id,
            geo_source="test",
            geo_method="fixture",
            geo_confidence="high",
            centroid_lat=57.6,
            centroid_lon=39.8,
        ))
        second_lot = ProcessedLot(
            external_id="deferred-statistics-2",
            source="test",
            source_system="test",
            title="Second visible lot",
            description="",
            category="land",
            auction_status="active",
            current_geo_lat=57.7,
            current_geo_lon=39.9,
            current_geo_source="test",
            current_geo_confidence="high",
        )
        session.add(second_lot)
        session.flush()
        session.add(LotGeoSnapshot(
            lot_id=second_lot.id,
            geo_source="test",
            geo_method="fixture",
            geo_confidence="high",
            centroid_lat=57.7,
            centroid_lon=39.9,
        ))
        session.commit()

        response = build_map_lots_response(
            session,
            city_slug=None,
            limit=250,
            west=20,
            south=45,
            east=60,
            north=70,
            defer_statistics=True,
        )

    assert response["returned"] == 2
    assert response["mapped_total"] == 2
    assert response["statistics_exact"] is False

    with Session(engine) as session:
        truncated = build_map_lots_response(
            session,
            city_slug=None,
            limit=1,
            west=20,
            south=45,
            east=60,
            north=70,
            defer_statistics=True,
        )
    assert truncated["returned"] == 1
    assert truncated["truncated"] is True
    assert truncated["total"] == 2
    assert truncated["without_coordinates"] == 0



def test_exact_map_detail_warns_about_old_status_without_changing_it():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = ProcessedLot(source_system="torgi.gov.ru", external_id="torgi_gov:100_1",
                           category="land", title="Лот", auction_status="active")
        canonical = CanonicalLot(canonical_key="map-review", title="Лот", category="land")
        session.add_all((lot, canonical))
        session.flush()
        source = SourceLot(canonical_lot_id=canonical.id, processed_lot_id=lot.id,
                           source_system=lot.source_system, external_id=lot.external_id,
                           source_status="active", is_archived=False,
                           application_deadline=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=3))
        session.add(source)
        session.commit()
        result = build_map_lot_detail(session, lot.id)
        assert result is not None
        assert result["status"] == "active"
        assert result["status_verification"]["state"] == "needs_review"
        assert not lot.is_archived and not session.dirty
