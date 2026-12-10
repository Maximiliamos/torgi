from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, LotGeoSnapshot, ProcessedLot, SourceLot
from bankrotai.services.data_integrity_audit import audit_data_integrity
from bankrotai.services.source_verification_metadata import (
    geo_input_sha256,
    source_field_evidence_sha256,
    source_field_value_sha256,
)


def _db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine


def _proof(source, field, value):
    checked_at = "2026-12-10T09:00:00+00:00"
    return {
        "proof_version": 3,
        "field": field,
        "sha256": "a" * 64,
        "evidence_sha256": "a" * 64,
        "checked_at_utc": checked_at,
        "source_system": source.source_system,
        "external_id": source.external_id,
        "source_url": source.source_url,
        "value": value,
        "value_sha256": source_field_value_sha256(value),
        "field_evidence_sha256": source_field_evidence_sha256(
            field=field,
            source_system=source.source_system,
            external_id=source.external_id,
            source_url=source.source_url,
            checked_at_utc=checked_at,
            evidence_sha256="a" * 64,
            value=value,
        ),
    }


def _seed_confirmed_geo(session):
    address = "Ярославская область, г. Ярославль, ул. Свободы, д. 1"
    cadastre = "76:23:010101:123"
    lot = ProcessedLot(
        source_system="example",
        external_id="geo-confirmed",
        title="Земельный участок",
        category="land",
        address=address,
        cadastral_number=cadastre,
        region_code="76",
        region_name="Ярославская область",
        auction_status="active",
        is_archived=False,
        current_geo_lat=57.6,
        current_geo_lon=39.8,
        current_geo_source="nspd",
        current_geo_confidence="high",
        current_geo_observed_at=datetime(2026, 12, 10, 10, 0),
    )
    canonical = CanonicalLot(
        canonical_key="example:geo-confirmed",
        title=lot.title,
        category="land",
        address=address,
        cadastral_number=cadastre,
        region_code="76",
    )
    session.add_all([lot, canonical])
    session.flush()
    source = SourceLot(
        canonical_lot_id=canonical.id,
        processed_lot_id=lot.id,
        source_system=lot.source_system,
        external_id=lot.external_id,
        source_url="https://example.test/lots/geo-confirmed",
        lot_url="https://example.test/lots/geo-confirmed",
        address=address,
        cadastral_number=cadastre,
        region_code="76",
        region_name="Ярославская область",
        source_status="active",
        raw_data={"repair_evidence_sha256": "a" * 64},
    )
    session.add(source)
    session.flush()
    source.raw_data = {
        "repair_evidence_sha256": "a" * 64,
        "verified_source_fields": {
            "address": _proof(source, "address", address),
            "cadastral_number": _proof(source, "cadastral_number", cadastre),
        },
    }
    session.flush()
    metadata = {
        "query": cadastre,
        "cadastral_number": cadastre,
        "address": address,
        "source": "nspd",
        "source_identity": {"source_system": lot.source_system, "external_id": lot.external_id},
        "source_lot_id": source.id,
        "source_input": {
            "address": lot.address,
            "cadastral_number": lot.cadastral_number,
            "title": lot.title,
            "description": lot.description,
            "region_code": lot.region_code,
            "region_name": lot.region_name,
        },
        "source_input_sha256": geo_input_sha256(
            source_system=lot.source_system,
            external_id=lot.external_id,
            address=lot.address,
            cadastral_number=lot.cadastral_number,
            title=lot.title,
            description=lot.description,
            region_code=lot.region_code,
            region_name=lot.region_name,
        ),
        "source_input_field_sha256": {
            field: source_field_value_sha256(getattr(lot, field))
            for field in ("address", "cadastral_number", "title", "description", "region_code", "region_name")
            if getattr(lot, field) not in (None, "")
        },
        "source_field_sha256": {
            field: source_field_value_sha256(getattr(source, field))
            for field in ("address", "cadastral_number", "title", "description", "region_code", "region_name")
            if getattr(source, field) not in (None, "")
        },
        "source_field_proofs": {
            field: {
                "proof_version": proof["proof_version"],
                "value_sha256": proof["value_sha256"],
                "evidence_sha256": proof["evidence_sha256"],
                "field_evidence_sha256": proof["field_evidence_sha256"],
                "checked_at_utc": proof["checked_at_utc"],
            }
            for field, proof in source.raw_data["verified_source_fields"].items()
        },
        "attempts": [{"source": "nspd_cadastral", "valid": True, "reason": "validated"}],
    }
    snapshot = LotGeoSnapshot(
        lot_id=lot.id,
        geo_source="nspd",
        geo_method="cadastral",
        geo_confidence="high",
        centroid_lat=57.6,
        centroid_lon=39.8,
        observed_at=lot.current_geo_observed_at,
        metadata_json=metadata,
    )
    session.add(snapshot)
    session.flush()
    return lot, source, canonical, snapshot


