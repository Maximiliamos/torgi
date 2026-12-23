from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AppDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)


class SourceHealthDTO(AppDTO):
    source_system: str
    status: str
    items_seen: int = 0
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    last_complete_success_at: datetime | None = None
    last_failure_at: datetime | None = None
    last_error: str | None = None
    last_historical_error: str | None = None
    last_error_category: str | None = None
    last_gate_block_at: datetime | None = None
    last_gate_block_category: str | None = None
    last_gate_block_reason: str | None = None
    circuit_state: str = "closed"
    circuit_open_until: datetime | None = None
    next_retry_at: datetime | None = None
    retryable: bool = False
    operational_failure: bool = False
    consecutive_operational_failures: int = 0
    last_probe_at: datetime | None = None
    last_probe_success_at: datetime | None = None
    network_fingerprint: dict[str, Any] | None = None
    freshness_status: str = "unknown"
    coverage_status: str = "unknown"
    freshness_age_seconds: int | None = None
    complete_snapshot_age_seconds: int | None = None
    last_duration_ms: int | None = None
    last_complete_source_run: bool = False
    acceptance_catalogue_at: datetime | None = None
    acceptance_catalogue_fresh: bool = False
    manual_catalogue_configured: bool = False
    last_pages_scanned: int = 0
    last_items_inserted: int = 0
    last_items_updated: int = 0
    last_items_unchanged: int = 0
    last_items_archived: int = 0
    last_items_failed: int = 0


class DataQualityDTO(AppDTO):
    total_lots: int
    active_lots: int
    archived_lots: int
    duplicate_lots: int
    missing_address: int
    missing_cadastre: int
    missing_price: int
    geocoded_lots: int
    geo_attention_lots: int
    queued_geo_failures: int
    unknown_status_lots: int
    ai_analyzed_lots: int
    document_versions: int


class LotSummaryDTO(AppDTO):
    id: int
    external_id: str
    source_system: str
    title: str
    category: str
    region_slug: str | None
    address: str | None
    current_price: float | None
    auction_status: str
    is_archived: bool
    duplicate_of_id: int | None
    last_update: datetime
