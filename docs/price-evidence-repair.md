# Price evidence repair (2026-12-31)

Read-only production comparison in a single SQLite-compatible SQLAlchemy
query over active native publications, excluding TBankrot and Fedresurs.
The published-map and sales-quality counters are different populations:
37,031 map points, 5,872 with absent initial price; 9,743 active map-eligible
publications missing initial price. Neither number equals the publication
field audit, which checks both prices and excludes source-proven absence.

Exact publication-fields population: 10,821 missing both positive prices.
Before 600 unresolved (400 BidExpert unavailable, 150 Sistematorg
identity, 27 AukcionCenter review, 5 AukcionCenter parser, 13 Fabrikant
review, 4 BidExpert lost, 1 RAD). The other 10,221 had resolved reasons
(4,748 zero, 4,081 notice, 1,392 excluded). Candidate replay on the same
read-only rows: 599 unresolved, precisely one change:
lot-online:1784344 reason review -> price_not_announced, prices both None.
The exact source-specific native receipt confirms no announced price.
Do not manufacture a price or mark date completeness by this rule.

Four actual BidExpert lost examples, 1164919, 1152234, 1154925, 1168894:
exact native receipts state positive initial price but neither stored
price has a value. Retained receipt and audit history do not contain
an independently verified numeric amount. Catalogue display amounts of
30,075,000 and 1 on two IDs are not evidence of initial price. A fresh
exact card check can recover a true amount if the existing exact-card
facts writer accepts the evidence. No live request made: a fresh
worker inspection detected active ingestion and we stopped before robots.

The scheduler previously skipped fully dated publications during its
recent check window even if an exact receipt indicated a lost price.
The narrow repair admits the proven lost-price case only after the
existing one-hour cooldown, without changing budgets, source or circuit
guards, or retrying a confirmed zero. Tests cover the continued cooldown
and resolved receipt.

Production canary after approval: deploy this exact revision, query
publication_fields reasons on the same five source identities, verify RAD
prices remain None, and verify the real current field-quality count.
When the coordinator confirms ordinary stock source/global/active-worker
gates and robots/pacing, read only the four BidExpert native card IDs.
Record the exact initial price and verify identity and sale eligibility
through the existing exact-card writer. If a normal authorized bounded
cycle applies those facts, verify source and projection agree on positive
initial price with exact-source digest, no other prices or coordinates
changed. Unavailable, identity-unverified or contradictory rows remain
unresolved. No production row was written during this investigation.
