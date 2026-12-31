# GEO loss audit: same snapshot, no repair

The diagnostic is deliberately separate from GEO selection, P11 gates, the source parsers and map publication. It neither modifies the database nor calls providers. The capture uses a repeatable-read, read-only transaction with a 60-second statement timeout. Current map membership reuses the strict retained-dataset auditor; incomplete or malformed point tiles fail closed.

## Reproduce

On the trusted application environment, confirm the installed image's full Git SHA. Run the new module with that SHA (or stream this script into the exact deployed worker via stdin without changing its files). Redirect JSONL into a restricted, local, **non-repository** directory. The first line is the manifest; split remaining `type=row` lines into `snapshot.jsonl`. Preserve the bytes, set the manifest's `rows` and `snapshot_sha256` from this file, and save it as `manifest.json`. The optional `--include-sample` emits up to 72 same-transaction sample records separately, containing only explicit asset-scoped public addresses and cadastral identifiers; omit the option by default. Never commit either export, raw addresses or source documents. No provider requests are made.

    python -m bankrotai.services.geo_loss_audit --sha <verified-installed-sha> > capture.jsonl
    python -m bankrotai.services.geo_loss_audit --report <local-directory> > report.json

The offline report checks the snapshot hash/row count, publication and projection uniqueness, exact queue-count reconciliation and mutually exclusive reasons. It provides per-source counts, map/DB cross-tabulation, canonical IDs vs source publication counts, anonymized examples, network-wait age since last recorded failure (not time in queue) and earliest **stored future retry** per recognized recorded attempt provider, not a guarantee of execution or provider availability. Unknown/unclassified attempt codes remain visible without exposing raw error data.

## Frozen audit evidence

Capture 2026-12-31 16:05:28.338082 UTC, deployed SHA `efafa3ea6297ddede7461ceeb4700ee231212e3f`, published map `20261231T154216817354Z-r19`. Snapshot SHA256 `fe44cf60ffc6252aa623fa480883299dd113794f490a852b2250362bb5dceffb`; manifest SHA256 `46f0481efa58c5842df74df2d50cc1e563d007189d4d69abc94862d676e0aa3d`. Scope active, nonterminal, nonarchived source publications, excluding TBankrot/Fedresurs. No unpublished/paused source IDs or private sample material in this report.

- 56,965 active publications, 56,898 unique canonical asset IDs. Canonical grouping is not a proven count of individual properties within bundles.
- 36,631 publications both in current map membership and currently in DB with coordinates.
- 2,273 with DB coordinates but not current membership: 2,222 sale/property or source-identity eligibility rejections, 49 region bounds rejections, 2 duplicate projections.
- 18,061 without current coordinates and not on map. Zero with missing current coordinates but retained published membership.
- Current map all-source point count 37,099; 468 points outside captured scope or otherwise unreconciled, not assumed lost.

Same snapshot coarse view before diagnostic: 38,904 DB coords, 5,258 deferred no-match, 3,810 terminal, 6,267 deferred validation, 673 network wait, 1,980 no failure record, two resolved with no coordinates, 71 queued. More specific exclusive accounting after diagnostic (software measurement change, **zero** repairs or status changes):

| Reason | Count |
|---|---:|
| Mapped | 36,631 |
| DB point absent map, excluding two duplicate projections | 2,271 |
| Historical accepted snapshot present, current point missing | 2,500 |
| Validation rejection or terminal | 8,815 |
| Deferred no-match | 3,887 |
| Provider wait | 651 |
| Bundle-only input outside worker population | 931 |
| Duplicate projection (502 without GEO, two with GEO) | 504 |
| Missing input | 497 |
| Ambiguous | 207 |
| Source identity gate | 66 |
| Other retry wait | 5 |
| **Total** | **56,965** |

All 931 formerly unknown rows had multiple cadastral numbers (2+), no address, active nonduplicate projection, source identity proven, no failure and no worker pending/eligible status. The worker population requires the *singular* cadastral field or an address. A six-ID sample re-read found all 25 processed cadastral links already present in SourceLot.raw_data.cadastral_numbers despite empty singular source cadastral fields: 11 also appeared in descriptions without unambiguous per-asset attribution, 14 were raw-array-only. This is sample-limited evidence, not a population-wide role or object proof. The problem is the missing singular input, not missing all source cadastral evidence. This explains exclusion, not whether the bundle could safely receive a point. No queue predicate is changed here.

The historical snapshot group includes any latest stored snapshot, not independent proof of still-valid coordinates; 421 have latest high-confidence NSPD evidence. Do not restore those points without identity/region/receipt revalidation. No exact historic 1,252-ID cohort was provided. Provider waits also overlap historical groups as a secondary dimension.

Selected-scope P11: 16,114 pending, 673 network waits (651 primary reason and 22 historical missing point), 683 eligible due, 593 identity-eligible due. Of scoped network waits, last failure 323 under one hour and 350 between one and 24 hours. Earliest stored future retry for recorded NSPDMPS tooltips 16:09:07 UTC; forecast only. Official all-source P11 (reference only, includes excluded source counts): pending 21,992, network waits 676, eligible 6,143, runnable 593. The global 676/100 limit remains failed; no gate/count relaxation.

Five anonymized source-publication examples on the frozen snapshot, not raw addresses or cadastral numbers:

- Torgi Russia c96fd512e083: two cadastral numbers, no address, not eligible.
- Torgi Russia 7e9966988282: address, network wait, currently due.
- AukcionCenter d757c368c618: single cadastre, queued due, identity gate excludes it.
- Torgi Russia 6d90258bf689: historic accepted point, no current point, deferred no-match.
- Torgi Russia e8de7cb52138: current DB point absent map, GEO resolved; needs map eligibility evidence, not another geocoder.

No old map causation assertion: current DB evidence may differ from state during map construction. No external provider requests, truth benchmark, live data mutation, scheduler adjustment or catalogue crawl performed. The independently coordinated local sample is 60 distinct publications across 15 sources, 25 explicit asset-address strings and 36 source cadastral inputs, not independent provider ground truth.
