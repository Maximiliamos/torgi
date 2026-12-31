# Native trade-form normalization

The stored SourceLot.auction_type is a native observed label, not a canonical
enum. Do not rewrite it: the exact receipt and original value are evidence.
The same trade_form_payload drives the procedure API, reliability audit,
and auction review queue; the normalized enum is derived deterministically.
Explicit generic AUCTION is not AUCTION_OPEN or AUCTION_CLOSED. Price direction,
submission and participation are independent and remain null when unspecified.
Unqualified "auction", "SALE", Bankruptcy, arrest, generic procurement labels,
and unproved or conflicting receipts remain unknown/review.

Read-only production replay on 2026-12-31 around 19:23 UTC, same transaction and
same active source publications excluding tbankrot.ru/fedresurs.ru:
33,619 review required before; 6,696 after; 26,923 recovered, zero previously
verified rows downgraded. No persistence or actual deployment was performed.
The underlying exact native receipts already existed; no evidence invented.

| Source | Recovered |
|---|---:|
| GIS Torgi | 9,114 |
| BidExpert | 7,240 |
| Torgi Russia | 5,142 |
| M-ETS | 2,210 |
| Roseltorg | 2,108 |
| Lot-online | 659 |
| NISTP | 335 |
| Sistematorg | 73 |
| AUSIB | 42 |

Five exact canary identities (original source receipt retained):
bidexpert:1166237 AUCTION; torgi-russia:7387934 PUBLIC_OFFER;
235760-1 (M-ETS) PUBLIC_OFFER; torgi_gov:21000035250000000120_1 AUCTION;
roseltorg.ru:22000054790000000745-1 AUCTION.

After release, check exact worker/web revision; read the five existing
SourceLot rows through trade_form_payload and the procedure API (verified true,
correct kind, original unchanged, unknown axes null); verify the normal
background trade_form_snapshot is fresh and active_trade_form_counts matches
the current database cohort. Recompute same row counts, do not use stale
cached summary or claim a fixed number if active scope changed. No DB update
or forced review completion is needed; the existing review queue tests the
same derived verified flag. No source/queue settings, time limits, or
providers are changed. Remaining 6,696 need exact source evidence or other
explicit native form labels; do not infer from dates.
