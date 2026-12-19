"""Evidence rules and command-level replay of the policy-safe legacy audit."""
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.connectors.etp_sources.aukcioncenter import detail_request_url
from bankrotai.db import Base, CanonicalLot, ProcessedLot, SourceLot

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "legacy-procedure-auction-date-inventory.py"
_SPEC = importlib.util.spec_from_file_location("legacy_procedure_auction_date_inventory", SCRIPT)
audit = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(audit)
AUK = "aukcioncenter.ru"
SISTEMA = "sistematorg.com"
AUK_TRADE = "103570806"


def _add(session, source, external_id, *, raw=None, url=None, date=None, active=True):
    criterion = {"source_system": source, "external_id": external_id, "title": "SENSITIVE DATA"}
    projection = ProcessedLot(
        source=source, auction_status="active" if active else "closed", category="land", **criterion,
    )
    canonical = CanonicalLot(canonical_key=external_id, title="SENSITIVE DATA")
    session.add_all((projection, canonical))
    session.flush()
    session.add(SourceLot(
        **criterion, processed_lot_id=projection.id, canonical_lot_id=canonical.id,
        is_active=active, source_url=url, raw_data=raw, application_start_at=date,
    ))


def test_stdin_diagnostic_reports_siblings_without_inventing_a_successor(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'fixture.db'}"
    engine = create_engine(db_url)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        _add(session, AUK, f"{AUK}:{AUK_TRADE}",
             raw={"individual_lot_identity_verified": True},
             url=f"https://{AUK}/trade/view/purchase/general.html?id={AUK_TRADE}&lotNumber=1")
        _add(session, AUK, f"{AUK}:{AUK_TRADE}:1", date=datetime(2026, 12, 19, 12))
        _add(session, AUK, f"{AUK}:{AUK_TRADE}:2", active=False)
        _add(session, SISTEMA, f"{SISTEMA}:143")
        _add(session, SISTEMA, f"{SISTEMA}:143:9")
        _add(session, SISTEMA, f"{SISTEMA}:145")
        _add(session, SISTEMA, f"{SISTEMA}:146", date=datetime(2026, 12, 19, 12))
        _add(session, SISTEMA, f"{SISTEMA}:147", active=False)
        session.commit()
    run = subprocess.run(
        [sys.executable, "-"], text=True, input=SCRIPT.read_text(encoding="utf-8"),
        env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "DATABASE_URL": db_url},
        capture_output=True, check=True,
    )
    assert "SENSITIVE" not in run.stdout and AUK_TRADE not in run.stdout and "https://" not in run.stdout
    report = json.loads(run.stdout)
    assert report["same_procedure_is_not_same_lot"]
    assert report["read_only"] and report["source_requests"] == 0
    auk = report["sources"][AUK]
    assert auk["legacy_without_stored_clocks"] == auk["unbound_marker_seen"] == 1
    assert auk["procedures_with_multiple_scoped_rows"] == 1 and auk["scoped_rows_same_procedure"] == 2
    assert auk["scoped_active_primary_same_procedure"] == auk["scoped_active_primary_with_stored_clock_same_procedure"] == 1
    assert auk["needs_fresh_individual_evidence"] == 1 and auk["retained_native_identity"] == 0
    sistema = report["sources"][SISTEMA]
    assert sistema["legacy_without_stored_clocks"] == sistema["needs_fresh_individual_evidence"] == 2
    assert sistema["procedures_with_scoped_rows"] == sistema["procedures_without_any_scoped_row"] == 1


@pytest.mark.parametrize(("alteration", "expected"), [
    ("verified", "retained_native_identity"),
    ("legacy_truthy", "needs_fresh_individual_evidence"),
    ("other_number", "conflicting_evidence"),
    ("url_other_number", "conflicting_evidence"),
    ("url_credentials", "needs_fresh_individual_evidence"),
    ("url_procedure_only", "needs_fresh_individual_evidence"),
])
def test_auctioncenter_requires_detailed_receipt_and_matching_native_url(alteration, expected):
    candidate = f"{AUK}:{AUK_TRADE}:2"
    url = detail_request_url(candidate)
    raw = {"procedure_provider_id": AUK_TRADE, "lot_number": 2, "detail_external_id": candidate,
           "individual_lot_identity_verified": True, "individual_lot_section_verified": True,
           "detail_endpoint": url.split("?", 1)[0].split(AUK, 1)[1]}
    if alteration == "legacy_truthy":
        raw["individual_lot_section_verified"] = "true"
    elif alteration == "other_number":
        raw["lot_number"] = 1
    elif alteration == "url_other_number":
        url = url.replace("lotNumber=2", "lotNumber=1")
    elif alteration == "url_credentials":
        url = url.replace(f"https://{AUK}", f"https://secret@{AUK}")
    elif alteration == "url_procedure_only":
        url = f"https://{AUK}/trade/view/purchase/general.html?id={AUK_TRADE}&lotNumber=2"
    status, native = audit.retained_native_identity(AUK, AUK_TRADE, raw, (url,))
    assert status == expected
    assert native == (candidate if alteration == "verified" else None)


def test_sistematorg_marker_has_to_bind_exact_trade_and_lot_section():
    raw = {"trade_id": "143", "lot_id": "9", "individual_lot_identity_verified": True}
    url = f"https://{SISTEMA}/trade_view.php?trade_nid=143"
    assert audit.retained_native_identity(SISTEMA, "143", raw, (url,)) == ("needs_fresh_individual_evidence", None)
    raw["per_lot_detail_verified"] = True
    assert audit.retained_native_identity(SISTEMA, "143", raw, (url,)) == ("retained_native_identity", f"{SISTEMA}:143:9")
    assert audit.retained_native_identity(SISTEMA, "143", raw, (url+"0",)) == ("conflicting_evidence", None)
