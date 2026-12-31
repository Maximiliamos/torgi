# P0 price/date diagnostic checkpoint, 2026-12-31

Base: `459b32ba`; input: the user's 17:17 MSK fields-lots audit.

| Source | Price review | Date review | Evidence boundary |
|---|---:|---:|---|
| BidExpert | 404 | 104 | 400 price + 104 date cards unavailable; 4 contradictory price observations. Do not mark as resolved. |
| SistemaTorg | 150 | 79 | Every flagged external ID is a legacy procedure ID without an individual lot number. |
| AukcionCenter | 32 | 33 | Every flagged external ID is a legacy procedure ID without an individual lot number. 5 price/6 date rows have parser errors, 27 each need primary documents. |
| Fabrikant | 13 | 0 | Exact compound IDs; source detail evidence still needed. |

One bounded public inspection of `https://sistematorg.com/trade_view.php?trade_nid=32968` returned HTTP 200 and visible fields: lot number 1, initial price 10,994,000 RUB, auction clock 18.06.2024 10:00 Moscow; procedure and lot explicitly suspended. This is **not** proof that the archived/legacy procedure-level row corresponds to the individual property. A subsequent parse request failed DNS; no successful full-parser claim. TLS validation failed for AuctionCenter and Fabrikant robots requests; neither site was retrieved through an insecure alternative. No new BidExpert request: the supplied audit documents unavailable cards.

New offline diagnostic, only for owner-saved exact procedure HTML:

```sh
python -m bankrotai.services.etp_sistematorg_price_audit --legacy-external-id sistematorg.com:32968 --legacy-html card.html
```

It returns independently numbered candidates with prices, clocks, status and a hash of supplied bytes. The supplied HTML must be bound to its request independently; the hash is not a provider signature. No alias, archive, data update or completeness claim is authorized. A legacy row needs independent evidence of the historical individual asset and collision-safe reconciliation before mutation. Distinct duplicate labelled amounts in a lot section now fail closed in the parser.

No production writes, no crawl, no deployment.

`match_legacy_candidate` is a pure review proposal gate: requires historical source + exact URL + verified trade/number and complete historical section count, the same explicitly verified unique cadastral identifier and category in exactly one independently numbered current candidate, and no collision in the caller's complete exact-ID set. It rejects incomplete inventory, duplicate or conflicting identity, and shared cadastral numbers. Even positive results remain `alias_verified=false`; no stored evidence is implicitly trusted or changed.

## Exact read-only production cohort, 17:33 MSK

SQL REPEATABLE READ READ ONLY, exact source-to-projection match, 15-second statement timeout, no provider requests. All 150 SistemaTorg and 32 AukcionCenter price-review IDs were present, active, with missing price on at least one side (none had both sides priced). None had the raw trade ID, numbered lot, required identity flags, complete historical count or a cadastral proof. Stored source/projection cadastral values agree for 136 SistemaTorg and 21 AukcionCenter rows, but agreement is not independent evidence. **Safely matchable legacy rows using currently retained independent evidence: 0/150 and 0/32.**

Existing legacy zero-date inventory independently found 127 SistemaTorg and 33 AukcionCenter rows with zero source clocks; retained native identity 0 for each. 125 SistemaTorg old procedures have 144 scoped sibling rows (2 exact active primary), 14 AuctionCenter procedures have 44 scoped siblings (0 exact active primary). No same-procedure sibling is an alias or proof of closure. This date-inventory scope is not identical to the CSV price-review scope.

Next acceptance checkpoint: obtain exact individual source cards and independent historical asset/identity receipts or official documents; run candidate-only matching then recheck the full exact-ID inventory and collision constraints immediately before any proposed reconciliation. Keep blocked rows open, no unproven archival or false green.