def test_audit_is_read_only_and_reports_link_date_and_status_conflicts():
    engine = _db()
    with Session(engine) as session:
        canonical = CanonicalLot(canonical_key="c1", title="Земельный участок")
        session.add(canonical)
        session.flush()
        lot = ProcessedLot(
            source_system="example", external_id="lot-1", title="Лот",
            category="land", auction_status="closed", is_archived=False,
            current_geo_lat=57.6, current_geo_lon=39.8,
        )
        session.add(lot)
        session.flush()
        source = SourceLot(
            canonical_lot_id=canonical.id, processed_lot_id=lot.id,
            source_system="example", external_id="lot-1", source_status="active",
            address="Ярославль, улица Свободы, дом 1",
            application_start_at=datetime(2026, 12, 20),
            application_deadline=datetime(2026, 12, 10),
        )
        session.add(source)
        session.flush()
        session.add(LotGeoSnapshot(
            lot_id=lot.id, geo_source="photon", geo_method="address",
            centroid_lat=57.6, centroid_lon=39.8,
            metadata_json={"address": "Москва, улица Лесная, дом 1"},
        ))
        session.commit()

        before = (
            session.query(ProcessedLot).count(),
            session.query(SourceLot).count(),
            session.query(LotGeoSnapshot).count(),
        )
        report = audit_data_integrity(
            session, now=datetime(2026, 12, 10, tzinfo=timezone.utc), batch_size=1,
        )
        after = (
            session.query(ProcessedLot).count(),
            session.query(SourceLot).count(),
            session.query(LotGeoSnapshot).count(),
        )

        assert report["read_only"] is True
        assert report["database_writes"] == 0
        assert report["issue_counts"]["application_interval_inverted"] == 1
        assert report["issue_counts"]["source_processed_status_conflict"] == 1
        assert report["issue_counts"]["closed_not_archived"] == 1
        assert report["issue_counts"]["geo_provenance_partially_confirmed"] == 1
        assert before == after
        assert not session.new and not session.dirty and not session.deleted
    engine.dispose()


def test_zero_coordinates_are_not_treated_as_missing_and_reported_when_unproven():
    engine = _db()
    with Session(engine) as session:
        lot = ProcessedLot(
            source_system="example", external_id="zero", title="Лот",
            category="land", current_geo_lat=0.0, current_geo_lon=0.0,
        )
        session.add(lot)
        session.commit()
        report = audit_data_integrity(session)
        assert report["issue_counts"]["geo_provenance_unconfirmed"] == 1
        assert report["issue_counts"].get("geo_provenance_absent", 0) == 0
    engine.dispose()


def test_exact_v3_provenance_confirms_identity_input_hash_and_geo_validation():
    engine = _db()
    with Session(engine) as session:
        _seed_confirmed_geo(session)
        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"]["geo_provenance_lineage_confirmed"] == 1
        assert report["issue_counts"].get("geo_provenance_confirmed", 0) == 0
        assert report["issue_counts"].get("geo_provenance_partially_confirmed", 0) == 0
        assert report["issue_counts"].get("geo_provenance_conflict", 0) == 0
    engine.dispose()


