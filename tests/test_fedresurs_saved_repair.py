from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, GeoFailure, ProcessedLot, SourceHealthState, SourceLot
from bankrotai.services.fedresurs_saved_repair import repair_saved_fedresurs


def seed(session, *, status="BiddingDeclared", description=None, classifiers=None, address=None):
    guid = "0bfb1414-f35a-4333-90b1-4cc43f356eee"
    description = description or "Квартира. Республика Карелия, г. Петрозаводск, ул. Ленина, д. 1"
    p = ProcessedLot(external_id=f"{guid}:1", source="fedresurs", source_system="fedresurs.ru",
        title=description, description=description, category="other", auction_status="unknown", address=address,
        current_geo_lat=61.78, current_geo_lon=34.35, current_geo_source="nspd")
    c = CanonicalLot(canonical_key="fedresurs:test", title=description, category="other")
    session.add_all([p,c]);session.flush()
    r = SourceLot(canonical_lot_id=c.id, processed_lot_id=p.id, source_system=p.source_system,
        external_id=p.external_id, title=description, category="other", source_status="unknown", address=address,
        last_seen_at=datetime(2026,12,5), raw_data={"bidding":{},"card":{},"lot":{
            "number":1,"tradeObject":description,"status":{"code":status},"classifiers":classifiers or []},
            "ingestion_observed_at":"2026-12-05T00:00:00"})
    session.add(r)
    session.add(SourceHealthState(source_system="fedresurs.ru", metadata_json={"fedresurs_access_refused_at":"2026-12-05"}))
    session.commit()
    return p,r,c


@pytest.fixture
def session():
    engine=create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def test_preview_apply_and_replay_preserve_geo_source_age_and_access_hold(session):
    p,r,c=seed(session,status="Finished")
    preview=repair_saved_fedresurs(session)
    assert preview["counts"]=={"address":1,"category":1,"status":1}
    assert p.address is None and not p.is_archived
    result=repair_saved_fedresurs(session,apply=True,expected_plan_sha256=preview["plan_sha256"])
    assert result["applied"]==1
    assert p.address==r.address==c.address=="Республика Карелия, г. Петрозаводск, ул. Ленина, д. 1"
    assert p.category==r.category==c.category=="apartment"
    assert p.auction_status==r.source_status=="closed" and p.is_archived and r.is_archived and not r.is_active
    assert (p.current_geo_lat,p.current_geo_lon,p.current_geo_source)==(61.78,34.35,"nspd")
    assert r.last_seen_at==datetime(2026,12,5)
    assert r.raw_data["ingestion_observed_at"]=="2026-12-05T00:00:00"
    assert session.query(SourceHealthState).one().metadata_json=={"fedresurs_access_refused_at":"2026-12-05"}
    assert repair_saved_fedresurs(session)["planned"]==0


def test_repair_queues_missing_geo_without_overwriting_existing_address(session):
    p,r,_=seed(session)
    p.current_geo_lat=p.current_geo_lon=p.current_geo_source=None
    session.add(GeoFailure(lot_id=p.id,status="deferred_no_match",attempt_count=4,error_message="No reliable coordinates"))
    session.commit()
    preview=repair_saved_fedresurs(session)
    repair_saved_fedresurs(session,apply=True,expected_plan_sha256=preview["plan_sha256"])
    failure=session.query(GeoFailure).one()
    assert p.needs_geo_check and p.geo_input_hash is None
    assert failure.status=="queued" and failure.attempt_count==0
    assert p.current_geo_lat is None


def test_changed_or_reviewed_record_cannot_apply_stale_plan(session):
    p,_,_=seed(session)
    preview=repair_saved_fedresurs(session)
    p.review_status="approved";session.flush()
    with pytest.raises(ValueError,match="stale"):
        repair_saved_fedresurs(session,apply=True,expected_plan_sha256=preview["plan_sha256"])
    assert p.address is None


def test_false_property_is_flagged_for_review_without_archiving_or_deleting(session):
    p,r,_=seed(session,description="Орг.техн. (монитор 2 шт.)",classifiers=["Книги, предметы искусства, издания"])
    preview=repair_saved_fedresurs(session)
    assert preview["counts"]=={"sale_eligibility":1}
    repair_saved_fedresurs(session,apply=True,expected_plan_sha256=preview["plan_sha256"])
    assert r.raw_data["source_sale_eligibility"] is False and p.needs_human_review
    assert not p.is_archived and not r.is_archived
    assert repair_saved_fedresurs(session)["planned"]==0
