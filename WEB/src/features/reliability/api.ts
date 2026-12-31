import { requestJson } from "../../lib/api";
import type { OperationsProgress, SourceHealth } from "../../lib/api";

export type ReadinessEvidence = {
  verified?: boolean;
  evidence_present?: boolean;
  active?: boolean;
  configured?: boolean;
  evidence?: string | null;
  verified_at?: string | null;
  verified_sha?: string | null;
};

export type ReliabilitySource = SourceHealth & {
  canonical_id: string;
  display_name_ru: string;
  aliases: string[];
  configured: boolean;
  scheduled: boolean;
  registered: boolean;
  historical_only: boolean;
  paused: boolean;
  overall_status: "healthy" | "degraded" | "failed" | "paused" | "not_checked" | string;
  current_error: string | null;
  last_historical_error: string | null;
  retry_overdue: boolean;
  pilot?: boolean;
  discovered?: boolean;
  retired?: boolean;
  effective_scheduled?: boolean;
  readiness_stage?: string | null;
  readiness_stage_ru?: string | null;
  readiness_reason?: string | null;
  readiness_next_action?: string | null;
  readiness_checked_at?: string | null;
  readiness_evidence?: Record<string, ReadinessEvidence>;
  last_attempt_status?: string;
  acceptance_catalogue_at?: string | null;
  acceptance_catalogue_fresh?: boolean;
  manual_catalogue_configured?: boolean;
  last_full_snapshot_at?: string | null;
  last_full_snapshot_age_seconds?: number | null;
  snapshot_completeness_status?: string;
  last_gate_block_at?: string | null;
  last_gate_block_category?: string | null;
  last_gate_block_reason?: string | null;
};

export type ReliabilitySourcesResponse = {
  sales?: SalesSnapshot;
  generated_at: string;
  configured_total: number;
  scheduled_total?: number;
  effective_scheduled_total?: number;
  registered_total: number;
  monitored_total: number;
  inventory_total?: number;
  inventory_configured_total?: number;
  inventory_registered_total?: number;
  inventory_paused_total?: number;
  inventory_retired_total?: number;
  inventory_not_checked?: number;
  readiness_stage_counts?: Record<string, number>;
  paused_total: number;
  healthy: number;
  degraded: number;
  failed: number;
  not_checked: number;
  stale?: number;
  complete_fresh?: number;
  items: ReliabilitySource[];
};

export type PublicationFieldItem = {source_lot_id: number; external_id: string; lot_url: string | null};
export type PublicationFieldGroup = {source: string; field: string; reason: string; reason_code?: string; count: number; open: boolean;
  sample?: PublicationFieldItem[]; page_items?: PublicationFieldItem[]; page_items_complete?: boolean};
export type TradeFormCounts = {
  active: number;
  verified: number;
  review_required: number;
  unknown: number;
  recognized: number;
};

export type TradeFormSnapshot = {
  scope: "audited_22_active_publications";
  review_state: "unverified_count_not_durable_jobs";
  status: "checked" | "stale" | "error" | "not_checked";
  quality_status: "unknown" | "review_required" | "verified";
  as_of: string | null;
  totals: TradeFormCounts | null;
  by_source: Record<string, TradeFormCounts> | null;
};