def test_tampered_persisted_geo_input_is_rejected_by_recomputed_sha256():
    engine = _db()
    with Session(engine) as session:
        _, _, _, snapshot = _seed_confirmed_geo(session)
        metadata = dict(snapshot.metadata_json)
        source_input = dict(metadata["source_input"])
        source_input["title"] = "Tampered title"
        metadata["source_input"] = source_input
        snapshot.metadata_json = metadata
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"]["geo_provenance_conflict"] == 1
        reasons = report["issues"]["geo_provenance_conflict"][0]["reasons"]
        assert any("SHA-256 GEO-входных данных" in reason for reason in reasons)
    engine.dispose()


def test_property_scoped_title_evidence_can_outweigh_generic_source_address():
    engine = _db()
    with Session(engine) as session:
        lot, source, _, snapshot = _seed_confirmed_geo(session)
        generic_address = "г. Москва, ул. Садовая, д. 72"
        property_address = "Ярославская область, г. Ярославль, пр-кт Ленинградский, д. 52"
        title = f"Квартира по адресу: {property_address}"
        lot.address = generic_address
        source.address = generic_address
        lot.title = title
        source.title = title

        raw = dict(source.raw_data)
        verified = dict(raw["verified_source_fields"])
        verified["address"] = _proof(source, "address", generic_address)
        verified["title"] = _proof(source, "title", title)
        raw["verified_source_fields"] = verified
        source.raw_data = raw
        session.flush()

        metadata = dict(snapshot.metadata_json)
        source_input = dict(metadata["source_input"])
        source_input.update(address=generic_address, title=title)
        metadata.update(
            query=property_address,
            address=property_address,
            source_input=source_input,
            source_input_sha256=geo_input_sha256(
                source_system=lot.source_system,
                external_id=lot.external_id,
                address=lot.address,
                cadastral_number=lot.cadastral_number,
                title=lot.title,
                description=lot.description,
                region_code=lot.region_code,
                region_name=lot.region_name,
            ),
            source_input_field_sha256={
                field: source_field_value_sha256(getattr(lot, field))
                for field in ("address", "cadastral_number", "title", "description", "region_code", "region_name")
                if getattr(lot, field) not in (None, "")
            },
            source_field_sha256={
                field: source_field_value_sha256(getattr(source, field))
                for field in ("address", "cadastral_number", "title", "description", "region_code", "region_name")
                if getattr(source, field) not in (None, "")
            },
            source_field_proofs={
                field: {
                    "proof_version": proof["proof_version"],
                    "value_sha256": proof["value_sha256"],
                    "evidence_sha256": proof["evidence_sha256"],
                    "field_evidence_sha256": proof["field_evidence_sha256"],
                    "checked_at_utc": proof["checked_at_utc"],
                }
                for field, proof in verified.items()
            },
        )
        snapshot.metadata_json = metadata
        snapshot.geo_method = "address"
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"]["geo_provenance_lineage_confirmed"] == 1
        assert report["issue_counts"].get("geo_provenance_confirmed", 0) == 0
    engine.dispose()


