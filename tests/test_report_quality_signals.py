from datetime import datetime

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, ProcessedLot, SourceLot
from bankrotai.services.data_integrity_audit import audit_data_integrity
from bankrotai.services.report_quality_signals import bidexpert_gis_candidate, publication_review_signals


def test_public_offer_uses_period_but_auction_needs_separate_clock():
    row = {
        "source_system": "bidexpert.ru", "external_id": "bidexpert:15",
        "raw_data": {}, "auction_type": "публичное предложение",
        "application_start_at": datetime(2026, 7, 12), "application_deadline": datetime(2026, 7, 13),
        "auction_at": None,
    }
    assert publication_review_signals(row) == ("no_trusted_preview_stored",)
    row["auction_type"] = "аукцион"
    assert "applicable_auction_time_not_verified" in publication_review_signals(row)
    row["auction_at"] = datetime(2026, 7, 12, 11)
    assert "auction_precedes_deadline_candidate" in publication_review_signals(row)


def test_raw_legacy_date_is_not_mistaken_for_verified_date():
    flags = publication_review_signals({
        "source_system": "lot-online.ru", "external_id": "lot-online:15",
        "raw_data": {}, "auction_type": "аукцион",
        "auction_at": datetime(2026, 7, 12),
    })
    assert "stored_timing_not_publication_verified" in flags
    assert "applicable_auction_time_not_verified" in flags


def test_audit_finds_exact_link_review_candidate_without_mutations():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        gis_id = "22000149210000000001_5"
        canonical = CanonicalLot(canonical_key="test:bidexpert:15", title="Лот")
        bid = ProcessedLot(source_system="bidexpert.ru", external_id="bidexpert:15", title="Лот", category="land")
        gis = ProcessedLot(source_system="torgi.gov.ru", external_id=f"torgi_gov:{gis_id}", title="Лот", category="land")
        session.add_all([canonical, bid, gis])
        session.flush()
        address = "Дата окончания последнего интервала: 01.01.2030 11:00"
        source = SourceLot(
            source_system=bid.source_system, external_id=bid.external_id, processed_lot_id=bid.id,
            canonical_lot_id=canonical.id, source_status="active", address=address,
            cadastral_number="invalid",
            raw_data={"source": "bidexpert_detail_html", "detail_enrichment_status": "success", "geo_gis_lot_id": gis_id},
        )
        session.add(source)
        session.commit()
        session.execute(text("PRAGMA query_only=ON"))
        report = audit_data_integrity(session, batch_size=1, report_signals=True)
        ids = report["issues"]["explicit_cross_source_publication_review_candidate"]
        assert ids == [{"source_lot_id": source.id, "processed_lot_id": bid.id, "counterpart_processed_lot_id": gis.id}]
        assert report["issue_counts"]["address_contains_non_address_text_candidate"] == 1
        assert report["issue_counts"]["scalar_cadastre_format_invalid"] == 1
        assert report["database_writes"] == 0
        assert bid.duplicate_of_id is None and gis.duplicate_of_id is None
        assert source.address == address


def test_candidate_needs_scoped_source_reference_not_incidental_id():
    row = {"source_system": "bidexpert.ru", "raw_data": {
        "source": "bidexpert_list", "detail_enrichment_status": "success",
        "geo_gis_lot_id": "22000149210000000001_5",
    }}
    assert bidexpert_gis_candidate(row) is None
