from bankrotai.scraper_contracts import LotOnlineSearchFilters, TBankrotSearchFilters, TorgiGovSearchFilters
from bankrotai.scrapers import LotOnlineClient, TBankrotClient, TorgiGovClient
from bankrotai.services.ingestion_models import SourceSyncSpec

def regional_source_specs(
    *,
    region_code: str,
    region_name: str,
) -> tuple[SourceSyncSpec, ...]:
    """Build a complete regional pilot without reconciling other regions."""
    return (
        SourceSyncSpec(
            "torgi.gov.ru",
            TorgiGovSearchFilters(
                type_transaction="SALE",
                category_code=TorgiGovClient.REAL_ESTATE_ROOT_CATEGORY_CODES,
                lot_status=TorgiGovClient.DEFAULT_LOT_STATUS,
                subject_rf=region_code,
                page=1,
                page_size=100,
            ),
            archive_region_code=region_code,
            reconcile_missing=False,
            require_source_end=True,
        ),
        SourceSyncSpec(
            "tbankrot.ru",
            TBankrotSearchFilters(
                category_codes=TBankrotClient.REAL_ESTATE_CATEGORY_CODES,
                region=TBankrotClient.normalize_region_filter(region_code),
                page=1,
                page_size=100,
            ),
            archive_region_code=region_code,
            reconcile_missing=False,
            require_source_end=True,
        ),
        SourceSyncSpec(
            "lot-online.ru",
            LotOnlineSearchFilters(
                category_id=LotOnlineClient.DEFAULT_CATEGORY_ID,
                region_feature=region_name,
                archive_mode="false",
                page=1,
                page_size=96,
            ),
            archive_region_code=region_code,
            reconcile_missing=False,
            require_source_end=True,
        ),
    )
