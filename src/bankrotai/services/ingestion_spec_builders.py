"""Core nationwide source specifications, separate from ETP scheduling gates."""
from __future__ import annotations

from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsFilters
from bankrotai.scraper_contracts import (
    BidExpertSearchFilters,
    LotOnlineSearchFilters,
    TBankrotSearchFilters,
    TorgiGovSearchFilters,
    TorgiRussiaSearchFilters,
)
from bankrotai.scrapers import LotOnlineClient, TBankrotClient, TorgiGovClient
from bankrotai.services.ingestion import SourceSyncSpec


def core_source_specs() -> tuple[SourceSyncSpec, ...]:
    # Reaching the connector's last scheduled page does not independently
    # prove coverage for these legacy catalogues. Keep ingesting observations
    # without using an unobserved lot as evidence for missing-lot archival.
    core_specs = (
        SourceSyncSpec(
            "torgi.gov.ru",
            TorgiGovSearchFilters(
                type_transaction="SALE",
                category_code=TorgiGovClient.REAL_ESTATE_ROOT_CATEGORY_CODES,
                lot_status=TorgiGovClient.DEFAULT_LOT_STATUS,
                page=1,
                page_size=100,
            ),
            reconcile_missing=False, require_source_end=True,
        ),
        SourceSyncSpec(
            "tbankrot.ru",
            TBankrotSearchFilters(
                category_codes=TBankrotClient.REAL_ESTATE_CATEGORY_CODES,
                page=1,
                page_size=100,
            ),
            reconcile_missing=False, require_source_end=True,
        ),
        SourceSyncSpec(
            "lot-online.ru",
            LotOnlineSearchFilters(
                category_id=LotOnlineClient.DEFAULT_CATEGORY_ID,
                archive_mode="false",
                page=1,
                page_size=96,
            ),
            reconcile_missing=False, require_source_end=True,
        ),
        SourceSyncSpec(
            "torgi-russia.ru", TorgiRussiaSearchFilters(),
            reconcile_missing=False, require_source_end=True,
        ),
        SourceSyncSpec(
            "fedresurs.ru", FedresursBiddingsFilters(full_catalogue=True),
            reconcile_missing=False, require_source_end=True, resume_from_checkpoint=True,
        ),
        SourceSyncSpec(
            "bidexpert.ru",
            BidExpertSearchFilters(category="all", page=1),
            reconcile_missing=False, require_source_end=True,
        ),
    )
    return core_specs
