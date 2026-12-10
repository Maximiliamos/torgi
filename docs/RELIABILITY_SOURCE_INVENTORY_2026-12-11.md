# ETP source inventory and evidence status — 11 December 2026

## Scope and interpretation

This is a static repository audit of `direct_etp_catalogue.PROFILES`,
`PILOT_SOURCE_IDS`, `ADDITIONAL_ETP_SOURCE_IDS`, `SEVEN_SOURCE_IDS`,
connector registration and the documented parser strategies.

It is **not** a live availability report. No external catalogue or detail-page
requests were executed during this code change, and no provider access guard was
bypassed. A profile, connector registration, scheduled spec or fixture test does
not prove that a provider is currently reachable or that a full source is
production-ready.

The runtime Reliability API exposes all 22 profiles, including those without
database history. Readiness promotion is evidence-based and ordered:
`discovered → catalogue_verified → detail_verified → parser_tested → canary_ready → production_enabled`.
The `paused` and `retired` states are explicit lifecycle overrides.

## Inventory matrix

| # | Source | Profile strategy | Repository evidence / unresolved verification |
|---:|---|---|---|
| 1 | `m-ets.ru` | `existing` | Existing M-ETS connector and source-specific tests. The direct-catalogue profile explicitly says not to duplicate ingestion; the captured search HTML/pagination/archive contract in that module is not yet verified. |
| 2 | `lot-online.ru` | `existing` | Already part of nationwide ingestion. The direct-catalogue profile explicitly says not to double-count it. |
| 3 | `cdtrf.ru` | `cdtrf_cards` | Dedicated `CdtrfSourceCrawler`, SSR catalogue and Nuxt detail path exist. The profile note says JS/API pagination still requires verification. |
| 4 | `nistp.ru` | `nistp_lot_rows` | Browser-confirmed GET in lot mode; rows represent lots, not trade-mode procedures. NISTP-specific eligibility/detail checks remain mandatory. |
| 5 | `alfalot.ru` | `alfalot_lots` | Public upcoming-sale lot route is defined. Current and paused lots require separate page evidence. |
| 6 | `rts-tender.ru` | `rts_grid_cards` | Read-only pilot connector. Public Angular cards mix arrest, non-stationary rights and other sections; detail API and pagination remain unverified. Not part of the scheduled source set. |
| 7 | `roseltorg.ru` | `research` | Public privatization section is known; an accessible and verified sale-listing route remains to be established. |
| 8 | `sberbank-ast.ru` | source-specific scheduled connector | UTP PurchaseView detail route is verified. The bankruptcy landing path uses a browser localStorage filter; an equivalent verified HTTP listing is not documented. |
| 9 | `fabrikant.ru` | `links` | Public bankruptcy-sale search exists. Candidate extraction is deliberately conservative. |
| 10 | `arbbitlot.ru` | `links` | Public auction/view pages exist; the listing routes still require confirmation. |
| 11 | `etpu.ru` | `table_lots` | Public per-lot table strategy is implemented. |
| 12 | `sistematorg.com` | `trade_rows` | Public trade table contains embedded numbered lots; trade/lot identity must remain row-scoped. |
| 13 | `centerr.ru` | `table_lots` | Public per-lot table strategy is implemented. |
| 14 | `aukcioncenter.ru` | `trade_rows` | Public trade table exists; detail URLs still require confirmation. |
| 15 | `etp-profit.ru` | `trade_rows` | Public HTML trade list exists; the separate www platform version requires its own evidence. |
| 16 | `ausib.ru` | `research` | A verified public catalogue route has not yet been established. |
| 17 | `vertrades.ru` | `verdict_lots` | Public property/arrest auction table exists; bankruptcy is a separate section and must not be inferred from the arrest list. |
| 18 | `utender.ru` | `research` | A verified public catalogue route has not yet been established. |
| 19 | `rus-on.ru` | `trade_rows` | Public bankruptcy trade register is identified. |
| 20 | `electro-torgi.ru` | `research` | Current public trade-list route still requires confirmation. |
| 21 | `zakazrf.ru` | `table_lots` | Public per-lot table strategy is implemented. |
| 22 | `utpl.ru` | `table_lots` | Public per-lot table strategy is implemented. |

## Last retained live survey evidence

