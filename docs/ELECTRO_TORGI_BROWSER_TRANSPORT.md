# Электро-торги: штатный SSR browser transport (disabled by default)

This opt-in transport is **not** an anti-bot workaround. The captured active
catalogue and procedure/individual cards are server-rendered HTML (SSR).
Chromium renders that DOM without JavaScript; JS-only content is deliberately
unsupported. Normal browser verification, CAPTCHA and access refusals stop the
collector; it never completes or bypasses them.

## Before enabling

1. Obtain explicit authorization from the operator of Electro-Torgi for the
   intended public automated access. A user viewing a web page is not
   authorization for bulk collection. The current Home worker returned
   HTTP429 browser verification. No positive live browser observation exists.
2. Keep the existing source access gates, including manual pause, circuit and
   provider access holds. The existing profile remains `blocked` in this PR.
   Its release is a separate reviewed decision after access and source
   capability proof. These environment variables **cannot override** it.
3. For an authorized release only, opt in with `ELECTRO_TORGI_TRANSPORT=browser`
   and `ELECTRO_TORGI_BROWSER_ACCESS_APPROVED_AT=<UTC ISO-8601 timestamp>`.
   Record the timestamp only once provider authorization has actually been
   received; absent, malformed or future timestamps refuse browser transport.
   Default transport remains HTTP. No silent HTTP fallback when browser
   capability is unavailable.
4. Existing Python requirements include Playwright; the existing Dockerfile
   already installs Chromium. No deployment/install changes are made here.
   If a selected environment lacks Playwright or its Chromium runtime,
   the adapter reports the missing/unavailable capability. Do not install
   or alter the deployed environment without the operator's release approval.

## What happens

The registered adapter uses the same exact catalogue → procedure → individual
parsers, identities, status/date/price checks and native terminal evidence.
Each page/fetch opens a fresh ordinary headless Chromium context with JS disabled,
service workers blocked and downloads disabled. Only the single exact initial
top-level GET is allowed; redirects, extra document and resource requests are
aborted. Initial HTTP 401/403/429/451 or browser verification content stops the
session; no retry or fallback. A 200 interstitial is not data. No user login,
cookie extraction/replay, UA override, stealth, proxy or challenge solving.

Per process only one Electro browser context is allowed. At least two seconds
between top-level requests, at most 128 navigations and a 300-second context
budget, with per-navigation timeout up to 25 seconds. The usual scheduler
source lease and dynamic source guard still apply (also checked before each
navigation); the Electro-specific shared Redis request protection below
coordinates all three transport entry points as well.
Unknown or contradictory detail aborts the page. All browser resources are
closed when that page/fetch returns, even on failure.

Offline mocked Chromium tests exercise the actual registered adapter with the
redacted operator fixtures: next page, terminal pager, exact individual ID,
explicit clocks/price, and refusal without data parsing/retries or HTTP fallback.
These tests do not prove live access. A separate verified source-wide
complete pass and authorization are prerequisites to healthy status or any
production rollout; this change adds neither write nor archive privileges.

### Shared Electro request protection

The HTTP catalogue probe, HTTP adapter and browser reader share one
Redis-backed per-request token with bounded TTL, start spacing and refusal
cooldown; they do not retry an access refusal or fall back to another transport.
Redis keys use the configured BankrotAI Redis connection and a source-specific
namespace. Durable DB provider holds remain authoritative across Redis
restarts. The read-only probe checks its scoped recovery gate before and after
coordination and does not persist observations by itself; the existing
recorded-probe/ingestion outcome paths store sanitized explicit-verification
evidence. The normal profile remains blocked. Ordinary 429 responses retain
Retry-After and a cooldown; genuine verification documents on 200 or 429
require renewed provider authorization. Missing DB/Redis access defers requests
without interpreting the refusal as fresh provider downtime. This protects a
permitted collector but does not demonstrate that the provider grants access.
The default 2 second minimum gap and 300 second browser context budget are
unchanged, not a claim about provider-authorized rate. A stricter shared gap
can be set with ELECTRO_TORGI_MIN_GAP_SECONDS (2 to 30 seconds; invalid values
fail closed). If the provider requires an even longer gap or a page exceeds
the bounded context time, stop without partial page success; review the
contract and budget before enabling collection.