def test_explicit_source_coordinates_are_bound_to_source_address_and_snapshot():
    engine = _db()
    with Session(engine) as session:
        lot, source, _, snapshot = _seed_confirmed_geo(session)
        address = (
            "Ярославская область, Ростовский р-н, вблизи деревни Краснораменье, "
            "56.997880; 38.924942"
        )
        lot.address = address
        lot.current_geo_lat = 56.99788
        lot.current_geo_lon = 38.924942
        lot.current_geo_source = "source_coordinates"
        source.address = address

        raw = dict(source.raw_data)
        verified = dict(raw["verified_source_fields"])
        verified["address"] = _proof(source, "address", address)
        raw["verified_source_fields"] = verified
        source.raw_data = raw
        session.flush()

        metadata = dict(snapshot.metadata_json)
        source_input = dict(metadata["source_input"])
        source_input["address"] = address
        metadata.update(
            query=address,
            address=address,
            source="source_coordinates",
            cadastral_number=None,
            source_input=source_input,
            source_input_sha256=geo_input_sha256(
                source_system=lot.source_system,
                external_id=lot.external_id,
                address=lot.address,
                cadastral_number=lot.cadastral_number,
                title=lot.title,
                description=lot.description,
                region_code=lot.region_code,
                region_name=lot.region_name,
            ),
            source_input_field_sha256={
                field: source_field_value_sha256(getattr(lot, field))
                for field in ("address", "cadastral_number", "title", "description", "region_code", "region_name")
                if getattr(lot, field) not in (None, "")
            },
            source_field_sha256={
                field: source_field_value_sha256(getattr(source, field))
                for field in ("address", "cadastral_number", "title", "description", "region_code", "region_name")
                if getattr(source, field) not in (None, "")
            },
            source_field_proofs={
                field: {
                    "proof_version": proof["proof_version"],
                    "value_sha256": proof["value_sha256"],
                    "evidence_sha256": proof["evidence_sha256"],
                    "field_evidence_sha256": proof["field_evidence_sha256"],
                    "checked_at_utc": proof["checked_at_utc"],
                }
                for field, proof in verified.items()
            },
            attempts=[{"source": "source_coordinates", "valid": True, "reason": "validated"}],
        )
        snapshot.metadata_json = metadata
        snapshot.geo_source = "source_coordinates"
        snapshot.geo_method = "source_coordinates"
        snapshot.centroid_lat = 56.99788
        snapshot.centroid_lon = 38.924942
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"]["geo_provenance_lineage_confirmed"] == 1
        assert report["issue_counts"].get("geo_provenance_confirmed", 0) == 0
    engine.dispose()


def test_expected_geocoder_address_projection_does_not_invalidate_input_provenance():
    engine = _db()
    with Session(engine) as session:
        lot, _, _, snapshot = _seed_confirmed_geo(session)
        normalized_address = "Ярославская область, г. Ярославль, улица Свободы, дом 1"
        lot.address = normalized_address
        metadata = dict(snapshot.metadata_json)
        metadata["address"] = normalized_address
        snapshot.metadata_json = metadata
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"]["geo_provenance_lineage_confirmed"] == 1
        assert report["issue_counts"].get("geo_provenance_confirmed", 0) == 0
    engine.dispose()


def test_changed_asset_description_invalidates_the_historical_geo_input_fingerprint():
    engine = _db()
    with Session(engine) as session:
        lot, _, _, _ = _seed_confirmed_geo(session)
        lot.title = "Изменённое описание объекта"
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"].get("geo_provenance_confirmed", 0) == 0
        assert report["issue_counts"].get("geo_provenance_lineage_confirmed", 0) == 0
        assert report["issue_counts"]["geo_provenance_partially_confirmed"] == 1
        reasons = report["issues"]["geo_provenance_partially_confirmed"][0]["reasons"]
        assert any("title" in reason for reason in reasons)
    engine.dispose()


def test_legacy_v2_source_proof_is_not_promoted_to_confirmed_v3():
    engine = _db()
    with Session(engine) as session:
        _, source, _, _ = _seed_confirmed_geo(session)
        raw = dict(source.raw_data)
        fields = dict(raw["verified_source_fields"])
        proof = dict(fields["cadastral_number"])
        proof["proof_version"] = 2
        fields["cadastral_number"] = proof
        raw["verified_source_fields"] = fields
        source.raw_data = raw
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"].get("geo_provenance_confirmed", 0) == 0
        assert report["issue_counts"].get("geo_provenance_lineage_confirmed", 0) == 0
        assert report["issue_counts"]["geo_provenance_partially_confirmed"] == 1
        reasons = report["issues"]["geo_provenance_partially_confirmed"][0]["reasons"]
        assert any("legacy_or_unknown_proof_version" in reason for reason in reasons)
    engine.dispose()


