"""Apply ingestion's sale/property contract to legacy map projections too."""
from collections.abc import Mapping
from typing import Any
import json

from bankrotai.domain import NormalizedLot
from bankrotai.services.real_estate_filter import is_real_estate_lot, is_sale_real_estate_lot


def map_property_evidence_columns() -> tuple:
    from bankrotai.db import ProcessedLot, SourceLot
    from sqlalchemy import or_
    from bankrotai.services.geographic_source_identity import geographic_source_identity_condition
    from bankrotai.services.geo_parking_precision import parking_map_evidence_columns

    return (
        ProcessedLot.source_system.label("identity_source_system"),
        ProcessedLot.external_id.label("identity_external_id"),
        ProcessedLot.title, ProcessedLot.category, ProcessedLot.description, ProcessedLot.address,
        SourceLot.auction_type,
        SourceLot.is_active.label("primary_source_active"),
        SourceLot.is_archived.label("primary_source_archived"),
        SourceLot.source_status.label("primary_source_status"),
        SourceLot.raw_data["typeTransaction"].as_string().label("source_transaction"),
        SourceLot.raw_data["raw"]["typeTransaction"].as_string().label("official_transaction"),
        SourceLot.raw_data["source_sale_eligibility"].as_boolean().label("source_sale_eligible"),
        or_(ProcessedLot.current_geo_source == "manual",
            geographic_source_identity_condition()).is_(True).label("source_geo_identity_available"),
        *parking_map_evidence_columns(),
    )


def map_source_join_condition():
    from sqlalchemy import and_
    from bankrotai.db import ProcessedLot, SourceLot

    return and_(SourceLot.source_system == ProcessedLot.source_system,
                SourceLot.external_id == ProcessedLot.external_id)


def map_property_rejection_reason(row: Mapping[str, Any]) -> str | None:
    """Report the first decisive exclusion using the unchanged eligibility contract."""
    if row.get("source_sale_eligible") is False:
        return "source_sale_flag_false"
    if row.get("source_geo_identity_available") is False:
        return "geo_identity_unavailable"
    transaction = row.get("official_transaction") or row.get("source_transaction")
    if isinstance(transaction, str) and transaction.startswith("{"):
        try:
            transaction = json.loads(transaction)
        except ValueError:
            pass
    evidence = NormalizedLot(
        external_id=str(row.get("identity_external_id") or row.get("external_id") or row.get("id", "")),
        source="map_projection", source_system=row.get("identity_source_system") or row.get("source_system") or "map_projection",
        title=row.get("title") or "", description=row.get("description") or "",
        category=row.get("category") or "other", address=row.get("address"),
        region_slug=None, region_name=None, cadastral_number=row.get("cadastral_number"),
        vin=None, area=None, start_price=None, current_price=None,
        auction_status="unknown", lot_url=None, source_url=None,
        detail_level="projection", auction_type=row.get("auction_type"),
        raw_data={"typeTransaction": transaction},
    )
    if evidence.source_system == "bidexpert.ru":
        from bankrotai.services.bidexpert_sale import lease_offer
        if lease_offer(evidence.title, evidence.description or ""):
            return "bidexpert_lease_offer"
    if is_sale_real_estate_lot(evidence):
        return None
    return "sale_filter_rejected" if is_real_estate_lot(evidence) else "not_property_filter"


def map_property_eligible(row: Mapping[str, Any]) -> bool:
    return map_property_rejection_reason(row) is None
