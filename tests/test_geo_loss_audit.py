import hashlib
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, GeoFailure, MapDataset, MapTile, ProcessedLot, SourceLot
from bankrotai.services.geo_loss_audit import attempt_evidence, main, snapshot
from bankrotai.services.map_builder import POINT_ZOOM


def test_snapshot_and_offline_entrypoint_reconcile_scope(tmp_path, monkeypatch, capsys):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        def make(n, source="demo", **kw):
            p = ProcessedLot(external_id=f"sale-{n}", source=source, source_system=source,
                             title="private title", description="private description", category="land",
                             region_code="76", auction_status="active", **kw)
            c = CanonicalLot(canonical_key=f"key-{n}", title="private canonical")
            db.add_all([p, c])
            db.flush()
            db.add(SourceLot(canonical_lot_id=c.id, processed_lot_id=p.id, source_system=source,
                             external_id=p.external_id, source_status="active", is_active=True))
            db.flush()
            return p

        mapped = make(1, address="private address", current_geo_lat=57.6, current_geo_lon=39.8)
        make(2, cadastral_numbers=["76:12:123456:1", "76:12:123456:2"])
        missing = make(3, cadastral_number="76:12:123456:3")
        make(4, "tbankrot.ru", cadastral_number="76:12:123456:4")
        db.add(GeoFailure(lot_id=missing.id, status="network_wait",
                          error_message='{"attempts":[{"provider":"photon","reason":"circuit_open","query":"private"}]}'))
        d = MapDataset(version="frozen", status="ready", point_count=1, tile_count=1, is_current=True)
        db.add(d)
        db.flush()
        db.add(MapTile(dataset_id=d.id, z=POINT_ZOOM, x=1, y=1, etag="x", feature_count=1,
                       payload_json={"features": [{"kind": "lot", "id": mapped.id}]}))
        db.flush()
        rows = list(snapshot(db, "a" * 40))
        assert len(rows) == 4
        assert not db.dirty and not db.new and not db.deleted
    manifest, *records = rows
    payload = "".join(json.dumps(r) + "\n" for r in records).encode()
    assert b"private" not in payload and b"76:12:123456:3" not in payload
    manifest.update(rows=len(records), snapshot_sha256=hashlib.sha256(payload).hexdigest())
    (tmp_path / "snapshot.jsonl").write_bytes(payload)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr("sys.argv", ["audit", "--report", str(tmp_path)])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["totals"]["active_publications"] == 3
    assert report["totals"]["db_1_map_1"] == 1
    assert report["exclusive_current_reasons"]["bundle_only_outside_worker_population"] == 1
    assert report["scoped_p11_same_predicates"]["network_wait"] == 1
    assert report["official_global_p11_reference_includes_excluded_sources"]["pending"] == 2
    (tmp_path / "snapshot.jsonl").write_bytes(payload + b"\n")
    with pytest.raises((ValueError, json.JSONDecodeError)):
        main()


def test_failure_evidence_never_serializes_query_arbitrary_values_or_raw_body():
    data = {"attempts": [{"source": "photon", "reason": "circuit_open", "query": "secret"},
                         {"provider": {"url": "secret"}, "reason": ["secret"]},
                         {"provider": "secret", "reason": "secret", "valid": True}]}
    assert attempt_evidence(json.dumps(data)) == [
        {"provider": "photon", "reason": "circuit_open", "valid": None},
        {"provider": "unknown", "reason": "unknown", "valid": None},
        {"provider": "unknown", "reason": "unknown", "valid": True},
    ]
