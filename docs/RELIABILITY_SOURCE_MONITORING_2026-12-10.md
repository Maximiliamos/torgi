# Reliability monitoring contract — updated 11 December 2026

## Freshness and snapshot completeness

The API keeps these facts separate:

- `last_attempt_at` / `last_attempt_status`: the most recent source-run attempt and its outcome.
- `last_success_at`: the most recent successful source run, including a partial run.
- `last_complete_success_at` / `last_full_snapshot_at`: the most recent successful run with `complete_source_run=true`.
- `freshness_status`: age of the most recent successful run.
- `coverage_status`: age of the most recent complete snapshot.
- `snapshot_completeness_status`: completeness of the most recent attempt (`complete`, `partial`, `failed`, `running`, `queued`, `previous_complete`, `incomplete`, or `not_attempted`).

A fresh previous full snapshot does not turn a newer partial attempt into a complete one. A partial attempt does not erase the timestamp of the last verified full snapshot.

## Inventory and evidence-backed lifecycle

The Reliability API includes every profile in `direct_etp_catalogue.PROFILES` (expected count: 22), even if it has no database history, no connector registration or no production source specification.

Stages:

1. `discovered` — present in the 22-profile registry.
2. `catalogue_verified` — a successful complete source run is recorded.
3. `detail_verified` — explicit timestamped detail evidence exists, after catalogue verification.
4. `parser_tested` — explicit timestamped parser-test evidence exists, after detail verification.
5. `canary_ready` — explicit timestamped canary evidence exists, after parser verification.
6. `production_enabled` — the source is configured, all previous stages are evidenced, and explicit production acceptance evidence exists.
7. `paused` — an active `source_paused:<source_id>` setting exists.
8. `retired` — an active `source_retired:<source_id>` setting exists.

The `paused` and `retired` states override ordinary readiness. Connector registration and configuration are displayed as separate attributes; neither one advances a source by itself.

Higher-stage evidence is read from `SourceHealthState.metadata_json.readiness_evidence`. Each entry must have a parseable `verified_at` timestamp, a non-empty evidence reference and a full 40-character Git commit SHA in `verified_sha`. Later stages cannot skip missing earlier evidence. Production acceptance must identify the deployed SHA. Pause/retirement evidence includes the corresponding active setting key and its update timestamp.

See [the 22-source inventory and static verification matrix](RELIABILITY_SOURCE_INVENTORY_2026-12-11.md). That matrix is a repository audit, not a claim that all 22 public sites were live-probed.

## Failure classification and circuit breaker

Provider observations are distinct from access-gate decisions.

Provider and transport observations include DNS, TLS, connect/read timeout, network failure, HTTP 429 and HTTP 5xx. Authentication and access limitation are separate. Parser/schema failures, validation, data disagreement and internal errors are not silently treated as network outages.

Gate decisions include manual pause, global circuit cooldown, source circuit cooldown, retry cooldown and unavailable access guard. A gate decision is not a new provider failure: it records a separate gate timestamp/category/reason and preserves the last provider failure, operational failure count, circuit state and retry deadline.

A successful source run or a successful explicit recovery probe may close the circuit. A blocked retry cannot close it.

## UI and API

The `/api/reliability/sources` response exposes:

- all 22 profiles and the configured/registered/effective-scheduled flags;
- readiness stage, reason, next action, checked timestamp and evidence;
- latest attempt status and last full snapshot timestamp;
- provider error category and separate last gate-block details;
- aggregate readiness stage counts.

The Reliability source row shows the readiness stage in Russian. Expanded details show the reason, next action, accepted evidence, last successful run, last full snapshot, latest attempt completeness and gate-block information.

## Production evidence caveat

A skipped workflow is not a pass. A CI pass is not a production probe. The current PR still requires CI on its latest exact SHA and a subsequent exact-SHA deployment/acceptance sequence. No production source was enabled, no production database was changed and no deployment was performed by this PR.

## Integration correction
Catalogue readiness requires membership in the 22-profile registry. Production readiness requires a registered and configured connector, all prior evidence, and both canary and production evidence tied to the exact current `BANKROTAI_DEPLOY_SHA`. A missing or mismatched deployed SHA is not accepted. Evidence references are persisted metadata; they are not independently fetched by the dashboard.
