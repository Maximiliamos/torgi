# ETP stage checklist — operator contract

## Production status update — 2026-12-10, 19:43 UTC

> This update supersedes the older 2026-12-08 evidence snapshot below where they differ. Main branch state is not the same as deployed production state.

- Current main SHA: `d9b52adcaffff96f24af932f07d89a36feefd15d`. PRs #1371, #1373, #1374, #1376 and #1380 are merged. PR #1376 corrected the Reliability false-positive for DB/API map delivery; PR #1380 restored automatic Home runner diagnostics.
- Exact-SHA production deployment is **not confirmed** for this main SHA. Home deploy [run 48629820133](https://github.com/Maximiliamos/torgi/actions/runs/48629820133) failed closed because nationwide ingestion run `381549cc-fd80-461c-a3db-d289e168e370` was still active. No worker replacement or database migration was performed. Cloudflare/REG.RU deployment and downstream acceptance did not complete successfully on this SHA.
- Verified backup [run #101](https://github.com/Maximiliamos/torgi/actions/runs/48626594120): isolated PostgreSQL restore passed; schema `4ef5a6b7c8d9`, UTF8/en_US.utf8 match, restored row counts match the dump snapshot, SHA-256 verified, map storage anomaly=false. The 1.186 GB dump is on D:\BankrotAI\dr-backups. Legacy C: backup roots were removed only after restore and checksum verification.
- Home runner diagnostics [run 48629832738](https://github.com/Maximiliamos/torgi/actions/runs/48629832738): healthy=true, service Running, failed endpoints=0, route interference=false; snapshot persisted.
- P16, date-repair queue v4, source inventory and GEO read-only runs were skipped because Home deployment was blocked. Therefore the 2026-12-08 P16 counts below are historical and must not be presented as current.
- Consolidated PR [#1386](https://github.com/Maximiliamos/torgi/pull/1386) is open. It restores automatic P11 exact-SHA acceptance, correct DB/API vs S3 map validation, S5 re-trigger after Production reliability, and stable Ubuntu 24.04 Python/PG CI runners.
- Point-by-point repair status: [REPAIR_EXECUTION_2026-12-10.md](docs/REPAIR_EXECUTION_2026-12-10.md).

## 2026-12-08 — current production evidence and source-level P16

**Evidence assembled:** 16:10 UTC; P16 baseline at 15:51 UTC and ETP read-only diagnostics completed by 15:55 UTC. This is a bounded diagnostic snapshot, not an approval of all sources.

### Release gates

- Application SHA at snapshot: \`a7c5d2e3a0188c8e2b308d721202d465b3f8a640\`.
- PRs #1358, #1359 and #1360 merged; mandatory CI: 9/9 each ([#1358 run](https://github.com/Maximiliamos/torgi/actions/runs/48060727512), [#1359 run](https://github.com/Maximiliamos/torgi/actions/runs/48061151821), [#1360 run](https://github.com/Maximiliamos/torgi/actions/runs/48092230116)).
- Exact-SHA deploys passed: [Home](https://github.com/Maximiliamos/torgi/actions/runs/48096832212), [Cloudflare](https://github.com/Maximiliamos/torgi/actions/runs/48096832270), [REG.RU](https://github.com/Maximiliamos/torgi/actions/runs/48096832090). [Public WEB smoke](https://github.com/Maximiliamos/torgi/actions/runs/48097904005), [Production functional reliability](https://github.com/Maximiliamos/torgi/actions/runs/48097904009), [Production reliability](https://github.com/Maximiliamos/torgi/actions/runs/48096831933) passed.
- [P16 read-only baseline](https://github.com/Maximiliamos/torgi/actions/runs/48097426010): no active ingestion, 33,502 map points and zero missing projection rows. P16's auction-date inventory has 21 configured sources; 18 have current map rows. \`tbankrot.ru\`, \`vertrades.ru\` and \`zakazrf.ru\` have no current map rows in this report.
- [PR #1363](https://github.com/Maximiliamos/torgi/pull/1363) adds runtime source-access checks before diagnostic requests and a trigger for S5 readiness after \`Production reliability\` completes. Its mandatory CI passed 9/9; merge/deploy was pending at this snapshot.

### Auction-date counts by source

The last date run, \`e305149b-ae71-4800-82af-31741c5ffbeb\`, ended \`partial\` at 15:06:57 UTC. The post-deploy queue returned \`already_submitted\` for the existing v3 idempotency marker; it did not create a second mass task. P16 reports 10 \`success\` and 10 \`partial\` runs in its 72-hour window. There was no active run at the P16 snapshot.

| Source | Map rows | Applicable complete | Unresolved applicable | No exact receipt | Errors | Empty | Partial | Not checked | Start-only |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| alfalot.ru | 5 | 0 | 5 | — | — | 5 | — | 0 | 0 |
| arbbitlot.ru | 51 | 40 | 11 | — | — | 11 | — | 0 | 40 |
| aukcioncenter.ru | 5 | 0 | 5 | — | — | 3 | 2 | 5 | 0 |
| bidexpert.ru | 5,638 | 5,518 | 120 | — | — | — | 120 | 0 | 0 |
| cdtrf.ru | 1,563 | 1,531 | 32 | — | 26 | — | 6 | 28 | 0 |
| centerr.ru | 83 | 62 | 21 | — | — | 21 | — | 0 | 8 |
| etpu.ru | 90 | 90 | 0 | — | — | — | — | 0 | 29 |
| fabrikant.ru | 161 | 108 | 53 | 53 | — | — | — | 53 | 0 |
| fedresurs.ru | 499 | 499 | 0 | — | — | — | — | 0 | 0 |
| lot-online.ru | 1,610 | 438 | 1,172 | — | — | 1,172 | — | 0 | 0 |
| m-ets.ru | 1,735 | 586 | 1,149 | — | — | 14 | 1,135 | 0 | 0 |
| nistp.ru | 715 | 455 | 260 | — | — | — | 260 | 0 | 2 |
| rus-on.ru | 183 | 173 | 10 | 8 | — | — | 2 | 10 | 0 |
| sberbank-ast.ru | 63 | 63 | 0 | — | — | — | — | 0 | 0 |
| sistematorg.com | 161 | 161 | 0 | — | — | — | — | 0 | 0 |
| torgi-russia.ru | 16,085 | 10,069 | 6,016 | 5,952 | 9 | 44 | 11 | 5,975 | 0 |
| torgi.gov.ru | 4,845 | 4,154 | 691 | — | — | — | 691 | 0 | 0 |
| utpl.ru | 10 | 3 | 7 | — | — | 7 | — | 7 | 1 |
| **TOTAL** | **33,502** | **23,950** | **9,552** | **6,013** | **35** | **1,277** | **2,227** | **6,078** | **80** |

\`—\` means that this receipt category was not recorded for that source in the P16 report; it must not be silently converted to zero. The four unresolved receipt classes are disjoint and sum to 9,552: no exact receipt 6,013, errors 35, empty 1,277, partial 2,227. An empty observation does not prove that the provider has no date.

Across all sources, 11,733 rows miss at least one of deadline/auction fields and 7,320 miss application start. These field-level counts overlap. There are also 2,181 public-offer periods without an auction; these are handled separately and must not be treated as missing auction dates. Examples: Торги России 833, М-ЭТС 586, CDTRF 562, ГИС Торги 10. The applicable-timing counters above are the acceptance metric.

### Access gates — do not bypass

At the P16 snapshot, date refresh was blocked for eight sources:

- Half-open after upstream/network failures: \`aukcioncenter.ru\` (\`unknown_upstream\`), \`etpu.ru\` (\`unknown_upstream\`), \`fabrikant.ru\` (\`unknown_upstream\`), \`rus-on.ru\` (\`read_timeout\`), \`utpl.ru\` (\`http_429\`), \`vertrades.ru\` (\`unknown_upstream\`).
- \`fedresurs.ru\`: provider access limited.
- \`tbankrot.ru\`: manual pause.

No circuit, manual pause or lease may be reset to force a probe. A source gate can change between catalogue and detail requests, so every new request must re-check the live gate. PR #1363 adds that dynamic check to ETP inventory, parser checklist, QA map, direct catalogue and incremental diagnostics. Its tests assert that a gate change stops subsequent requests.

### First-party card and read-only evidence

- **Лот-онлайн:** stage checklist saw 146 sample lots over two pages; one exact detail identity was verified. The sample's price/status/category checks passed, but full pagination/source coverage was not proven. Regression fixtures bind to \`product_id=1761438\` and primary detail \`lotId=200716003\`; they parse explicit application start/deadline labels and do not promote a public-offer result date to an auction date. The 1,172 empty P16 observations remain unresolved, not evidence of absent dates.
- **Торги России:** #1360 reads timeline labels only from the exact requested detail DOM, excludes recommendation and \`noindex\` cards, and leaves conflicting payload/DOM dates unresolved. Regression fixture \`6754487\` verifies the primary-card boundary. P16 has 5,975 not-recently-checked candidates and a closed source gate. No post-#1360 mass refresh has completed yet; wait for the scheduled run and terminal status.
- **М-ЭТС:** bounded pagination verified five pages and 100 distinct catalogue IDs; 10 exact detail identities were validated with zero rejects. The Home read-only pilot validated 5/5 detail probes. Regression fixtures include \`240512-1\`, \`242979-1\`, \`241542-1\` and \`230747-5\`, including public-offer period semantics and exact SKU binding. P16: 586 public offers are complete; 1,149 applicable timings remain unresolved (1,135 partial, 14 empty). The checklist's listing sample has unknown catalogue status, while the independent detail status was verified; keep these stages separate.
- **CDTRF:** Home read-only pilot validated 5/5 details; P16 has 32 unresolved applicable timings (26 errors, 6 partial) and 28 not-recently-checked candidates.
- **All-source ETP QA:** 21 profiles, 89 candidates, 7 mapped candidates, zero DB/map writes. The 22-source inventory probed 22/22 but explicitly reports \`complete_source_inventory=false\`, \`archival_allowed=false\`, \`map_publication=false\`; none are certified for ingestion.
- **Parser stage checklist:** 22 sources, sample-only. It reported 17 first failures/blocks. This is not 17 confirmed parser defects: it includes three explicitly blocked profiles, provider access/schema failures and sample-only missing prices/status/classification. Reassess each only when the provider gate permits a request and an exact primary card supports the diagnosis.

### Safe next sequence

1. Keep the current 12-hour per-lot cooldown. Do not create another mass task while a date run is active; the v3 post-deploy queue marker already exists.
2. Let the scheduled auction-date task run at 06:30/18:30 UTC. Inspect the run to terminal status; \`partial\` is terminal but not success.
3. Take a fresh P16 read-only baseline after the terminal run and compare each source's no-receipt/error/empty/partial/start-only counters.
4. Re-probe only sources whose gates allow requests. Fix confirmed parser defects with exact primary-card fixtures and regression tests; do not weaken identity, date-conflict, source-end, access or archival guards.
5. Treat S5/ETP canary \`skipped\` as not run, never as a pass. The previous S5 readiness failure was a trigger-order race: the verifier started before \`Production reliability\` completed. PR #1363 adds that completion trigger and a regression assertion.


**ТЕСТЫ обновлённой интеграции:** [Production reliability run 42532420382](https://github.com/Maximiliamos/torgi/actions/runs/42532420382) на кодовом SHA `eaec0e19d00b5167ba1e6e08adfda130badf55a3` завершился успешно: **9/9 проверок, SQLite 1 472 passed / 11 deselected**, PostgreSQL, WEB, lint/types, миграции, Windows и оба Docker smoke. REG.RU S3 diagnostics 42532420330 тоже success, но это проверка CI, не proof публичного manifest 8 ноября. Последний документационный commit проверяется отдельно.

**Фоновый GEO-статус Home:** [Phase 3 Lite 42530629088](https://github.com/Maximiliamos/torgi/actions/runs/42530629088) от 8 Nov показал `geo_percent=61.3`, `geo_actionable_remaining=9`, `geo_deferred_no_match=45408`, `geo_deferred_validation=1836`, `geo_network_wait=3`, `geo_external_network_degraded=false` и одну текущую MapDataset; статистика по всей системе, **не доказательство GEO 87 новых лотов**.


## 2026-11-09 — source-end, SQL archive evidence and map verification gates

Run `f572bdff-3db1-41bf-94a4-1f75ab690232` (8 Nov 21:00 MSK):
operator SQL confirms `partial`, 87 inserted / 6 235 updated /
1 383 archived, with **6 success and Torgi Russia partial**.
Reason-code archival breakdown remains **UNVERIFIED**:

| Source | Pages | Seen | Inserted | Updated | Archived | Source full acceptance |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| GIS | 1 873 | 16 945 | 12 | 6 | 49 | success / complete |
| Lot-online | 45 | 3 042 | 4 | 34 | 2 | success / complete |
| Torgi Russia | 1 366 | 20 427 | 50 | 234 | 0 | PARTIAL, 1 malformed quarantine |
| BidExpert | 1 620 | 7 200 | 0 | 4 380 | 1 332 | success / complete; archive AUDIT BLOCKER |
| M-ETS | 153 | 1 | 1 | 0 | 0 | success / NOT complete, collapsed funnel |
| CDTRF | 32 | 1 595 | 17 | 1 578 | 0 | success / NOT complete, DB churn audit |
| NISTP | 143 | 202 | 3 | 3 | 0 | success / NOT complete, statuses/detail evidence pending |

Previous 7 Nov run `7810df7b-fb90-4c9f-9039-546ed151172b`
showed M-ETS 155 pages/1 191 eligible, versus one in this run;
neither successful page traversal nor `items_seen=1` is a full
source acceptance. NISTP #1115/#1116 remain open.

REG.RU/WEB: current DB MapDataset
`20261108T215500614188Z-r6-bundle-s3`, 73 488 points. Public S3
manifest and run-specific GEO/marker presence **NOT_TESTED** in this audit.

| Stage | Code | Tests | Merged | Deployed | Home verified | Accepted |
| --- | --- | --- | --- | --- | --- | --- |
| PR #1157 parallel seven-source baseline | YES | CI success before merge | YES | Latest Home merge guard held while run active | 8 Nov source rows only | NO 7/7 |
| PR #1162 incremental full-catalogue + detail reuse | IN PROGRESS | latest CI required | NO | NO | NO | NO |
| BidExpert archive reason audit | read-only exporter prepared | offline AST contract | NO | NO | NO | NO |
| M-ETS detail funnel and NISTP per-lot proof | checkpoint inspection prepared | selected regressions | NO | NO | NO | NO |
| CDTRF semantic-write proof | metrics available | needs DB profiling | NO | NO | NO | NO |
| 8 Nov public GEO/S3/map acceptance | current DB dataset known | public manifest outstanding | n/a | n/a | DB row only | NO |

Do not disable source reconciliation/identity/price guards, bypass
lease or auto-publish to turn status green. See
`docs/ETP_SEVEN_SOURCE_RUN_2026-11-08_FINAL_AUDIT.md`.


## 2026-11-07 — первый full-selected Home run после PR #1130

Run `7810df7b-fb90-4c9f-9039-546ed151172b` завершил source walks, но общий
статус `failed`, поэтому этапы GEO/Map/повторное расписание не приняты.

| Источник | Фактический результат | Статус |
| --- | --- | --- |
| ГИС Торги | timeout после 479 страниц/3,715 seen | FAIL; нужен no-VPN retry |
| Lot-online | timeout до первой страницы | FAIL; нужен no-VPN retry |
| Торги России | 2 страницы/44 seen; nested-region PASS; structured trade type сломал PostgreSQL upsert | FAIL; исправление + retry |
| BidExpert | 1,450 страниц/6,353 seen | PASS source walk; 1,634 архивов требуют отдельной проверки |
| МЭТС | 155 страниц/1,191 persisted eligible, 1,187 inserts, archive 0 | PASS selected paginator; acceptance flag fix pending |
| ЦДТ | 32 страницы/1,588 seen, 309 inserts, 1,279 updates, archive 0 | PASS выбранного каталога |
| НИСТП | 144 страницы/815 eligible details, 798 inserts, 17 updates, archive 0 | PASS выбранного каталога; #1115/#1116 остаются |

Финальная cross-source dedupe превысила PostgreSQL `statement_timeout`; свежая
после-run карта отсутствует. Этапы 10–12 остаются `FAIL/NOT_TESTED` до
пакетной дедупликации, точечных повторов, GEO и публичной S3-проверки.

## 2026-11-07 — фактический run и full selected-catalogue scheduling

Production DB run `26ca1925-068f-4d86-ad7b-53d6482f5c21` независимо
подтверждён: `torgi.gov.ru`, Lot-online, BidExpert, НИСТП, ЦДТ и МЭТС имеют
source-run `success`; «Торги России» остановлены region guard до insert/update/
archive. Пятистраничный результат НИСТП 10, ЦДТ 5, МЭТС 4 — это лимит старого
кода, а не размер каталогов. Фоновый MapDataset после run существует, но это не
заменяет новый full-source + GEO + public-S3 acceptance.

| Источник | Реальный run 06/07.11 | Новая штатная спецификация | Оставшийся блокер |
| --- | --- | --- | --- |
| Торги России | FAIL после page 1; 23 unchanged candidates, 0 insert/update/archive | `region_title` + live nested `region.title`, строгий expected region code сохраняется | Нужен no-VPN source-only/full повтор и terminal proof |
| НИСТП | 5 pages, 10 inserts, archive 0 | до 500 pages, обязательный source end, все eligible details, reconcile off | #1115 catalogue-only; #1116 43 terminal leaks |
| ЦДТ | 5 pages, 2 inserts/3 updates, archive 0 | API page size 100, total/last-page/ID/detail guards, reconcile off | Live full production result ещё NOT_TESTED |
| МЭТС | 5 pages, 4 unchanged, archive 0 | stateful full selected catalogue, total/terminal/cross-page/detail price+status checks, reconcile off | Категории 11/40 вне доказанного selected scope |

Статус этапа 12 остаётся `NOT_TESTED` до двух реальных успешных штатных
09:00/21:00 циклов на развёрнутом SHA. Кодовый full paginator нельзя помечать
PASS до no-VPN Home run. Исторический раздел PR #1128 ниже фиксирует прежний
5-page контракт и теперь считается superseded новой реализацией.

## 2026-11-06 — 09:00/21:00 MSK bounded scheduled discovery, PR #1128

**Engineering change under review**: [PR #1128](https://github.com/Maximiliamos/torgi/pull/1128)
extends the existing Celery `automatic_nationwide_lot_refresh_task("full")`
at **06:00 and 18:00 UTC** (09:00/21:00 Moscow time).
It does **not** add a second scheduler. The scheduled source set
contains **M-ETS, CDTRF and NISTP** with **5-page limits** and
`reconcile_missing=False`. M-ETS/CDTRF have at most two individual
details per page. NISTP also has a two-detail-attempt-per-page limit,
but only source rows with one of the **three exact provider active
statuses** can be considered; only independently validated per-lot
identity, matching initial price and active individual detail status
may be persisted. Missing NISTP high-numbered sections (issue #1115)
and terminal source states (issue #1116) must remain excluded.

**Alfalot is NOT enabled**: production backend still targets
`SUPCOMING`; the official `stateFilter_GD` request+pagination
contract is missing. Adding a source to a 5-page discovery schedule
does not prove full inventory, active scope, all details, or
source-wide production acceptance.

| Gate | Status in PR review |
| --- | --- |
| Source specs and Celery 09:00/21:00 wiring | IMPLEMENTED for 3 sources, **not merged/deployed** at document authoring |
| Exact NISTP status+per-lot detail/price before write | IMPLEMENTED, awaiting PR CI/new Home evidence |
| Missing-lot archival via source reconciliation | DISABLED (`reconcile_missing=False`) |
| Global deduplication, independently expired-lot policies, GEO and map dirtiness | Still part of **existing core ingestion**; not a strictly read-only task |
| Source 09:00/21:00 execution and 3-source per-run success | **NOT_TESTED until exact-SHA Home deploy and DB run records** |
| Alfalot | **BLOCKED**, no scheduled spec |
| S0–S7 / 22-source acceptance | UNCHANGED; NISTP #1115/#1116 remain open |

**Operator verification after merge:** confirm deployed worker+beat image
matches the merge SHA; inspect the **next** scheduled source runs in
`LotSyncRun`/`LotSyncSourceRun` with trigger `celery-beat`, each source
pages/items/inserted/updated/archived/errors; check runtime pause/
circuit and lease. The 21:00 MSK tick preceding PR merge ran **old
main** and is not evidence that the three new sources were scheduled.


The bounded `etp_parser_checklist` module provides a **live read-only,
stage-by-stage diagnostic for all 22 registered target sources**, including
the existing Lot-online connector. It never imports, reconciles, geocodes,
archives or publishes data. Its purpose is explaining why an ETP adapter
stops, not certifying a complete source scan.

## NISTP + CDTRF: operator-verified milestone (2026-11-06)

Verified on 2026-11-06: integration [PR #1118](https://github.com/Maximiliamos/torgi/pull/1118)
at code head `831814fa5bbe65ec11b4280495db9165c22e7693` passed **10/10 CI checks** and
was merged to `main` as `837f22af93ca3890d6ea32f759bc5ec9a1e1a87a`:
[Production reliability](https://github.com/Maximiliamos/torgi/actions/runs/42135005571)
and [S3 diagnostics](https://github.com/Maximiliamos/torgi/actions/runs/42135005538).
Local focused suites passed **221 tests** (115 source/detail + 106 catalogue/structure).
CI ran full mypy successfully with pinned dependencies; local ambient GEO typing
errors do not override that CI result. Source-ID mutability and nullable diagnostic
values are corrected without relaxing lot identity or price guards.
Those changes remain in current `main` `dfd82647a23a6d8878cbfa33c0fc14e0da724f50`.
Exact-SHA platform deployment is now `PASS` in the Home/REG.RU/Cloudflare runs
listed in the M-ETS update below, but NISTP/CDTRF source acceptance remains
open and blockers #1115/#1116 remain unresolved. Passing PostgreSQL CI tests
did not import source lots into the production database. Platform S3/WEB
deployment is not proof that either source completed import/GEO/map acceptance.

**Scope = source parser fixes and read-only diagnosis, NOT S0–S7 acceptance.**
The source-level work for this iteration is documented in
[ETP_NISTP_CDTRF_AGENT_HANDOFF_2026-11-06.md](ETP_NISTP_CDTRF_AGENT_HANDOFF_2026-11-06.md).
The stage diagnostic below runs on up to two pages; it does **not**
automatically ingest or replace the deeper no-VPN 10/30-lot evidence.

| Stage / evidence | NISTP (`nistp.ru`) | CDTRF (`cdtrf.ru`) |
| --- | --- | --- |
| Official catalogue/page contract | **PASS for two read-only 142-page walks:** 2,716 stable IDs and matching record digest | **PASS for two selected 64-page walks:** 6,351 stable IDs, identical digest |
| Source-selected active scope | **BLOCKED**: 43 terminal statuses (40 completed, 2 failed, 1 cancelled) leaked through selected active filters — [#1116](https://github.com/Maximiliamos/torgi/issues/1116) | **NOT_TESTED** for provider-wide completeness; the selected category/status partition was traversed twice |
| Individual detail + ID + price (fresh live sample) | **9/10 PASS, 1 BLOCKED**: `nistp.ru:502379:259`; no section for requested high lot | **10/10 PASS**, 2 HTML/Nuxt lot-title divergence review flags (identity/initial price checked) |
| Missing/exceptional per-lot details | **7/7 exact catalogue rows PASS, 0/7 individual sections:** 139,179,239,259,339,439,539; common trade-only URL, [#1115](https://github.com/Maximiliamos/torgi/issues/1115) | Older seven failed IDs are no longer on their original selected pages; **0/7 revalidated**, not a corrected-lot score |
| Non-destructive offline tests / integrated CI | **PASS**: 221 focused local tests across both sources and catalogue/structure regressions; 10/10 CI at `831814f` | Same integrated validation; fresh 10/10 source sample is separate live evidence |
| `complete_source_inventory` / `production_import` / GEO / map / `scheduler` | **NOT ACCEPTED / NOT TESTED here** | **NOT ACCEPTED by this new QA; staging/production E2E NOT TESTED here** |

All staged-source and detail-readiness observations in this snapshot
are **independent operator Windows logs**, not GitHub CI. Source PR stack
[#1105](https://github.com/Maximiliamos/torgi/pull/1105) through
[#1114](https://github.com/Maximiliamos/torgi/pull/1114) remained open,
unmerged on the last GitHub inspection; no automatic allowlist, production
write, GEO, archival or map activation may follow from these scores.
The zero-write claim applies to these *new diagnostic runs* only; older
CDTRF production records are described separately in the 02.11 snapshot.

Directly inspected local evidence (not GitHub artifacts):

- NISTP: `D:\BankrotAI\etp-evidence\nistp-diagnostic-20261106-002031.log`:
  two 142-page walks, 2,716 IDs and 43 terminal-status rows per pass.
  Examples: `501045:2` page 53, `500370:3` page 63, cancelled `499277:1` page 77.
  The cause of filtering leakage remains unproven; do not replace it with a hypothesis.
- CDTRF: `D:\BankrotAI\etp-evidence\cdtrf-full-readonly\cdtrf-pass-{1,2}-20261105T212709Z.json`:
  revision `426619f`, 64/64 pages, 6,351 IDs per pass, zero observed overlap/gap,
  matching digest `d2bc4f63001daaa29d3326b6544a8276577ce9e8e327990b72ffab093c937261`.
  These are later passes than the earlier 6,352-ID walk that observed live drift.
  Both per-pass reports retain `stable_point_in_time_snapshot=false`. The wrapper
  comparison's `true` value is an overstatement: equal ID sets do not prove an atomic
  provider snapshot or unchanged prices/statuses. Keep snapshot proof NOT_TESTED.
- Fresh details: `D:\BankrotAI\etp-evidence\two-source-detail-qa\nistp-ru-20261105T233118Z.json`
  and `cdtrf-ru-20261105T233118Z.json`: respectively 9/10 and 10/10;
  CDTRF has two title-review flags. These reports do not test the integrated SHA live.

**Operator checklist to move source status forward (do not auto-check):**

- [x] NISTP two full selected-catalogue traversals with matching IDs/hashes
      (coverage observed, **active-scope completeness NOT certified**).
- [x] CDTRF two full **selected-catalogue** traversals with matching IDs/hashes
      (not complete provider inventory).
- [x] NISTP parser recognizes own numbered lot fields without borrowing
      fields from malformed sibling sections; four earlier errors recovered.
- [x] CDTRF HTML/NUXT verified title discrepancy handled without weakening
      `tradeId`, `tradeLotId`, source code and initial price guards.
- [x] Original failed IDs are pinned; changed catalogue pages cannot
      silently substitute another candidate; per-page progress shown.
- [x] NISTP high-numbered seven catalogue rows found independently via
      official exact-trade/lot search; same seven link census has no
      lot-specific href; *catalogue-only* limitation documented.
- [x] Fresh no-VPN NISTP 9/10 and CDTRF 10/10 sample observed; two CDTRF
      title-review cases explicitly recorded.
- [x] Review and integrate the #1105–#1114 stack through #1118 after CI and
      source-contract review; final merge SHA is `837f22a`. Deployment remains separate.
- [x] Preserve the stack through #1117 in integration PR #1118; correct CI
      typing failures; verify 10/10 CI checks at `831814f`; merge as `837f22a`.
- [ ] Resolve NISTP [#1116](https://github.com/Maximiliamos/torgi/issues/1116)
      status-filter leakage; two **clean** active-scope passes.
- [ ] Resolve or explicitly quarantine [#1115](https://github.com/Maximiliamos/torgi/issues/1115)
      missing high-number detail sections; do not claim per-lot price
      verification from catalogue rows.
- [ ] CDTRF review two diverging titles; representative >=30 current
      details, complete source-scoped acceptance plan, stable page evidence.
- [ ] Independent staging canary and restore-verified backup; P11 exact SHA,
      PostgreSQL/GEO/MapDataset/WEB reconciliation, scheduled runs.
- [ ] **Only then** amend source allowlists / production accepted states
      on documented owner approval. Never change these flags based on QA alone.
- [ ] Resume the next ETP source **CenterR**, then **Sistematorg**
      price completeness and separately **Торги России** incident;
      keep independent P1 workstreams and source-specific blockers.

## All 22 ETPs: latest evidenced source-stage status (updated 2026-11-06)

Subsequent browser observations for M-ETS/Alfalot/Sberbank-AST are recorded in
[the 06 November browser report](ETP_METS_ALFALOT_SBER_BROWSER_2026-11-06.md).
M-ETS exact SHA `d1241be5` completed two matching no-VPN read-only passes over
the selected seven-category/status-0-or-1 catalogue: 155 pages and 3,083
unique IDs per pass, identical ID and price/status/title record digests, with
three items on terminal page 155. Standalone land/agricultural categories
remain excluded, so complete provider inventory is not proved. Alfalot's
`stateFilter_GD` is confirmed as «прием заявки», while its
raw client paging request and property-only scope remain unproven. Sberbank
loaded unfiltered or privatization results, with the bankruptcy checkbox
unchecked; public client code caps displayed results at 10,000. These are
additional scope/pagination blockers, not new source acceptance.

Later no-VPN parser preflight at `9f75b567` observed live total 3,057 and
successfully parsed pages 1/2 (20 + 20, 40 unique) with next targets 2/3. The
one-item increase is live drift from the earlier browser snapshot, not an
error. Two agreeing upper/lower paginator blocks are now contract-checked.
The preflight intentionally stopped at page budget 2, so final page and two
full passes remain `NOT_TESTED`.

Full attempt `ddb1763b` advanced through page 152 with 3,040 unique IDs and no
duplicates, while the stable visible total stayed 3,059. Page 152 was full but
had no Next, so completeness is **FAIL** pending direct 152/153/154 tail proof;
pass 2 was not started. No archival or reconciliation is allowed.

Tail probe `3b951b88` proved distinct full pages 152/153/154 at newer total
3,082; page 154 had no Next although arithmetic requires page 155 with two
items. PR #1124 now permits reported-total continuation only after a full page
with missing Next, while retaining exact page/filter/ID checks. Direct 155/156
proof and a new complete run are still required.

Direct page 156 returned HTTP 308 after page 155 was fetched, but the original
probe aborted before retaining page-155 structure. Re-run the tolerant
read-only probe; redirect handling remains forbidden in the full scanner.

Repeat tail probe `1e3b9b91` proved terminal page 155 at total 3,083: three
cards, no Next, both active markers 155. Page 156 returned HTTP 308 to the same
filtered page 155. Terminal-page contract is now PASS for this snapshot;
the later exact-SHA full proof superseded this pending state.

Final run `d1241be5` completed two independent 155-page passes with 3,083
unique IDs each. ID digest `3c0cfe95...e2e01b` and catalogue-record digest
`cee582e5...61f6e1` match; page 155 had three items in both passes. Therefore
selected-filter pagination, terminal-page proof, unique IDs, catalogue prices
and the two selected catalogue statuses are `PASS`. `complete_source_inventory`,
active individual-detail validation, PostgreSQL persistence, reconciliation,
archival, GEO, map publication and scheduling remain `NOT_TESTED`/false.

PR #1124 merged to `main` as `dfd82647`. Exact-SHA Home deploy
[42258748126](https://github.com/Maximiliamos/torgi/actions/runs/42258748126),
post-merge reliability
[42258748412](https://github.com/Maximiliamos/torgi/actions/runs/42258748412),
REG.RU/public WEB smoke
[42258748246](https://github.com/Maximiliamos/torgi/actions/runs/42258748246),
and Cloudflare edge deploy
[42258748168](https://github.com/Maximiliamos/torgi/actions/runs/42258748168)
are `PASS`. Post-deploy trusted-Home M-ETS run
[42259466314](https://github.com/Maximiliamos/torgi/actions/runs/42259466314)
verified five pages, 100 distinct catalogue IDs and 10/10 limited details
with zero rejects. It was read-only: zero DB writes and no reconciliation,
archival, GEO or map publication.

For the other 20 sources the latest common live baseline is
[Home run 41950118761](https://github.com/Maximiliamos/torgi/actions/runs/41950118761),
artifact `etp-parser-stage-checklist`, inspected locally. The three later listed
workflow events were skipped and provide no new result. Old FAIL/BLOCKED entries
below mean **last observed result**, not a claim that the site is still broken now.
For all bounded samples, PASS applies only to observed rows. Counts are catalogue
candidates, not saved PostgreSQL lots. Source-specific newer NISTP/CDTRF evidence
is explicitly substituted in those two rows only.

| ETP | Catalogue and IDs | Pagination proof | Individual detail / price / status | Remaining blocker |
| --- | --- | --- | --- | --- |
| МЭТС `m-ets.ru` | PASS for selected scope at `d1241be5`: 3,083 unique IDs twice; deployed in `dfd82647`; post-deploy 100/100 IDs across 5 pages | 155 pages twice PASS; terminal page 155 has 3 cards; page 154 continuation derived from reported total | Catalogue price/status PASS across both walks; post-deploy limited details 10/10 PASS; active-detail completeness NOT_TESTED | Complete source scope still false: categories 11/40 omitted; no source PostgreSQL/reconciliation/archival/GEO/map/schedule acceptance |
| ЦДТ `cdtrf.ru` | PASS, 6,351 IDs per selected walk | 64 pages twice PASS, matching ID digest | Fresh 10/10 PASS for identity/initial price/status | Two title-review flags; >=30 fresh representative cards, full scope and downstream acceptance pending |
| НИСТП `nistp.ru` | PASS, 2,716 IDs per walk | 142 pages twice PASS, matching ID/record digests | Fresh 9/10; requested high section BLOCKED | 43 terminal statuses (#1116), seven catalogue-only high lots (#1115) |
| Альфалот `alfalot.ru` | PASS for 22 distinct IDs on active-filter pages 2/3; page 1 identity set not retained | Page 2 PASS; page 3 terminal PASS in browser; HTTP request contract NOT_TESTED | 2/2 property detail / price / `Идет прием заявок` status PASS | `stateFilter_GD` proves «прием заявки»; procedure types remain mixed and property-scope classification FAIL |
| Росэлторг `roseltorg.ru` | NOT_TESTED | NOT_TESTED | NOT_TESTED | Transport BLOCKED: ConnectionError |
| Сбербанк-АСТ `sberbank-ast.ru` | Bankruptcy catalogue NOT_TESTED; loaded cards are unfiltered/privatization | Filtered page 2 and last NOT_TESTED | Bankruptcy GoodsView detail / price / status NOT_TESTED | Bankruptcy checkbox remained unchecked; information landing is not a filtered catalogue |
| Фабрикант `fabrikant.ru` | PASS, 9 candidates | Page 2 and last NOT_TESTED | PASS / FAIL / FAIL | Missing individual prices and statuses |
| АРБбитЛот `arbbitlot.ru` | PASS, 40 candidates | Page 2 PASS; last NOT_TESTED | PASS / FAIL / PASS | Missing individual prices |
| Уральская ЭТП `etpu.ru` | PASS, 40 candidates | Page 2 PASS; last NOT_TESTED | PASS / FAIL / PASS | Missing individual prices; classification FAIL |
| Систематорг `sistematorg.com` | PASS, 16 candidates | Page 2 PASS; last NOT_TESTED | BLOCKED / FAIL / FAIL | Individual-lot isolation, prices and statuses |
| Центр реализации `centerr.ru` | Catalogue PASS; IDs FAIL, 21 candidates | Page 2 and last NOT_TESTED | NOT_TESTED | Duplicate/wrong IDs observed on page 2; #1093 code fix merged, live retest pending |
| Аукцион-центр `aukcioncenter.ru` | PASS, 30 candidates | Page 2 PASS; last NOT_TESTED | PASS / FAIL / FAIL | Prices, statuses and classification |
| Вердиктъ `vertrades.ru` | PASS, 40 candidates | Page 2 PASS; last NOT_TESTED | BLOCKED / FAIL / FAIL | Individual details, prices and statuses |
| RUSSIA OnLine `rus-on.ru` | PASS, 40 candidates | Page 2 PASS; last NOT_TESTED | PASS / FAIL / PASS | Missing individual prices |
| ЗаказРФ `zakazrf.ru` | PASS, 40 candidates | Page 2 PASS; last NOT_TESTED | PASS / FAIL / PASS | Missing individual prices; classification FAIL |
| Объединённая ЭТП `utpl.ru` | PASS, 40 candidates | Page 2 PASS; last NOT_TESTED | PASS / FAIL / PASS | Missing individual prices; classification FAIL |
| РТС-тендер `rts-tender.ru` | NOT_TESTED | NOT_TESTED | NOT_TESTED | Transport BLOCKED by explicit profile restriction |
| Профит `etp-profit.ru` | NOT_TESTED | NOT_TESTED | NOT_TESTED | Transport BLOCKED: TLS validation |
| Аукционы Сибири `ausib.ru` | NOT_TESTED | NOT_TESTED | NOT_TESTED | Transport BLOCKED: provider HTTP/access |
| uTender `utender.ru` | NOT_TESTED | NOT_TESTED | NOT_TESTED | Transport BLOCKED by explicit profile restriction |
| Электро-торги `electro-torgi.ru` | NOT_TESTED | NOT_TESTED | NOT_TESTED | Transport BLOCKED by explicit profile restriction |
| Lot-online `lot-online.ru` | PASS, 160 candidates | Page 2 PASS; last NOT_TESTED | FAIL / PASS / PASS | Diagnostic fetch_lot capability unsupported; working production importer is a separate path |

For all 22 rows, this evidence does not establish new source-scoped PostgreSQL
insert/update/deduplication, backup restore, GEO, MapDataset/S3/website publication,
or successful 09:00/21:00 MSK cycles: these acceptance stages remain NOT_TESTED.
Historical production data are not reset or reclassified by this checklist.
Torgi Russia is a separate source outside these 22 entries.

## Coverage of the 12 required acceptance stages

The current integrated machine schema still has 17 aggregate checks. Detailed
stage expansion exists in the separate open #1098 branch and is not included
in #1118. The following records that gap without claiming implementation:

| Required area | Current coverage / missing evidence |
| --- | --- |
| 1. DNS / HTTPS / HTTP / redirects | Aggregate transport exists; separate recorded DNS/TLS/redirect steps pending |
| 2. Correct catalogue / markup | Implemented; source-specific live contract required |
| 3. JavaScript / cookie / tutorial / filters | Cookie/tutorial check exists; separate JS and effective-filter evidence pending |
| 4. Procedure versus individual lot | Lot discovery exists; isolation is source-specific and incomplete for unaccepted sources |
| 5. Unique IDs / no duplicates | Implemented for observed pages; full DB uniqueness NOT_TESTED |
| 6. Every page / terminal / two passes | Source-specific full M-ETS/NISTP/CDTRF evidence above; general bounded probe cannot prove end |
| 7. Individual cards | Implemented for samples; full coverage NOT_TESTED |
| 8. Price / status / address / cadastre / area / dates | Aggregate price/status exists; dedicated field completeness checks pending integration |
| 9. Catalogue versus card | Source-specific QA exists for identity/price/status; all-field consistency remains incomplete |
| 10. PostgreSQL save / update / dedupe / restore | Acceptance protocol defined; source-specific staging/production proof NOT_TESTED |
| 11. GEO / dataset / S3 / actual website / links / filters | Exact-SHA platform deploy and public WEB smoke PASS for `dfd82647`; source-specific M-ETS import/GEO/map/filter E2E remains NOT_TESTED |
| 12. 09:00 / 21:00 MSK repeat cycles | Aggregate scheduler exists; independent evidence for both slots and consecutive cycles NOT_TESTED |

## Run on trusted Home ingestion worker

```powershell
docker exec bankrotai-home-ingestion-worker python -m bankrotai.services.etp_parser_checklist --all --pages 2 --detail-probes 1
docker exec bankrotai-home-ingestion-worker python -m bankrotai.services.etp_parser_checklist --source nistp.ru --pages 2
```

Scheduled Home read-only workflow: `ETP parser stage checklist (Home read-only)`.
Download its `etp-parser-stage-checklist` artifact for the exact job SHA
and read `etp-parser-stage-checklist.json`. Its other artifact file
preserves the source-by-source progress log. A successful workflow means
diagnostics ran and an artifact was retained; it **does not** mean 22
parsers were accepted or imported.

## Stages

`catalogue_url` → `transport` → `catalogue_markup` →
`lot_discovery` → `stable_lot_ids` → `pagination_next` →
`last_page_proven` → `individual_detail` → `detail_identity` →
`initial_or_current_price` → `auction_status` →
`property_classification` → `cookie_or_tutorial_modal` →
`production_import` → `geocoding` → `map_publication` →
`scheduler`.

A stage reports `PASS`, `FAIL`, `BLOCKED`, `NOT_TESTED`, or
`N/A`. `first_failure` identifies the earliest observed exception
category and page, where available. Provider URL query strings, HTML,
raw exception text, account identities and individual lot data are
not logged. Browser cookie/tutorial popups do not apply to HTTP-only
connectors; real browser adapters must assess them independently.

The single-page or two-page sample cannot establish:
- true terminal catalogue page or completeness without independent evidence;
- verified auction identity/price/status correctness for *all* listings;
- correctness of production database imports and map publication;
- freshness or correctness of automatic 09:00 / 21:00 Moscow schedules.

These remain `NOT_TESTED` until the full source-specific acceptance
workflow and downstream database/GEO/map validation pass. Never change
production allowlists based on this diagnostic alone.

## Torgi Russia

The full nationwide source deliberately requires a proven terminal page,
with `reconcile_missing=False` to avoid historical destructive archival.
The one-page FAST source retry is **not a full scan**: it must set
`require_source_end=False`, retain `max_batches=1`, and never archive.
A passing read-only source probe plus queued FAST task is not evidence
that the follow-on Celery sync completed. Inspect its durable source-run
result before declaring recovery.

## 2026-11-07 production run evidence (recovery in progress)

GitHub run `42336240166` / DB run `3fd5f3bf-fbf5-4463-b402-86c8a40d5243`
completed `failed`, not accepted. Torgi Russia traversed 452 pages and
persisted 6,780 normalized rows, then stopped fail-closed at region filter ID
36 page 2 because one of 24 upstream records did not satisfy the strict
catalogue identity/title contract. M-ETS stopped after 134 pages because the
reported total changed while the live catalogue was being traversed. CDTRF
reached its selected-scope terminal page (32 pages, 1,589 persisted) and NISTP
reached its selected-scope terminal page (144 pages, 815 persisted); both
remain deliberately non-reconciling, hence `complete_source_run=false` does
not authorize archival. Final post-processing failed on a single unbounded
wide `source_lots` expiry query, so GEO and new MapDataset publication were
not proved.

The delayed scheduled run `79b84f12-b68b-49fb-a600-79de6438e027` started at
09:54 MSK after the earlier lease released. It ran six sources because the
Torgi Russia circuit was open. M-ETS failed again after 60 pages; its bounded
retry `097bf5f9-9838-4bc6-a38b-5c660fdbde29` failed after 66 pages for the same
live-total drift. CDTRF (32 pages, 1,587 persisted) and NISTP (143 pages, 815
persisted) again reached their selected-scope paginator ends without missing-
lot reconciliation. The cycle is `PARTIAL`, not a successful 09:00 proof.

Recovery branch `codex/etp-seven-run-recovery-20261107` adds bounded PK-window
expiry post-processing, bounded live-catalogue drift handling for M-ETS while
retaining sequential/terminal/duplicate guards and no archival, canonical
decimal-string ID support plus safe rejection diagnostics for Torgi Russia,
and read-only reference-aware REG.RU immutable-object GC planning. These are
`IMPLEMENTED/LOCAL_TESTED`, not yet merged, deployed or production-accepted.
The current public map remains the last ready rollback-safe version; later
local MapDataset builds failed S3 promotion with `403 QuotaExceeded`.

## Safeguards

- Capture unique lot IDs and count in aggregates only.
- Do not defeat CAPTCHA, change TLS verification or access hidden APIs.
- Do not use a successful page-1 response as a production readiness claim.
- Never automatically import an unaccepted source.
- Separate retryable access failures from HTML schema failures.


## 2026-11-09 — Home read-only audit executed

Operator executed `scripts/run-readonly-postrun-audit-home.ps1` against the running Home worker image:

- running image: `bankrotai-home-api:66a91d8ef2a73ec83b80c70363b8406d6b2e1d64`;
- report: `D:\\BankrotAI\\etp-operator-logs\\audit-20261108-20261109-021857.json`;
- run status: `partial`;
- current map: `20261108T215500614188Z-r6-bundle-s3`;
- public REG.RU S3 manifest: **verified**;
- source-counter archive total: **1,383**;
- run-window archive rows exactly matched the source counters:
  - BidExpert: **1,332 / 1,332**;
  - GIS: **49 / 49**;
  - Lot-online: **2 / 2**;
  - all other selected sources: **0 / 0**.

This closes the previous uncertainty that the aggregate archive counters might not correspond to rows archived in the run time window. It does **not** by itself prove that every archive was semantically correct; reason-code/sample review remains the provenance gate before any source-scope narrowing, especially BidExpert `all -> realty`.

The audit also independently confirms that the published public S3 manifest exists for the current MapDataset. Run-specific GEO attribution for all 87 inserted source rows still remains a separate evidence question unless the JSON report contains the per-row GEO counts/samples.

Release gate update:
- CODE: YES
- TEST: re-run required on final integration head after importing remaining safe #1160 changes
- HOME READ-ONLY AUDIT: YES
- PUBLIC S3 MANIFEST: YES
- ARCHIVE WINDOW COUNTERS: YES
- ARCHIVE SEMANTIC CORRECTNESS: NOT FULLY PROVEN
- MERGED: NO
- DEPLOYED: NO


## ЕФРСБ — исправление качества 06.12.2026

Проверены сохранённые 1101 объектов, 475 координат и присутствие всех 475 объектов в опубликованной карте. Исправляются ложные признаки недвижимости в слове «издания», статусы Finished/BiddingFail/BiddingCanceled, адреса без явной метки, контроль неполных/изменяющихся страниц и общий бюджет запросов. Старые контрольные точки переигрываются идемпотентно; отсутствующие записи не архивируются. Полная production-приёмка заблокирована отказом доступа 451/403.

См. [проверки, ограничения и безопасное исправление сохранённых данных](FEDRESURS_RELIABILITY_2026-12-06.md).
