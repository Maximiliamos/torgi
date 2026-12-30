from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from bankrotai.db import AuditLog, MapDataset, ProcessedLot, SourceLot
from bankrotai.services.map_audited_transition import audited_transition_ids
from bankrotai.services.publication_closure import apply_observed_closure
from test_gis_batch_persistence import make_lot, sessions
from test_map_lifecycle import publication


def test_fresh_primary_closure_preserves_history_and_certifies_only_its_map_removal():
    factory = sessions()
    lot_id = publication(factory)
    checked = datetime.now(timezone.utc) + timedelta(seconds=1)
    with factory() as s:
        source = s.scalar(select(SourceLot))
        before_seen = source.last_seen_at
        detail = make_lot(source.external_id, source.source_system)
        detail.auction_status = "closed"
        detail.current_price = 99999
        detail.address = "Different address must never be copied by status refresh"
        assert apply_observed_closure(s, source_id=source.id, detail=detail,
                                      fetched_at=checked, run_id="exact-test")
        s.commit()
        lot = s.get(ProcessedLot, lot_id)
        assert lot.is_archived and lot.auction_status == source.source_status == "closed"
        assert source.is_archived and not source.is_active
        assert source.last_seen_at == before_seen
        assert lot.current_price != detail.current_price and lot.address != detail.address
        event = s.scalar(select(AuditLog).where(AuditLog.action == "exact_source_closure_refresh"))
        assert event.metadata_json["before"]["processed_status"] == "active"
        previous = MapDataset(version="old-r14", published_at=checked.replace(tzinfo=None)-timedelta(hours=1))
        candidate = MapDataset(version="new-r14", created_at=checked.replace(tzinfo=None)+timedelta(seconds=1))
        s.add_all([previous, candidate]); s.flush()
        args = dict(previous=previous, candidate=candidate, old_points={lot_id: {}}, new_ids=set())
        assert audited_transition_ids(s, **args) == {lot_id}
        candidate.created_at += timedelta(days=9)
        event.created_at = checked.replace(tzinfo=None)
        s.flush()
        assert audited_transition_ids(s, **args) == {lot_id}
        source.last_seen_at = candidate.created_at
        s.flush()
        assert audited_transition_ids(s, **args) == set()
        source.last_seen_at = before_seen
        source.raw_data = {**source.raw_data, "verified_source_fields": {"auction_status": {
            **source.raw_data["verified_source_fields"]["auction_status"], "source_url": "https://different.test/"}}}
        s.flush()
        assert audited_transition_ids(s, **args) == set()


@pytest.mark.parametrize("status", ["active", "scheduled", "unknown", "Прием заявок окончен"])
def test_elapsed_dates_without_explicit_closed_status_never_archive_a_lot(status):
    factory = sessions()
    lot_id = publication(factory)
    with factory() as s:
        source = s.scalar(select(SourceLot))
        detail = make_lot(source.external_id, source.source_system)
        detail.auction_status = status
        detail.auction_at = datetime(2000, 1, 1)
        assert not apply_observed_closure(s, source_id=source.id, detail=detail,
                                          fetched_at=datetime.now(timezone.utc), run_id="test")
        assert not s.get(ProcessedLot, lot_id).is_archived


def test_stale_closure_cannot_overwrite_a_newer_primary_observation():
    factory = sessions()
    lot_id = publication(factory)
    with factory() as s:
        source = s.scalar(select(SourceLot))
        detail = make_lot(source.external_id, source.source_system)
        detail.auction_status = "closed"
        with pytest.raises(ValueError, match="newer primary observation"):
            apply_observed_closure(s, source_id=source.id, detail=detail,
                                   fetched_at=datetime.now(timezone.utc)-timedelta(days=1), run_id="test")
        assert not s.get(ProcessedLot, lot_id).is_archived
