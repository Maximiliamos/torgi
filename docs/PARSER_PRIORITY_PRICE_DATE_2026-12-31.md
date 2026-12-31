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