def test_forged_64_character_digest_does_not_confirm_source_field():
    engine = _db()
    with Session(engine) as session:
        _, source, _, _ = _seed_confirmed_geo(session)
        raw = dict(source.raw_data)
        fields = dict(raw["verified_source_fields"])
        proof = dict(fields["cadastral_number"])
        proof["value_sha256"] = "f" * 64
        fields["cadastral_number"] = proof
        raw["verified_source_fields"] = fields
        source.raw_data = raw
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"].get("geo_provenance_confirmed", 0) == 0
        assert report["issue_counts"].get("geo_provenance_lineage_confirmed", 0) == 0
        assert report["issue_counts"]["geo_provenance_partially_confirmed"] == 1
        reasons = report["issues"]["geo_provenance_partially_confirmed"][0]["reasons"]
        assert any("field_value_hash_mismatch" in reason for reason in reasons)
    engine.dispose()


def test_forged_field_evidence_digest_is_recomputed_and_rejected():
    engine = _db()
    with Session(engine) as session:
        _, source, _, _ = _seed_confirmed_geo(session)
        raw = dict(source.raw_data)
        fields = dict(raw["verified_source_fields"])
        proof = dict(fields["cadastral_number"])
        proof["field_evidence_sha256"] = "f" * 64
        fields["cadastral_number"] = proof
        raw["verified_source_fields"] = fields
        source.raw_data = raw
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"].get("geo_provenance_confirmed", 0) == 0
        assert report["issue_counts"].get("geo_provenance_lineage_confirmed", 0) == 0
        assert report["issue_counts"]["geo_provenance_partially_confirmed"] == 1
        reasons = report["issues"]["geo_provenance_partially_confirmed"][0]["reasons"]
        assert any("field_evidence_hash_mismatch" in reason for reason in reasons)
    engine.dispose()


@pytest.mark.parametrize(
    ("query", "expected_state"),
    [
        ("Ярославская область, г. Ярославль, ул. Свободы, д. 1", "lineage_confirmed"),
        ("Ярославль", "partially_confirmed"),
    ],
)
def test_address_geocoding_must_be_bound_to_a_precise_source_property_address(query, expected_state):
    engine = _db()
    with Session(engine) as session:
        _, _, _, snapshot = _seed_confirmed_geo(session)
        snapshot.geo_method = "address"
        metadata = dict(snapshot.metadata_json)
        metadata["query"] = query
        snapshot.metadata_json = metadata
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"].get(f"geo_provenance_{expected_state}", 0) == 1
    engine.dispose()


def test_snapshot_for_same_lot_with_different_coordinates_is_a_geo_conflict():
    engine = _db()
    with Session(engine) as session:
        lot, _, _, _ = _seed_confirmed_geo(session)
        lot.current_geo_lat = 57.7
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"]["geo_provenance_conflict"] == 1
        reasons = report["issues"]["geo_provenance_conflict"][0]["reasons"]
        assert any("не совпадают с текущими координатами" in reason for reason in reasons)
    engine.dispose()


