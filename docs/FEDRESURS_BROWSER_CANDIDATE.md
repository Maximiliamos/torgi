# EFRSB browser adapter – offline/demo candidate only

**Status:** no production browser access, no source registry change, no scheduler
or source-pause mutation, no ingestion, no database writes. Production collection
is not yet certified. Browser fixture runner accepts only `127.0.0.1` and a
manifest of at most 30 exact resource URLs. This is deliberately not a substitute
for the current public JSON connector or a way around its access refusal.

## Existing evidence

- Current public connector `FedresursBiddingsConnector` documents the existing
  `/backend/biddings`, `/{guid}` and `/{guid}/lots` response schema. Existing tests
  model two distinct procedures and multiple native lot numbers, source price and
  application timestamps. These are existing contract tests, not a fresh UI capture.
- The official demo home links to the public catalogue
  `https://fedresurs-demo.interfax.ru/biddings`. The separate coordinator's normal
  browser inspection observed the real demo filter label «Только торги, в которых
  можно принять участие», «Загрузить еще», `.u-card-result__wrapper`,
  `.number-wrapper .number a.underlined[href^='/biddings/']`, and the synthetic demo
  card `806e5ce4-1538-4738-a84f-55166a4297ba`, «ДемоТорги-1». Two native
  `bidding-lot-card` components contain `.lot-item-header-name`,
  `.lot-item-status-name`, `.lot-item-classifiers-element`, `.lot-item-tradeobject`
  and `.info-item` name/value pairs, including «Начальная цена». The card has a
  same-GUID `/biddings/{guid}/lots` link. Procedure labels include «Прием заявок»,
  «Вид торгов», «Дата объявления результатов». These selectors were observed on
  **demo only**. Tests use minimized synthetic DOM with these selectors; synthetic
  prices/timestamps are not actual demo observations. No production HTML capture, exact live filter state, native count or full traversal is established.
- Separately at ~19:11 MSK 31.12.2026 the coordinator observed the ordinary public
  production listing `https://fedresurs.ru/biddings` title «Торги – Федресурс»,
  15 exact procedure links, active filter label and «Загрузить еще». One exact
  public card `e53ccbfb-3f62-427a-b496-6698d1940a00`, procedure `5614366-1`,
  title «5614366-1 – Федресурс», contains one visible `bidding-lot-card` /
  «Лот №1», status «Объявлены торги», «Вид торгов» Публичное предложение,
  «Прием заявок» and «Период торгов» `11.01.2027 11:00 — 08.02.2027 11:00`,
  «Начальная цена» `254160.00 ₽`, «Форма подачи заявок о цене» Открытая. Native
  individual DOM structure matches demo; no /lots link or total count observed.
  Two ordinary browser navigations, no rejection/challenge observed; not an
  automated crawl or permission. A minimized synthetic fixture uses exact field
  values and native selector shapes but replaces the asset description.

## What this change does

- `fedresurs_browser_demo.py`: strict demo-only rendered DOM parsing. Rejects
  mismatched procedure link, duplicate lot number or conflicting labelled values.
  Preserves GUID + independent lot number. Result date is not auction date;
  missing timestamps or prices remain absent; public offers are not assigned a
  made-up current price or period. A label is not proof that the active-only
  filter is selected, and absent «Загрузить еще» is not terminal proof.
- `fedresurs_browser_production.py`: offline real-production DOM candidate,
  based on the observed selectors. Corroborates exact listing GUID and displayed
  procedure number with exact card title; an optional native /lots link must
  match if present, but absence on one visible lot is allowed. Extracts the
  confirmed dates, price and status; preserves distinct native trade-period
  evidence without inventing auction date/current price/stage schedule. Closed
  filter URL and conflicting identity/fields reject. Active-filter label or
  requested query is not selected-state proof. No terminal count or green status.
  Uses isolated `fedresurs-browser-candidate` source identity.
- `fedresurs_browser_capture.py`: validates an explicit, sanitized, offline
  browser-response capture using the existing wire contract. Every response must
  be a successful GET XHR/Fetch attributed to the exact public UI document.
  Stable total, contiguous offsets, native per-page limit, all exact procedure
  GUIDs, all procedure cards and independent lot pages required; cap 10,000,
  duplicates, missing pages, redirected/refused/verification bodies reject.
  No direct provider GETs. Source identity is `fedresurs-browser-candidate`, not
  the production source; raw debtor/organizer/manager/case fields ignored. Caller
  must provide already sanitized property-only descriptions; arbitrary free
  text may contain personal data and is not ready for production publication.
  Candidate terminal proof is not live receipt; no `catalogue_walk_complete`,
  `complete_source_inventory` or archival permission is emitted. Demo similarly
  uses a separate source identity so records cannot be confused with production.
