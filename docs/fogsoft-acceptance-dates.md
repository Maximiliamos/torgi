# ZakazRF and uTender — acceptance catalogue dates

Evidence: browser-saved public catalogues dated 2026-12-23, not live server
acceptance. On ZakazRF the filter `purchaseStatusID=7` returns one lot, and
its exact grid has no paginator (one row, 11 columns). This is not a failed
empty catalogue. On uTender the native public form uses `btnSearch` /
`scPurchaseAllSearch`; its paginator shows pages 1–10, not ten confirmed
responses. It uses "Приём заявок" rather than "Прием заявок".

Replay: ZakazRF 1 unique lot, 1 deadline, 1 auction clock, no application
start in catalogue. uTender first page 20 unique lots, 20 deadlines, 12
separate auction clocks, 8 public offers without a separate auction clock.
Application start is not a listing column. It must come from the individual
card, not the auction date or the first public-offer period. A date-only or
missing label cannot become 00:00. Conflicting exact listing/card dates
remain unverified, not silently replaced.

Neither site is allowed to archive unseen lots from the acceptance-only
filter. The green "Приём заявок: пройден" sales-panel label requires a
persisted completed walk under the new scoped evidence contract, not just
a success status or a single nonempty response. It is not a full-provider
snapshot or proof all dates are present.

uTender is now a registered opt-in/read-only pilot connector, NOT added to
the scheduled cohort. Its observed official public pages use HTTP, not a
verified TLS transport. Requests are restricted to the exact native host,
paths, public controls and lot IDs; no login values, redirects, or TLS
downgrade on ZakazRF. Cloud requests returned 503 (ZakazRF and uTender HTTPS)
or incomplete response bodies (uTender HTTP), so do not mark production
green or turn on automatic ingestion until trusted Home evidence.

From the review checkout in a trusted environment with the installed package:

```sh
python scripts/verify_fogsoft_acceptance.py zakazrf.ru --max-pages 20 --detail-limit 10
python scripts/verify_fogsoft_acceptance.py utender.ru --max-pages 20 --detail-limit 200
```

Read-only bounded query; it never creates lots, touches Redis, or publishes
the map. Review terminal evidence, unique counts, all applicable date
counts, source conflicts and detail failures. The result is a probe, not
an ingestion completion receipt. If there are more than 200 entries,
increase within the explicit bound and confirm all details. Enable uTender
only after successful trusted transport/UI contract and controlled ingestion
canary; do not remove unrelated source pauses or archival safeguards.
