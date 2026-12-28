# Electro-Torgi public browser policy (disabled; no live proof)

The scoped provider requirements supplied to the project are **not themselves
verified authorization**. The source remains statically blocked. Do not activate
the transport or certify catalogue completion before reviewing the original
provider permission and website rules. No source requests or production state
were changed in developing this patch.

## Guarded policy

- Browser-only. The ordinary HTTP adapter, raw evidence capture and generic
  catalogue HTTP preview cannot be used to sidestep the browser restrictions.
  Diagnostic catalogue probe uses the same browser transport. No login,
  credential/cookie replay, untrusted target, stealth, proxy or challenge solving.
  Chromium Fetch intercepts each actual request before I/O, including redirects
  that Playwright page.route alone does not intercept.
- The project's operator-confirmed public contact is required in configuration.
  Chromium sends an explicit crawler product and contact, not a human UA.
- Each context first requests the exact same-origin /robots.txt using the same
  quota/lease. Only a clear text/plain policy is accepted. Unrecognized syntax,
  unsupported rate directives, unclear data or disallowed URL stop collection.
  Disallow takes precedence conservatively even where a less restrictive
  implementation might permit an Allow exception.
- Every document attempt (including robots and failed requests) is reserved
  before I/O, serially: at least ten seconds after completion, at most 30 in
  a rolling hour and 200 in a rolling 24-hour window. The existing Redis
  token coordinates workers; the durable database owner, attempt timestamps
  and refusal hold persist independently of Redis restarts. On a 403, 429 or
  browser-verification response the current attempt stops. After at least 15 minutes
  and any longer Retry-After, the original approval timestamp remains valid.
  Other access refusals and authentication errors still stop automatic reads.
- The data migration creates the ledger without overwriting existing state and
  applies a 24-hour startup quarantine because historical traffic cannot be
  reconstructed safely. Missing/corrupt state or an ambiguous unresolved request
  owner fails closed; do not delete, reset or backdate quota evidence. Database
  restore from an earlier snapshot requires operator reconciliation and a full
  no-traffic rolling window before further use.
- Static blocked profile, existing DB provider hold and pause/circuit gates
  remain authoritative. No optional setting can certify source completeness.

## Remaining work before activation

An observed catalogue page containing 15 procedures and 20 individual lots
requires at least 37 documents (robots + listing + procedures + individual
lots). The 30-request rolling-hour cap and 300-second context cannot complete
that indivisible page. The adapter rejects oversized pages before detail
requests, returns no partial page or terminal evidence, and does not mark the
source green. A separate durable resumable proof ledger is required, with
catalogue snapshot identity, each verified procedure and individual identity,
source-date consistency across resumed windows and revalidation when the
catalogue changes. Do not archive/reconcile from a partial inventory.
The current title/description normalization can also carry arbitrary source
text: review a strict field allowlist and personal-data exclusion before
introducing a new checkpoint or production ingestion. This patch writes only
request accounting metadata, not content, raw DOM or lot records.

Mock tests exercise the actual browser/probe transport and isolated durable
SQLite/Redis test state. They prove guards, not access to the provider.