- `fedresurs_browser.py`: real Chromium fixture runner, clean context, no
  credentials/downloads/service workers, no stealth. CDP `Fetch.requestPaused`
  validates every hop (including redirects), serializes requests/responses and
  stops on HTTP refusal/verification before allowing the next request. Manifest
  accepts only explicit loopback URLs; direct backend navigation and external
  origins fail before browser launch. Actual Chromium tests exercise UI JS
  fetch, 403/429, redirect and verification on a local server. This fixture
  runner does not read production robots or claim a production request budget.

## Offline entry points

```powershell
python -m bankrotai.connectors.registry.fedresurs_browser --demo-listing saved-demo.html --demo-url https://fedresurs-demo.interfax.ru/biddings
python -m bankrotai.connectors.registry.fedresurs_browser --demo-card saved-demo-card.html --demo-url https://fedresurs-demo.interfax.ru/biddings/806e5ce4-1538-4738-a84f-55166a4297ba
python -m bankrotai.connectors.registry.fedresurs_browser --production-listing saved-listing.html --listing-url https://fedresurs.ru/biddings
python -m bankrotai.connectors.registry.fedresurs_browser --production-card saved-card.html --card-url https://fedresurs.ru/biddings/e53ccbfb-3f62-427a-b496-6698d1940a00 --listing-file saved-listing.html --listing-url https://fedresurs.ru/biddings
python -m bankrotai.connectors.registry.fedresurs_browser --capture sanitized-browser-capture.json
python -m bankrotai.connectors.registry.fedresurs_browser --fixture-manifest local-fixture-manifest.json
python -m pytest -q tests/test_fedresurs_browser.py tests/test_fedresurs_public.py tests/test_fedresurs_request_budget.py
```

All parsing commands consume saved files only. The last browser mode is
loopback only; manifest format `{"document":"http://127.0.0.1:PORT/biddings",
"resources":["http://127.0.0.1:PORT/data"]}`. The capture format is an array of
`{url,status,html,responses:[{url,status,method,resource_type,json}]}` records;
`tests/test_fedresurs_browser.py` contains a **synthetic** valid example. CLI
prints aggregate results only, not raw HTML, personal data or captured payloads.

## Required before an authorized production canary

1. Confirm official operator permission for automated **browser** access to
   open pages, exact allowed URLs/methods, identifiable contact, rate/volume and
   robots/site rules. A successful demo is not permission for production.
2. Obtain a sanitized real production rendered listing with selected active
   filter, continuation control and terminal count, one multi-lot card and one
   public offer with stage evidence. Record UI-triggered exact resource URLs,
   methods and types, no credentials, cookies or unrelated personal records.
   Compare DOM selectors, exact stable IDs, date/price labels and lot pagination
   to the demo/contract. No invented selectors or dates; if no machine-readable
   stage proof, leave stage fields unresolved. Capped national catalogue requires
   witnessed disjoint regional partitions before terminal proof.
3. Extend the loopback transport under separately reviewed production policy:
   explicit source-specific browser approval (not self-declared), existing
   `fedresurs_access.automatic_access_error` and `source_access_guard` before
   every request, checked current robots policy and exact allowed resource
   manifest; durable Redis single-flight lease across **all** Fedresurs callers,
   shared request slot, durable hourly/day quota, Retry-After cooldown and
   persisted provider refusal/verification with stop on 403/429/challenge. Do
   not automatically reset refusal or solve challenge; never enable by merely
   setting a timestamp. Refuse when Redis/DB/robots/manifest is unavailable.
4. Add tests using sanitized native fixture and authorized bounded canary. Review
   PII minimization (including free text and nested fields) and full-scope native
   proof, current backup and P11. Only then propose independent registry/worker
   integration and operator decision to lift the existing Fedresurs pause.
   Production date/price completeness and Reliability remain unverified until
   actual accepted source runs. No deployment or source reactivation in this PR.

## Disabled registry transport boundary

The regular source registry defaults to the existing public JSON connector.
An explicit environment value `FEDRESURS_TRANSPORT=browser_candidate` selects
the browser candidate instead, but deliberately refuses both live search and
single-lot fetch. It never starts a browser or falls back to JSON. Unknown
transport values fail closed. This is not the live browser activation setting.

`FedresursBrowserCandidateConnector.inspect_saved_dom` is a separate read-only
call for sanitized saved DOM captures. It enforces exact set equality between
observed native procedure links and supplied card URLs and returns candidate
lot identities with the existing ConnectorPage contract. The source identity
remains isolated from production and all completion/reconciliation flags are
false. A matching set is evidence for those observed cards only, not evidence
for a complete filtered catalogue or nested lot inventory.

Do not set the candidate mode in production. Before implementing a live
transport, obtain native selected-filter and terminal/pagination evidence,
approved resource/navigation scope, applicable rules and durable quota design.