def test_geo_region_conflict_is_not_hidden_by_matching_coordinates():
    engine = _db()
    with Session(engine) as session:
        _, _, _, snapshot = _seed_confirmed_geo(session)
        metadata = dict(snapshot.metadata_json)
        metadata["address"] = "г. Москва, ул. Тверская, д. 1"
        snapshot.metadata_json = metadata
        session.flush()

        report = audit_data_integrity(session, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
        assert report["issue_counts"]["geo_provenance_conflict"] == 1
        reasons = report["issues"]["geo_provenance_conflict"][0]["reasons"]
        assert any("Регион кадастра" in reason for reason in reasons)
    engine.dispose()


def test_processed_source_link_identity_and_wrong_object_are_separate_findings():
    engine = _db()
    with Session(engine) as session:
        canonical = CanonicalLot(canonical_key="link-c", title="Объект")
        first = ProcessedLot(source_system="example", external_id="lot-a", title="A", category="land")
        second = ProcessedLot(source_system="example", external_id="lot-b", title="B", category="land")
        session.add_all([canonical, first, second])
        session.flush()
        # The source record for B is incorrectly linked to processed A.
        session.add(SourceLot(
            canonical_lot_id=canonical.id,
            processed_lot_id=first.id,
            source_system="example",
            external_id="lot-b",
            source_status="active",
        ))
        session.commit()

        report = audit_data_integrity(session, batch_size=1)
        assert report["issue_counts"]["source_identity_mismatch"] == 1
        assert report["issue_counts"]["processed_link_identity_mismatch"] == 1
        assert report["issue_counts"]["processed_without_source"] == 2
        assert report["issue_counts"]["source_wrong_processed_link"] == 1
    engine.dispose()


def test_source_without_processed_and_missing_processed_target_are_distinct():
    engine = _db()
    with Session(engine) as session:
        canonical = CanonicalLot(canonical_key="orphan-c", title="Объект")
        session.add(canonical)
        session.flush()
        session.add_all([
            SourceLot(
                canonical_lot_id=canonical.id, processed_lot_id=None,
                source_system="example", external_id="unlinked", source_status="unknown",
            ),
            SourceLot(
                canonical_lot_id=canonical.id, processed_lot_id=999999,
                source_system="example", external_id="missing-target", source_status="unknown",
            ),
        ])
        session.commit()

        report = audit_data_integrity(session, batch_size=1)
        assert report["issue_counts"]["source_without_processed"] == 1
        assert report["issue_counts"]["source_processed_missing"] == 1
    engine.dispose()


def test_source_canonical_missing_and_archive_flag_conflicts_are_reported():
    engine = _db()
    with Session(engine) as session:
        canonical = CanonicalLot(canonical_key="archive-valid", title="Архивная проверка")
        session.add(canonical)
        session.flush()
        lot = ProcessedLot(
            source_system="example", external_id="closed-source",
            title="Закрытый лот", category="land",
            auction_status="closed", is_archived=False,
        )
        session.add(lot)
        session.flush()
        active_lot = ProcessedLot(
            source_system="example", external_id="active-archived",
            title="Активный лот", category="land",
            auction_status="active", is_archived=True,
        )
        session.add(active_lot)
        session.flush()
        session.add_all([
            SourceLot(
                canonical_lot_id=999999,
                processed_lot_id=lot.id,
                source_system="example",
                external_id="closed-source",
                source_status="closed",
                is_active=True,
                is_archived=False,
            ),
            SourceLot(
                canonical_lot_id=canonical.id,
                processed_lot_id=active_lot.id,
                source_system="example",
                external_id="active-archived",
                source_status="active",
                is_active=False,
                is_archived=True,
                archived_at=None,
            ),
        ])
        session.commit()

        report = audit_data_integrity(session)
        assert report["issue_counts"]["source_canonical_missing"] == 1
        assert report["issue_counts"]["source_closed_not_archived"] == 1
        assert report["issue_counts"]["source_closed_flag_active"] == 1
        assert report["issue_counts"]["closed_not_archived"] == 1
        assert report["issue_counts"]["source_active_archived"] == 1
        assert report["issue_counts"]["source_active_flag_false"] == 1
        assert report["issue_counts"]["source_archive_timestamp_missing"] == 1
        assert report["issue_counts"]["active_archived"] == 1
        assert report["issue_counts"]["processed_archive_timestamp_missing"] == 1
    engine.dispose()


def test_duplicate_cycles_invalid_targets_and_date_candidates_are_reported():
    engine = _db()
    with Session(engine) as session:
        canonical = CanonicalLot(canonical_key="dates-c", title="Объект")
        first = ProcessedLot(
            source_system="example", external_id="cycle-a", title="A", category="land",
            auction_status="active", is_archived=False,
        )
        second = ProcessedLot(
            source_system="example", external_id="cycle-b", title="B", category="land",
            auction_status="active", is_archived=False,
        )
        third = ProcessedLot(
            source_system="example", external_id="invalid-target", title="C", category="land",
            auction_status="active", is_archived=False,
        )
        chain = ProcessedLot(
            source_system="example", external_id="cycle-chain", title="D", category="land",
            auction_status="active", is_archived=False,
        )
        session.add_all([canonical, first, second, third, chain])
        session.flush()
        first.duplicate_of_id = second.id
        second.duplicate_of_id = first.id
        third.duplicate_of_id = 999999
        chain.duplicate_of_id = first.id
        scheduled = ProcessedLot(
            source_system="example", external_id="scheduled-past",
            title="Запланированный лот", category="land",
            auction_status="scheduled", is_archived=False,
        )
        session.add(scheduled)
        session.flush()
        session.add_all([
            SourceLot(
                canonical_lot_id=canonical.id,
                processed_lot_id=first.id,
                source_system="example",
                external_id="cycle-a",
                source_status="active",
                application_start_at=datetime(2026, 12, 15, 10),
                application_deadline=datetime(2026, 12, 10, 10),
                auction_at=datetime(2026, 12, 1, 10),
                published_at=datetime(2026, 12, 20, 10),
                auction_timezone="Europe/Moscow",
            ),
            SourceLot(
                canonical_lot_id=canonical.id,
                processed_lot_id=scheduled.id,
                source_system="example",
                external_id="scheduled-past",
                source_status="scheduled",
                auction_at=datetime(2026, 12, 1, 10),
                auction_timezone="Europe/Moscow",
            ),
        ])
        session.commit()

        report = audit_data_integrity(
            session,
            now=datetime(2026, 12, 11, 0, tzinfo=timezone.utc),
            batch_size=1,
        )
        assert report["issue_counts"]["duplicate_cycle"] == 2
        assert report["issue_counts"]["duplicate_chain_reaches_cycle"] == 1
        assert report["issue_counts"]["duplicate_target_invalid"] == 1
        assert report["issue_counts"]["application_interval_inverted"] == 1
        assert report["issue_counts"]["publication_date_in_future"] == 1
        assert report["issue_counts"]["active_with_expired_application_deadline_candidate"] == 1
        assert report["issue_counts"]["active_with_past_auction_at_candidate"] == 1
        assert report["issue_counts"]["scheduled_with_past_auction_at_candidate"] == 1
        assert report["groups"]["by_source"]["example"]["application_interval_inverted"] == 1

        truncated = audit_data_integrity(session, duplicate_edge_limit=1)
        assert truncated["issue_counts"]["duplicate_cycle_scan_truncated"] == 1
        assert truncated["issue_counts"].get("duplicate_cycle", 0) == 0
    engine.dispose()


def test_batch_pagination_and_bounded_samples():
    engine = _db()
    with Session(engine) as session:
        session.add_all([
            ProcessedLot(
                source_system="example", external_id=f"lot-{index}",
                title=f"Лот {index}", category="land",
            )
            for index in range(1000)
        ])
        session.commit()
        report = audit_data_integrity(session, batch_size=100, sample_limit=2)
        assert report["totals"]["processed_lots"] == 1000
        assert report["issue_counts"]["processed_without_source"] == 1000
        assert len(report["issues"]["processed_without_source"]) == 2
        assert report["samples_truncated"]["processed_without_source"] is True
    engine.dispose()


def test_sample_limit_and_batch_size_are_validated():
    engine = _db()
    with Session(engine) as session:
        with pytest.raises(ValueError, match="sample_limit"):
            audit_data_integrity(session, sample_limit=0)
        with pytest.raises(ValueError, match="batch_size"):
            audit_data_integrity(session, batch_size=0)
        with pytest.raises(ValueError, match="duplicate_edge_limit"):
            audit_data_integrity(session, duplicate_edge_limit=0)
    engine.dispose()
