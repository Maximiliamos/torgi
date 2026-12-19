"""Audit partitions, identity blocking and the installed read-only CLI."""
from datetime import datetime, timezone
from types import SimpleNamespace
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import AppSetting, Base, CanonicalLot, ProcessedLot, SourceLot
from bankrotai.services.map_auction_dates import RECEIPT, VERSION
from bankrotai.services.torgi_gov_normalization import GIS_TIMING_KEY

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "active-auction-date-inventory.py"
_SPEC = importlib.util.spec_from_file_location("active_auction_date_inventory", SCRIPT)
audit = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(audit)

NOW = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)
CLOCK = datetime(2026, 12, 20, 10, 0)
GIS_ID = "torgi_gov:21000000000000000000_1"


def _seed(session, source, external, *, source_props=None, projection_props=None, exact=True):
    projection = ProcessedLot(
        source=source, source_system=source, external_id=external, title="PRIVATE TITLE",
        category="land", **(projection_props or {}),
    )
    session.add(projection)
    session.flush()
    if not exact:
        return projection.id
    canonical = CanonicalLot(canonical_key=source + external, title="PRIVATE CANONICAL")
    session.add(canonical)
    session.flush()
    session.add(SourceLot(
        canonical_lot_id=canonical.id, processed_lot_id=projection.id,
        source_system=source, external_id=external, title="PRIVATE LOT",
        address="PRIVATE ADDRESS", **(source_props or {}),
    ))
    session.flush()
    return projection.id


def _receipt(source, external, **kwargs):
    return {RECEIPT: {
        "version": VERSION, "source_system": source, "external_id": external,
        "checked_at_utc": NOW.isoformat(), **kwargs,
    }}


def test_read_only_cli_compares_exact_active_publications_and_preserves_privacy(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'fixture.db'}"
    engine = create_engine(db_url)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        _seed(session, "tbankrot.ru", "tb:1")
        _seed(session, "bidexpert.ru", "bidexpert:11", source_props={
            "raw_data": _receipt("bidexpert.ru", "bidexpert:11", status="error",
                                 outcome="schema_mismatch", error_detail="PRIVATE TOKEN"),
        })
        _seed(session, "bidexpert.ru", "bidexpert:12", exact=False)
        _seed(session, "bidexpert.ru", "bidexpert:13", source_props={"is_active": False})
        _seed(session, "bidexpert.ru", "bidexpert:14", source_props={"source_status": "торги завершены"})
        _seed(session, "bidexpert.ru", "bidexpert:15", projection_props={"is_archived": True})
        parent_id = _seed(session, "bidexpert.ru", "bidexpert:17", source_props={
            "application_start_at": CLOCK, "application_deadline": CLOCK, "auction_at": CLOCK,
        })
        _seed(session, "bidexpert.ru", "bidexpert:18", projection_props={"duplicate_of_id": parent_id})
        _seed(session, "bidexpert.ru", "bidexpert:19", source_props={
            "auction_type": "Публичное предложение",
            "raw_data": _receipt("bidexpert.ru", "bidexpert:wrong", status="no_date_found",
                                 observed_auction_type="Публичное предложение", auction_at_applicable=False,
                                 sha256="d" * 64),
        })
        _seed(session, "torgi.gov.ru", GIS_ID, source_props={
            "application_start_at": CLOCK, "application_deadline": CLOCK,
            "raw_data": {GIS_TIMING_KEY: {"source_system": "torgi.gov.ru", "external_id": GIS_ID,
                                         "kind": "notice", "fields": {}, "conflicts": []}},
        })
        _seed(session, "torgi-russia.ru", "torgi-russia:777", source_props={"auction_at": CLOCK})
        session.add(AppSetting(key="source_paused:torgi-russia.ru", value="true"))
        _seed(session, "sistematorg.com", "sistematorg.com:333", source_props={"auction_at": CLOCK})
        session.commit()

    result = subprocess.run(
        [sys.executable, "-", "--sample-per-source", "1"],
        input=SCRIPT.read_text(encoding="utf-8"),
        env={**os.environ, "DATABASE_URL": db_url, "PYTHONPATH": str(ROOT / "src")}, check=True, capture_output=True,
        text=True,
    )
    assert "PRIVATE" not in result.stdout
    report = json.loads(result.stdout)
    assert report["read_only"]
    sources = report["sources"]
    assert "tbankrot.ru" not in sources
    bid = sources["bidexpert.ru"]
    assert (bid["projection_active"], bid["active"], bid["inactive_source"]) == (6, 4, 2)
    assert bid["exact_active"] == 3
    assert (bid["without_exact_source"], bid["complete_applicable"], bid["unresolved"]) == (1, 1, 3)
    assert (bid["all_stored_null"], bid["all_effective_missing"]) == (2, 2)
    assert (bid["schema_mismatch"], bid["no_exact_receipt"], bid["not_applicable"]) == (1, 1, 0)
    assert bid["samples"] == [{
        "url": "https://bidexpert.ru/bids/lot/?n=11",
        "missing_fields": ["application_start_at", "application_deadline", "auction_at"],
    }]
    assert sources["torgi.gov.ru"]["complete_applicable"] == 1
    assert sources["torgi.gov.ru"]["fields"]["auction_at"]["not_applicable"] == 1
    assert sources["sistematorg.com"]["unscoped_identity"] == 1
    assert sources["sistematorg.com"]["samples"] == []
    russia = sources["torgi-russia.ru"]
    assert russia["source_blocked"] == russia["hidden_legacy_value"] == 1
    assert russia["all_stored_null"] == 0 and russia["all_effective_missing"] == 1
    assert russia["fields"]["auction_at"]["stored_null"] == 0
    assert russia["fields"]["auction_at"]["effective_present"] == 0
    assert len(russia["samples"]) == 1
    with Session(engine) as session:
        assert audit.build_inventory(session)["sources"]["bidexpert.ru"]["samples"] == []


@pytest.mark.parametrize(("source", "external", "stored", "target"), [
    ("lot-online.ru", "lot-online:19",
     "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=19&session=SECRET#fragment",
     "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=19"),
    ("lot-online.ru", "lot-online:19", "https://catalog.lot-online.ru/lot/19?product_id=20", None),
    ("lot-online.ru", "lot-online:19", "https://catalog.lot-online.ru/lot/20?product_id=19", None),
    ("lot-online.ru", "lot-online:19", "https://a@catalog.lot-online.ru/lot/19", None),
    ("lot-online.ru", "lot-online:19", "https://catalog.lot-online.ru:443/lot/19", None),
    ("m-ets.ru", "m-ets.ru:199037-1", None, "https://m-ets.ru/199037-1"),
    ("nistp.ru", "nistp.ru:12:1", "https://nistp.ru/bankrot/trade_view.php?trade_nid=12", None),
])
def test_sample_urls_are_exact_first_party_and_never_emit_private_url_parts(source, external, stored, target):
    row = SimpleNamespace(source_system=source, external_id=external, source_url=stored, lot_url=None)
    assert audit._sample_url(row) == target