export type ReliabilitySummary = {
  schema_version: number;
  refresh_state?: "fresh" | "refreshing" | "error";
  generated_at: string;
  system: { status: "ok" | "degraded" | "incident" | string; reasons: string[]; generated_at?: string; deployment_sha: string; app_version?: string; schema_revision?: string };
  sources: Omit<ReliabilitySourcesResponse, "items">;
  geo: OperationsProgress["geocoding"] & { scope_description_ru?: string; population?: number; current_geocoded?: number; actionable?: number; bad_input?: number };
  map: {
    checked_at?: string | null;
    ok: boolean;
    delivery_status?: "ok" | "degraded" | "failed" | "not_checked";
    delivery_mode?: "database_api" | "public_object_store";
    db_ok?: boolean;
    dataset_ok?: boolean;
    s3_manifest_ok?: boolean | null;
    public_ok?: boolean | null;
    mismatch_counts?: { missing: number; extra: number; tile_count: number };
    dataset_version?: string | null;
    dataset_status?: string | null;
    point_count?: number | null;
    published_at?: string | null;
    point_count_matches?: boolean | null;
    tile_count_matches?: boolean | null;
    missing_from_dataset_count?: number | null;
    extra_in_dataset_count?: number | null;
    pending_missing_count?: number | null;
    pending_extra_count?: number | null;
    public_manifest?: { checked?: boolean; ok?: boolean | null; [key: string]: unknown };
  };
  integrity: {
    checked?: boolean;
    status?: "checked" | "stale" | "not_checked" | "error";
    checked_at?: string | null;
    source_without_processed: number;
    processed_without_source: number;
    current_dataset_count: number;
    tile_count_mismatches: number;
    active_and_archived?: number;
    date_invariants?: number;
    date_invariants_breakdown?: Record<string, number>;
    date_invariants_affected_source_lots?: number | null;
    date_invariants_by_source?: Record<string, Record<string, number>> | null;
    critical_count: number;
    warning_count: number;
  };
  host: NonNullable<NonNullable<OperationsProgress["summary"]>["host"]> & {
    read_only?: boolean;
    api?: { status: string };
    database?: { status: string };
    queue?: { status: string };
    disk?: { status?: "ok" | "warning" | "critical" | "unknown"; checked_at?: string | null };
    backup?: { created_at?: string | null; size_bytes?: number | null; restore_verification?: string | null; threshold_hours?: number };
    runner_diagnostic?: { checked_at?: string | null; status?: string };
  };
  data_quality: {
    trade_forms?: TradeFormSnapshot;
    publication_fields_snapshot_at?: string;
    publication_fields?: PublicationFieldGroup[];
    population: number;
    current_population?: number;
    missing_address: number;
    missing_cadastre: number;
    missing_price: number;
    unknown_status: number;
    missing_region: number;
    missing_url: number;
    non_positive_price: number;
    percentages: Record<string, number>;
    policy_version?: string;
    completeness_percent?: number | null;
    defect_percent?: number | null;
    policy_description_ru?: string;
    fields?: Record<string, {
      label_ru: string;
      applicable_fields: number;
      present: number;
      applicable_missing: number;
      not_applicable: number;
      unknown_applicability: number;
      invalid: number;
      invalid_values: number;
      partial_invalid: number;
      completeness_percent: number | null;
      defect_percent: number | null;
    }>;
    totals?: {
      applicable_fields: number;
      present: number;
      applicable_missing: number;
      not_applicable: number;
      unknown_applicability: number;
      invalid: number;
      invalid_values: number;
      partial_invalid: number;
      completeness_percent: number | null;
      defect_percent: number | null;
    };
  };
};

export const fetchReliabilitySummary = () =>
  requestJson<ReliabilitySummary>("/api/reliability/summary");

export const fetchReliabilitySources = () =>
  requestJson<ReliabilitySourcesResponse>("/api/reliability/sources");

export type SaleCounts = Record<"active" | "start_missing" | "end_missing" | "auction_missing" |
  "unknown_no_clock" | "offer" | "geo_missing" | "input_missing" | "inverted" | "price_missing" | "notice_zero" | "price_unchecked" |
  "address_missing" | "date_conflict" | "date_unobserved" | "cadastre_missing" | "geo_no_match" | "geo_validation" | "geo_network" | "geo_terminal" | "geo_pending", number>;
export type SalesSnapshot = {
  as_of: string | null;
  refreshing: boolean;
  error: boolean;
  run_at: string | null;
  run_status: string | null;
  scheduled_pause_at?: string | null;
  scheduled_pause_reason?: string | null;
  items: Array<{ source: string; run_at?: string | null; trigger?: string | null; status: string; complete?: boolean; catalogue_scanned?: boolean; acceptance_catalogue_complete?: boolean; rejected?: number | null; quarantined?: number | null; last_complete: string | null; pages: number | null; added: number | null; seen: number | null; errors: number | null; counts: SaleCounts | null }>;
};
