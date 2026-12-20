from dataclasses import asdict

import pytest
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, LotIssueReport, ProcessedLot, SourceLot
from bankrotai.domain import NormalizedLot
from bankrotai.logic import persist_lot
from bankrotai.services.reported_lot_repair import repair_reported_lots


def fixture(review_status=None):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = Session(engine)
    lot = NormalizedLot(external_id="test:1", source="test", source_system="test.ru",
                        title="Земельный участок", description="Продажа участка",
                        category="land", region_slug="76", region_name="Ярославская область",
                        address="Старый адрес", cadastral_number="76:23:0000001:123", vin=None,
                        area=None, start_price=100, current_price=10, auction_status="active",
                        lot_url="https://test.ru/1", source_url="https://test.ru/1",
                        detail_level="detail", raw_data={"cadastral_numbers": ["76:23:0000001:123"]})
    record = persist_lot(session, lot, isolate_source=True)
    record.review_status = review_status
    record.current_geo_lat, record.current_geo_lon = 57.1, 39.1
    session.add(LotIssueReport(lot_id=record.id, user_id="operator", content="Неверная цена и адрес"))
    session.commit()
    lot.start_price = 1000
    lot.current_price = None
    lot.address = "Новый адрес"
    evidence = [{"lot_id": record.id, "normalized": asdict(lot)}]
    return session, record, evidence


def test_preview_is_readonly_and_reviewed_rows_are_protected():
    session, record, evidence = fixture("approved")
    plan = repair_reported_lots(session, evidence=evidence)
    assert plan["protected"] == 1
    assert not session.dirty
    states = {item["lot_id"]: item["expected_state"] for item in plan["items"]}
    repair_reported_lots(session, evidence=evidence, expected_states=states, apply=True)
    session.flush()
    assert record.address == "Старый адрес"
    assert record.review_status == "approved"
    assert float(record.start_price) == 100


def test_exact_repair_keeps_review_and_clears_stale_price_and_geo():
    session, record, evidence = fixture("maybe")
    plan = repair_reported_lots(session, evidence=evidence, allow_reviewed_source_fields=True)
    states = {item["lot_id"]: item["expected_state"] for item in plan["items"]}
    repair_reported_lots(session, evidence=evidence, expected_states=states, apply=True, allow_reviewed_source_fields=True)
    session.flush()
    source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == record.id))
    canonical = session.get(CanonicalLot, source.canonical_lot_id)
    assert record.review_status == "maybe"
    assert record.current_price is source.current_price is None
    assert record.address == source.address == canonical.address == "Новый адрес"
    assert float(record.start_price) == float(source.start_price) == 1000
    assert record.current_geo_lat is None and record.needs_geo_check
    assert not repair_reported_lots(session, evidence=evidence)["items"][0]["changes"]


def test_changed_identity_or_stale_preview_never_writes():
    session, record, evidence = fixture()
    plan = repair_reported_lots(session, evidence=evidence)
    states = {item["lot_id"]: item["expected_state"] for item in plan["items"]}
    record.address = "Concurrent edit"
    session.flush()
    with pytest.raises(ValueError, match="stale"):
        repair_reported_lots(session, evidence=evidence, expected_states=states, apply=True)
    evidence[0]["normalized"]["external_id"] = "test:2"
    with pytest.raises(ValueError, match="identity mismatch"):
        repair_reported_lots(session, evidence=evidence)


def test_receivable_is_archived_without_deleting_report_or_review():
    session, record, evidence = fixture("rejected")
    evidence[0]["normalized"].update(category="receivables", title="Право требования по ДДУ на квартиру")
    plan = repair_reported_lots(session, evidence=evidence, allow_reviewed_source_fields=True)
    states = {item["lot_id"]: item["expected_state"] for item in plan["items"]}
    repair_reported_lots(session, evidence=evidence, expected_states=states, apply=True, allow_reviewed_source_fields=True)
    session.flush()
    assert record.is_archived and not record.needs_geo_check
    assert record.review_status == "rejected"
    assert session.scalar(select(func.count()).select_from(LotIssueReport)) == 1


def test_poisoned_source_cadastre_does_not_overwrite_shared_canonical():
    session, record, evidence = fixture()
    source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == record.id))
    old = session.get(CanonicalLot, source.canonical_lot_id)
    session.add(SourceLot(canonical_lot_id=old.id, source_system="another.ru", external_id="other:1"))
    session.commit()
    evidence[0]["normalized"]["cadastral_number"] = "43:40:0000421:359"
    evidence[0]["normalized"]["raw_data"]["cadastral_numbers"] = ["43:40:0000421:359"]
    plan = repair_reported_lots(session, evidence=evidence)
    states = {item["lot_id"]: item["expected_state"] for item in plan["items"]}
    repair_reported_lots(session, evidence=evidence, expected_states=states, apply=True)
    session.flush()
    assert source.canonical_lot_id != old.id
    assert old.cadastral_number == "76:23:0000001:123"
    assert session.get(CanonicalLot, source.canonical_lot_id).cadastral_number == record.cadastral_number