The latest retained run is [ETP 22-source read-only inventory #47827180523,
attempt 2](https://github.com/Maximiliamos/torgi/actions/runs/47827180523).
The read-only job was re-run on 10 December 2026 at 22:25 UTC. The workflow
record remains on main SHA `983b35c0b713837ee5f72a0fb358b79766310b98`; this is
a fresh provider survey, not validation of the current PR code SHA.

Latest artifact:
- Name: `etp-22-source-readonly-inventory`
- Artifact ID: `16463770661`
- SHA-256: `8c3172dca14b81b53a4f5cb08b14fccde1f15202c8e2cf189964f61c9931cadf`
- Profiles probed: 22 of 22
- Candidate rows: 15
- `complete_source_inventory=false`
- `detail_verified=false`, `pagination_verified=false`
- `production_database_writes=0`, `archival_allowed=false`,
  `map_publication=false`

| Survey outcome | Sources | Count |
|---|---|---:|
| Existing connector; not reassessed by this survey | M-ETS, Lot-online | 2 |
| Candidates found; detail identity not verified | NISTP (1), ETPU (5), RUS-On (1), ZakazRF (5), UTPL (3) | 5 |
| No public catalogue contract established | Roseltorg, Sberbank-AST, Ausib, uTender, Electro-torgi | 5 |
| No matches or changed HTML/filter contract | CDTRF, Alfalot, ARBbitLot, SistemaTorg, Aukcioncenter | 5 |
| Blocked or parser/transport error | RTS-Tender (HTTPError), Centerr (ReadTimeout), ETP-Profit (EtpCatalogError) | 3 |
| Blocked by access gate; no probe permitted | Fabrikant, Vertrades (provider circuit cooldown) | 2 |

The five candidate sources yielded 15 candidate rows in total. They are not
verified detail pages or importable lots. Fabrikant and Vertrades were blocked
by the existing provider cooldown and were not retried or bypassed.

The survey is bounded first-page evidence, not a complete source run. It does
not promote any source to `catalogue_verified`. The workflow record does not
include a Home worker image SHA, so the fresh provider survey must not be
presented as acceptance of the current PR revision or as proof that a parser
was tested on that revision.

## Scheduling and duplication boundaries

- `PROFILES` contains exactly 22 unique `source_id` values.
- The 22-profile inventory is not the same thing as the production schedule.
- The scheduled source set is assembled from the seven-source set, the additional
  ETP set and Fedresurs. The sets overlap; they must be treated as sets, not
  summed as independent counts.
- M-ETS and Lot-online already have ingestion paths. The direct-catalogue module
  represents them for inventory only and must not scrape them a second time.
- RTS-Tender is a bounded read-only pilot, not a scheduled production source.
- Research-only profiles must remain visible as discovered, not silently marked
  as parser-tested or canary-ready.

## Evidence contract

| Stage | Accepted evidence |
|---|---|
| discovered | Membership in `direct_etp_catalogue.PROFILES`. |
| catalogue_verified | Timestamp of a successful complete source run. A partial run is insufficient. |
| detail_verified | Explicit, parseable timestamp and evidence reference for a first-party detail identity/field check. |
| parser_tested | Explicit, parseable timestamp and reference to source-specific parser contract tests/fixtures. |
| canary_ready | Explicit, parseable timestamp and reference to a bounded read-only canary on an exact revision. |
| production_enabled | All prior stages verified, source currently configured, and explicit timestamped production acceptance evidence tied to a full 40-character deployed Git SHA. Configuration alone is insufficient. |
| paused / retired | Active `source_paused:<source_id>` or `source_retired:<source_id>` setting, including its key and update timestamp. |

Missing or malformed evidence does not advance a stage. The API exposes the
evidence reference, timestamp, reason and next action. Connector registration
and source scheduling remain separate operational attributes.

## Live verification still required

For every source not already covered by an accepted production record, an
operator-controlled read-only check must separately verify:

1. Catalogue URL and provider-owned host.
2. First, middle and final page/cursor behaviour with bounded pagination.
3. A first-party detail URL and exact trade/lot identity.
4. Required fields and source-specific schema fingerprint.
5. Parser extraction against captured provider-owned fixtures.
6. Duplicate rate and advertised-versus-observed counts where the provider
   exposes them.
7. A bounded canary on the exact code SHA, with no missing-lot reconciliation.
8. The resulting timestamped evidence record.

M-ETS and Lot-online must not be duplicated by the direct-catalogue workflow.
Fedresurs access approval and cooldown gates remain in force.

No production source was enabled, no production database was changed and no
production deployment was performed as part of this audit.

## Integration correction
Catalogue readiness requires membership in the 22-profile registry. Production readiness requires a registered and configured connector, all prior evidence, and both canary and production evidence tied to the exact current `BANKROTAI_DEPLOY_SHA`. A missing or mismatched deployed SHA is not accepted. Evidence references are persisted metadata; they are not independently fetched by the dashboard.
