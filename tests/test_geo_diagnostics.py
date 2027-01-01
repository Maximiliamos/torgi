from __future__ import annotations

import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, GeoFailure, LotGeoSnapshot, ProcessedLot
from bankrotai.services.geo_backfill import geocoding_diagnostic_report, geocoding_progress


def _lot(
    external_id: str,
    *,
    region_code: str,
    cadastral_number: str | None,
    address: str | None,
) -> ProcessedLot:
    return ProcessedLot(
        external_id=external_id,
        source="test",
        source_system="test",
        title=external_id,
        description="",
        category="land",
        region_code=region_code,
        region_name="Ярославская область" if region_code == "76" else "Московская область",
        cadastral_number=cadastral_number,
        address=address,
        auction_status="active",
    )


def test_geocoding_diagnostic_report_aggregates_quality_without_raw_addresses() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        mapped = _lot(
            "mapped",
            region_code="76",
            cadastral_number="76:23:010101:1",
            address="Ярославль, улица Свободы, 1",
        )
        failed = _lot(
            "failed",
            region_code="76",
            cadastral_number="76:23:010101:2",
            address="Ярославль, неизвестный адрес",
        )
        mismatch = _lot(
            "mismatch",
            region_code="50",
            cadastral_number="76:23:010101:3",
            address="Ярославль, улица Победы, 1",
        )
        mapped.current_geo_lat = 57.6261
        mapped.current_geo_lon = 39.8845
        mapped.current_geo_source = "photon"
        mapped.current_geo_confidence = "high"
        session.add_all([mapped, failed, mismatch])
        session.flush()
        session.add(
            LotGeoSnapshot(
                lot_id=mapped.id,
                geo_source="photon",
                geo_method="address",
                geo_confidence="high",
                centroid_lat=57.6261,
                centroid_lon=39.8845,
                metadata_json={"address": "Ярославль, улица Свободы, 1"},
            )
        )
        session.add(
            GeoFailure(
                lot_id=failed.id,
                status="queued",
                attempt_count=3,
                error_message=json.dumps(
                    {
                        "error": "No validated coordinates",
                        "attempts": [
                            {"source": "photon", "reason": "locality_mismatch"},
                        ],
                    },
                    ensure_ascii=False,
                ),
            )
        )
        session.commit()

        report = geocoding_diagnostic_report(session)

    assert report["progress"]["total"] == 3
    assert report["progress"]["geocoded"] == 1
    assert report["backlog"]["unmapped_active_lots"] == 2
    assert report["backlog"]["actionable_remaining"] == 2
    assert report["backlog"]["by_input"]["cadastre_and_address"] == 2
    assert report["cfo"]["76"] == {
        "eligible": 2,
        "mapped": 1,
        "unmapped": 1,
        "percent": 50.0,
    }
    assert report["failures"]["total_open"] == 1
    assert report["failures"]["by_status"] == {"queued": 1}
    assert report["failures"]["by_attempt_count"] == {"3": 1}
    assert report["failures"]["top_reasons"] == {"photon:locality_mismatch": 1}
    assert report["ik12_recovery"] == {
        "batch_count": 0,
        "deferred_batches": 0,
        "deferred_candidates": 0,
        "cooldown_skipped": 0,
        "deferred_reasons": {},
        "processed": 0,
        "recovered": 0,
        "failed": 0,
        "hit_rate_percent": None,
        "total_duration_seconds": 0.0,
        "average_seconds": None,
        "failure_reasons": {},
    }
    assert report["quality"]["cadastral_region_comparable"] == 3
    assert report["quality"]["cadastral_region_mismatch"] == 1
    assert report["quality"]["top_cadastral_region_mismatches"] == {"50->76": 1}
    serialized = json.dumps(report, ensure_ascii=False)
    assert "улица Свободы" not in serialized
    assert "неизвестный адрес" not in serialized


def test_geocoding_progress_does_not_count_historical_snapshot_as_current_geo() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        lot = _lot(
            "historical-only",
            region_code="76",
            cadastral_number="76:23:010101:9",
            address="Ярославль",
        )
        session.add(lot)
        session.flush()
        session.add(
            LotGeoSnapshot(
                lot_id=lot.id,
                geo_source="photon",
                geo_method="address",
                geo_confidence="high",
                centroid_lat=57.6261,
                centroid_lon=39.8845,
            )
        )
        session.commit()

        progress = geocoding_progress(session)

    assert progress["total"] == 1
    assert progress["geocoded"] == 0
    assert progress["remaining"] == 1
    assert progress["eligible_now"] == 1


def test_due_diagnostics_distinguish_exact_identity_gate_without_reclassifying_actionable():
    from datetime import timedelta
    from bankrotai.db import utc_now
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        def make(external_id, source="test"):
            lot = _lot(external_id, region_code="76", cadastral_number="76:23:010101:1", address="place 1")
            lot.source_system = source
            return lot
        ready = make("ready")
        network = make("network")
        flagged = make("flagged")
        flagged.current_geo_lat, flagged.current_geo_lon = 57.63, 39.87
        flagged.needs_geo_check = True
        legacy = make("sistematorg.com:123", "sistematorg.com")
        auction = make("456", "aukcioncenter.ru")
        imported = make("imported", "tbankrot.ru")
        imported.lot_url = "https://tbankrot.ru/item?example=1"
        future = make("future")
        terminal = make("terminal")
        session.add_all([ready, network, flagged, legacy, auction, imported, future, terminal])
        session.flush()
        now = utc_now()
        for lot, status, retry in [(network, "network_wait", now-timedelta(seconds=1)),
                (future, "network_wait", now+timedelta(hours=1)), (terminal, "terminal", None)]:
            session.add(GeoFailure(lot_id=lot.id, status=status, next_retry_at=retry,
                error_message="test"))
        session.commit()
        progress = geocoding_progress(session)
    assert progress["eligible_now"] == 6
    assert progress["actionable_remaining"] == 6
    assert progress["runnable_due"] == 3
    assert progress["identity_blocked_due"] == 3
    assert progress["network_wait"] == 2
    assert progress["network_wait_due"] == 1
    assert progress["terminal_failures"] == 1
