# Map exclusion diagnostics

The map audit used to collapse property/sale and geographic identity evidence into
one opaque cause. The existing production gate now shares a reason function
with the read-only map dataset diff. It has the same decision order and never
restores points or changes eligibility. A negative source sale flag is a
persisted exclusion decision, not independent proof that the underlying lot is
still a rental/non-property. A geographic identity rejection is not a provider
failure. Source exclusion reason and exact native card must be reconciled
before any production repair.

## Evidence: exact frozen cohort, with current evidence reread

The original 2026-12-31 16:05 UTC snapshot (SHA256
`fe44cf60ffc6252aa623fa480883299dd113794f490a852b2250362bb5dceffb`) contains
2,273 distinct processed projections with current DB coordinates absent
from the published map (2,222 coarse rejection, 49 region bounds, 2 duplicate).
The same exact IDs were reread in one read-only database transaction on
2026-12-31, around 17:45 UTC. No provider/network request was made.
Original installed SHA `efafa3ea6297ddede7461ceeb4700ee231212e3f` and candidate
reason helper evaluated against each identical returned row:

| Previous boolean | Candidate boolean | Count |
|---|---|---:|
| Rejected | Rejected | 2,222 |
| Eligible | Eligible | 51 |
| Any changed result | | 0 |

The 51 are eligible only for the property/identity check: their prior
region/duplicate exclusions are not removed.

| Diagnostic split of the 2,222 | Count |
|---|---:|
| Persisted source sale exclusion flag | 2,137 |
| GEO identity proof not available | 57 |
| Sale contract filter rejected | 26 |
| BidExpert lease offer | 1 |
| Not property by existing filter | 1 |

Five anonymized examples, SHA256 of local processed ID truncated (not raw card
identity): BidExpert 00ef52261003, Torgi Russia 897f61d9c394 and Roseltorg
8a2e472a2d65 — persisted exclusion flag; Sistematorg 9ca950c910ec —
source identity unavailable; GIS Torgi c912fe010477 — sale filter rejected.
The first class includes 1,772 BidExpert, 205 Torgi Russia and 76 Roseltorg.
The 57 identity cases comprise 53 Sistematorg and four AukcionCenter.
There are 49 Lot-online region mismatches in the original cohort.

No raw source-card evidence proving a false exclusion was captured by that
snapshot. Do not clear any flag or invent individual-lot identities from those
counts. Verify exact first-party sale/individual asset and region evidence first.
This reread establishes candidate/old parity on the same current rows, not a
historical claim about the earlier map build or repaired objects.