def test_orphaned_exact_source_is_relinked_without_duplicate_source_rows():
    session, record, evidence = fixture()
    source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == record.id))
    source.processed_lot_id = None
    session.commit()
    plan = repair_reported_lots(session, evidence=evidence)
    assert plan["items"][0]["restore_source_provenance"]
    states = {item["lot_id"]: item["expected_state"] for item in plan["items"]}
    repair_reported_lots(session, evidence=evidence, expected_states=states, apply=True)
    session.flush()
    assert source.processed_lot_id == record.id
    assert session.scalar(select(func.count()).select_from(SourceLot)) == 1


def test_preexisting_closed_status_repairs_inconsistent_archive_flags():
    session, record, evidence = fixture()
    record.auction_status = "closed"
    record.is_archived = False
    session.commit()
    evidence[0]["normalized"].update(auction_status="closed", region_slug=None, region_name=None)
    preview = repair_reported_lots(session, evidence=evidence)
    states = {item["lot_id"]: item["expected_state"] for item in preview["items"]}
    repair_reported_lots(session, evidence=evidence, expected_states=states, apply=True)
    session.flush()
    source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == record.id))
    assert record.is_archived and source.is_archived and not source.is_active
    assert record.region_code == "76" and record.region_name == "Ярославская область"



def test_gallery_dry_run_reports_observed_count_only_for_exact_bidexpert():
    from types import SimpleNamespace
    from bankrotai.services.reported_lot_repair import _gallery_preview_change

    record = SimpleNamespace(source_system="bidexpert.ru", external_id="bidexpert:1234")
    lot = SimpleNamespace(raw_data={"bidexpert_gallery_v1": {
        "source_system": "bidexpert.ru", "external_id": "bidexpert:1234",
        "image_urls": ["https://torgi.gov.ru/new/file-store/v1/123456789012345678901234?disposition=inline"],
    }})
    change = _gallery_preview_change(record, None, lot)
    assert change["before"] == 0 and change["after"] == 1
    assert len(change["observation_sha256"]) == 64
    assert _gallery_preview_change(record, lot, lot) is None
    lot.raw_data["bidexpert_gallery_v1"]["external_id"] = "bidexpert:1235"
    assert _gallery_preview_change(record, None, lot) is None


def test_tbankrot_stale_step_price_preview_preserves_a_newer_price():
    session, record, evidence = fixture()
    source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == record.id))
    record.source_system = source.source_system = "tbankrot.ru"
    record.external_id = source.external_id = "tbankrot:177"
    lot = evidence[0]["normalized"]
    lot.update(source_system="tbankrot.ru", external_id="tbankrot:177", raw_data={
        "detail_identity_verified": True,
        "detail_external_id": "tbankrot:177",
        "detail_current_price_rejected_as_auction_step": 10,
        "repair_observed_fields": ["current_price"],
    })
    session.commit()
    plan = repair_reported_lots(session, evidence=evidence)["items"][0]
    assert plan["changes"]["current_price"] == {"before": 10.0, "after": None}
    source.current_price = 11
    session.commit()
    new_plan = repair_reported_lots(session, evidence=evidence)["items"][0]
    assert "current_price" not in new_plan["changes"]
    assert float(record.current_price) == 10
    assert float(source.current_price) == 11


@pytest.mark.parametrize(("stored_status", "incoming_status", "fields"), [
    ("expired", "active", ["start_price"]),
    ("active", "expired", ["start_price", "auction_status"]),
    ("active", "unknown", ["start_price", "auction_status"]),
])
def test_partial_or_inferred_status_observation_cannot_archive_projections(stored_status, incoming_status, fields):
    session, record, evidence = fixture()
    record.auction_status = stored_status
    lot = evidence[0]["normalized"]
    lot.update(auction_status=incoming_status, raw_data={"repair_observed_fields": fields})
    session.commit()
    plan = repair_reported_lots(session, evidence=evidence)["items"][0]
    assert "is_archived" not in plan["changes"]
    assert "auction_status" not in plan["changes"]
    repair_reported_lots(session, evidence=evidence, apply=True,
                         expected_states={record.id: plan["expected_state"]})
    session.flush()
    source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == record.id))
    assert float(source.start_price) == float(record.start_price) == 1000
    assert record.auction_status == stored_status and source.source_status == "active"
    assert not record.is_archived and not source.is_archived
    assert record.closed_at is None and record.archived_at is None


