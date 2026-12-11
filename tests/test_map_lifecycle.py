from datetime import datetime

import pytest
from sqlalchemy import select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.services.map_builder import build_map_dataset, map_source_fingerprint
from bankrotai.services.map_view import build_map_lots_response
from test_gis_batch_persistence import make_lot, sessions
from bankrotai.logic import persist_lot


def publication(factory):
    with factory() as s:
        lot = make_lot("exact-sale", "bidexpert.ru")
        persist_lot(s, lot)
        s.flush()
        row = s.scalar(select(ProcessedLot))
        row.current_geo_lat, row.current_geo_lon = 57.6261, 39.8845
        row.current_geo_source, row.current_geo_confidence = "test", "high"
        s.commit()
        return row.id


@pytest.mark.parametrize("status", ["closed", " COMPLETED ", "Торги завершены", "Торги отменены"])
def test_source_closure_excludes_stale_active_projection_from_api_and_tiles(status):
    factory = sessions()
    lot_id = publication(factory)
    with factory() as s:
        before = map_source_fingerprint(s)
        source = s.scalar(select(SourceLot))
        source.source_status = status
        s.commit()
        assert map_source_fingerprint(s) != before
        response = build_map_lots_response(s, city_slug=None, include_archived=False, limit=100)
        assert response["items"] == [] and response["total"] == 0
        # History remains available and neither record is destroyed/rewritten.
        assert build_map_lots_response(s, city_slug=None, include_archived=True, limit=100)["total"] == 1
        assert s.get(ProcessedLot, lot_id).auction_status == "active"
    assert build_map_dataset(factory)["point_count"] == 0


def test_another_publication_and_past_deadline_do_not_close_the_primary_sale():
    factory = sessions()
    publication(factory)
    with factory() as s:
        source = s.scalar(select(SourceLot))
        source.application_deadline = datetime(2000, 1, 1)
        s.add(SourceLot(source_system=source.source_system, external_id="another-sale",
                        canonical_lot_id=source.canonical_lot_id,
                        source_status="closed"))
        s.commit()
        assert build_map_lots_response(s, city_slug=None, include_archived=False, limit=100)["total"] == 1
    assert build_map_dataset(factory)["point_count"] == 1


def test_closed_source_is_not_part_of_the_active_geo_backlog():
    from bankrotai.services.geo_backfill import geocoding_progress
    factory = sessions()
    lot_id = publication(factory)
    with factory() as s:
        lot = s.get(ProcessedLot, lot_id)
        lot.current_geo_lat = lot.current_geo_lon = None
        source = s.scalar(select(SourceLot))
        source.source_status = "closed"
        s.commit()
        progress = geocoding_progress(s)
        assert progress["total"] == 0 and progress["actionable_remaining"] == 0


@pytest.mark.parametrize("status", ["Прием заявок окончен", "Приём заявок завершен", "не закрыт"])
def test_end_of_application_period_is_not_a_terminal_sale_status(status):
    factory = sessions()
    publication(factory)
    with factory() as s:
        s.scalar(select(SourceLot)).source_status = status
        s.commit()
        assert build_map_lots_response(s, city_slug=None, include_archived=False, limit=100)["total"] == 1
