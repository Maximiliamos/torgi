# Typed native auction route recovery

Scope: Centerr, Arbbitlot and ETPU only. Their connector contracts use distinct
native routes /public/auctions/lots/view/<id>/, /public/contests/lots/view/<id>/
and /public/public-offers/lots/view/<id>/. Centerr derives the exact typed ID
in centerr_contract._identity_from_url and maps sale_type through
interval_timing.sale_form; Arbbitlot validates expected external ID/detail
route and maps that same sale_type; ETPU validates its typed route and maps
auctions to auction (contests/public-offers separately).

Require exact source/individual ID, canonical HTTPS host/path with positive
integer ID, equality to all source/detail/requested URLs and stored lot URL,
identity flags, successful detail enrichment, same current successful
identity-bound receipt and exact source_lot_id, no stale/error/review latest
receipt or conflicting native fields. Require the specific generic native
label. No unknown orthogonal participation, submission or direction is added.
No DB mutation; existing derived procedure API, review lane and bounded
reliability audit use the same evidence helper.

Same snapshot read-only production audit, 613 active publications in three
sources; old and candidate in one REPEATABLE READ transaction:

| Source | Active | Old review | Candidate review | Recovered |
|---|---:|---:|---:|---:|
| Centerr | 199 | 159 | 19 | 140 |
| Arbbitlot | 241 | 138 | 127 | 11 |
| ETPU | 173 | 105 | 2 | 103 |

Total 402 -> 148 unverified, 254 recovered, zero regressions in direct
same-ID comparison. Not deployed; measure actual counts after installation.
No global extrapolation or omitted rows. Control exact IDs:
centerr.ru:auctions-1172084, arbbitlot.ru:auctions-46372,
etpu.ru:auctions-143426. Recheck same route and flags, verify true AUCTION
through production API and fresh normal snapshot after release. No call to
external source, no policy change.
