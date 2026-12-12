# AUSIB individual real-estate publication contract

The public catalogue links to procedures; their general pages load numbered
lots through `changeLotsPage(trade, page, lotNumber)`. The site's own
`/etp/scripts/viewLots.js` declares `/etp/trade/inner-view-lots.html` and its
parameters. General pages alone do not contain the individual price/cadastre.

The connector now follows that declared public loader. It binds the requested
trade to the general-page callback, each lot to its `lotNumberN` table and
numbered heading, and each price/status/cadastre to that same table. A missing
or mismatched number, ambiguous labelled field, missing paginator, unknown next
page, repeated page or repeated lot fails the source run. HTTP refusals and
existing source pauses/circuits remain enforced. No authentication bypass is used.

Application start/deadline and auction bidding start come from exact labelled
procedure fields under the explicitly declared Moscow clock. Result-announcement
time is a separate field. Date-only values never acquire an invented midnight.
Public offers retain their application period without a fabricated auction clock;
their own interval table supplies prices with explicit +03:00 boundaries for the
shared UTC pricing/expiry jobs. A missing or malformed offer schedule fails closed.

Four public procedure responses were saved outside the repository and replayed:

| Procedure | Observed result |
| --- | --- |
| 104722095 | Land lot 1: initial price 333000; applications 11 Dec 2026 10:00 to 26 Jan 2027 10:00; bidding 26 Jan 10:00 Moscow |
| 104722631 | Property lot 1: initial price 850000; applications 14 Dec 2026 10:00 to 27 Jan 2027 10:00; bidding 29 Jan 10:00 Moscow |
| 104722165 | Vehicle public offer: five own price periods; no separate auction clock; excluded by the ordinary property-only writer |
| 104723063 | Ten independently numbered equipment lots (2–11), distinct prices and scheduled status; excluded by the ordinary property-only writer |

The source joins the existing scheduled property ingestion with a bounded 2000
catalogue-page budget (the observed catalogue advertised 1177). Actual paginator
exhaustion remains mandatory. Reaching a budget is not success. Inventory-wide
completeness and missing-lot reconciliation remain disabled. A completed full
production run, resulting dates/GEO and map membership are still required before
claiming the owner's all-source goal is complete. These examples prove parser
contracts, not full production catalogue coverage.

The first live connector-page test also exposed anonymous session initialization:
the public catalogue returned HTTP 302, supplied a cookie and named the identical
HTTPS URL as its destination. An unchanged requests.Session then received HTTP
200 at that same URL. The adapter now repeats that public GET at most once using
only the server-issued cookie. Other paths/hosts, HTTP downgrades, changed queries,
login destinations, repeated redirects and HTTP 401/403/429 still fail. No cookie
is computed, no user agent is disguised and no authentication step is attempted.
Recovery checks parse an actual catalogue rather than using a cookie-less HEAD;
an HTTP 200 interstitial cannot certify source health or individual lot details.