@pytest.mark.parametrize("native_status,archives", [("CANCELED", True), ("PUBLISHED", False), ("", False)])
def test_gis_report_repair_requires_official_terminal_status(native_status, archives):
    session, record, evidence = fixture()
    source = session.scalar(select(SourceLot).where(SourceLot.processed_lot_id == record.id))
    record.source_system = source.source_system = "torgi.gov.ru"
    lot = evidence[0]["normalized"]
    lot.update(source_system="torgi.gov.ru", auction_status="closed", raw_data={
        "repair_observed_fields": ["auction_status", "start_price"],
        "source": "torgi_gov_detail_json", "raw": {"lotStatus": native_status},
    })
    session.commit()
    plan = repair_reported_lots(session, evidence=evidence)["items"][0]
    assert ("is_archived" in plan["changes"]) == archives
    repair_reported_lots(session, evidence=evidence, apply=True, expected_states={record.id: plan["expected_state"]})
    session.flush()
    assert record.is_archived == source.is_archived == archives


def test_report_preview_rejects_evidence_outside_explicit_cohort():
    session, record, evidence = fixture()
    with pytest.raises(ValueError, match="outside the exact repair allowlist"):
        repair_reported_lots(session, evidence=evidence, first_report=2, last_report=5)
    assert not session.dirty
    session.add(LotIssueReport(id=3, lot_id=record.id, user_id="operator", content="Повтор"))
    session.commit()
    assert repair_reported_lots(session, evidence=evidence, first_report=2, last_report=5)["selected"] == 1


def test_isolated_report_repair_rolls_back_projection_source_geo_and_audit():
    from bankrotai.db import AuditLog

    session, record, evidence = fixture("maybe")
    key = record.id
    source_id = session.scalar(select(SourceLot.id).where(SourceLot.processed_lot_id == key))
    original_report = session.scalar(select(LotIssueReport))
    preexisting_audits = session.scalar(select(func.count()).select_from(AuditLog))
    evidence[0]["normalized"]["auction_status"] = "closed"
    preview = repair_reported_lots(session, evidence=evidence, allow_reviewed_source_fields=True)
    repair_reported_lots(session, evidence=evidence, allow_reviewed_source_fields=True, apply=True,
                         expected_states={key: preview["items"][0]["expected_state"]})
    session.flush()
    assert record.is_archived and record.current_geo_lat is None
    assert session.get(SourceLot, source_id).is_archived
    assert session.scalar(select(func.count()).select_from(AuditLog)) == preexisting_audits + 1

    session.rollback()
    record, source = session.get(ProcessedLot, key), session.get(SourceLot, source_id)
    assert not record.is_archived and not source.is_archived
    assert record.address == source.address == "Старый адрес"
    assert (record.current_geo_lat, record.current_geo_lon) == (57.1, 39.1)
    assert record.review_status == "maybe"
    assert original_report.content == "Неверная цена и адрес"
    assert session.scalar(select(func.count()).select_from(AuditLog)) == preexisting_audits


def test_preview_cli_on_snapshot_is_file_readonly_and_has_no_default_db(tmp_path):
    import hashlib
    import json
    from pathlib import Path
    import sqlite3
    import subprocess
    import sys

    session, record, evidence = fixture()
    root = Path(__file__).resolve().parents[1]
    cli = root / "scripts/preview_reported_lot_repair.py"
    snap = tmp_path / "lot snapshot.sqlite"
    with sqlite3.connect(snap) as destination:
        session.connection().connection.driver_connection.backup(destination)
    before = hashlib.sha256(snap.read_bytes()).hexdigest()
    inputs = tmp_path / "evidence.json"
    inputs.write_text(json.dumps({"items": evidence}, default=str), encoding="utf-8")
    cmd = [sys.executable, str(cli), "--evidence", str(inputs), "--first-report", "1", "--last-report", "1"]
    import os
    env = {"PYTHONPATH": str(root / "src")}
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
    result = subprocess.run([*cmd, "--sqlite-copy", str(snap)], env=env, check=True,
                            capture_output=True, text=True, timeout=30)
    plan = json.loads(result.stdout)
    assert plan["apply"] is False and plan["items"][0]["lot_id"] == record.id
    assert plan["items"][0]["changes"]["address"]["after"] == "Новый адрес"
    assert hashlib.sha256(snap.read_bytes()).hexdigest() == before
    refused = subprocess.run(cmd, env=env, check=False, capture_output=True, text=True, timeout=30)
    assert refused.returncode == 2 and "one of the arguments" in refused.stderr
