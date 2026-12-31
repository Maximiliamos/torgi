# NSPDMPS tooltips: protocol failure and access-policy triage

Observed on Home, 31 Dec 2026 around 19:17 UTC, read-only. The currently
deployed diagnostic instrumentation reported 101 real tooltips HTTP 200
protocol failures in the preceding five hours; every one had a JSON top-level
string. None of those lines exposed the response body or address. A string
is not evidence of a valid result: it might be nested JSON, ordinary error
text, an HTML-like interstitial, or another unsupported format. No original
response body or independent source truth was retained. Do not accept a string,
unwrap it as a result or turn it into an empty match without contract proof.

The exact saved failure rows mentioning nspdmps_tooltips showed:

| Last operational reason | network_wait | due |
|---|---:|---:|
| circuit_open | 942 | 866 |
| provider_protocol | 77 | 64 |
| dns_error | 3 | 3 |
| total | 1022 | 933 |

There were 68 historical resolved rows, not 68 newly recovered coordinates.
The 942 circuit-open entries are held lot attempts, not 942 HTTP requests;
existing diagnostics cannot split local cooldown or provider/global gate.
No request was issued by the tooltips diagnostic during this investigation.
The existing circuit closed at one observation after five consecutive
provider_protocol failures; its state changed independently during normal
workers. We did not reset it.

## Access-policy blocker

The ordinary public origin and robots.txt returned HTTP 200 from Home.
Robots allowed /api/tooltips for python-requests and supplied no explicit
crawl-delay or rate; that is not a grant to automate non-public interfaces.
The public [user agreement](https://nspdmps.su/agreement) was retrieved
normally following one DNS-only failure. Section 6 requires written permission
for forms of extraction/use not contemplated by that agreement. It is not
established that either tooltips or nspdCadNumData is an authorized automation
interface. The same agreement applies to the host; an HTTP 200 or closed
breaker does not establish permission. Therefore no external API probe, no
response reinterpretation, no guard reset and no actual GEO recovery claim.

Propose a separately approved operator-managed policy hold for both external
NSPDMPS endpoints until specific written permission and permitted request
scope/rate/format are established. Distinguish policy hold from operational
circuit or legitimate no-match; do not repeatedly treat it as a failed network
probe or mark the lot geocoded. No new policy gate/config activation in this
PR. If only one endpoint is explicitly authorized, separate its hold and keep
the other held. Do not move the traffic to another host, alter UA or bypass
a restriction.

## Narrow diagnostic and acceptance plan

Existing fail-closed path is retained: a string records provider_protocol
and cannot supply coordinates, no-match, or provider success. The new
diagnostic distinguishes a bounded nested JSON list with known field shape
from empty/unknown list, object, invalid JSON, HTML-like or ordinary text and
oversize. It logs only fixed enum labels; no body, query, coordinates, raw
response or exception text. Parsing is bounded to 131072 characters,
handles recursion failure, and never accepts nested data.

Genuine recovery: continue normal, authorized local Photon exact address
and exact NSPD cadastral paths, without weakening existing precision,
identity, region and geometry requirements. For the original held set,
freeze exact publication IDs and inputs privately and separate address-only
from exact cadastral candidates and ambiguous identities. Review operator
permission and permitted rate before a single normal NSPDMPS canary.
With both relevant gates closed, no other work active, permitted documented
response format established, use an exact public object with independently
confirmed identity and no personal address; record sanitized HTTP/status,
response receipt SHA, verified identity and coordinate evidence. A 403,
429, verification page or unsupported response stops; a success does not
automatically authorize bulk retries. If a format change is actually
proved, test its exact schema and keep ambiguous/no match separate.

Then compare the same originally held cohort before/after:
provider attempts vs no-HTTP circuit/policy holds, 200 string failures by
fixed diagnostic shape, validated same-object results with actual persisted
GEO snapshot/current coordinates, unresolved/other-provider outcomes,
network_wait due/cooling and P11 fresh-canary evidence. Do not reduce
network_wait just by relabelling failures or claim new coordinates from
unit-test mocks. No provider traffic, DB writes, queue/state/threshold change
or deployment was performed by this PR.
