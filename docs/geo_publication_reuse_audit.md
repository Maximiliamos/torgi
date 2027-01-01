# Cross-publication GEO reuse audit

The existing nspd_reuse stock path uses recent exact query cache entries, not
arbitrary saved coordinates belonging to a different publication. Same KN,
same region and an unflagged current donor are screening predicates only.

The read-only audit consumes the externally SHA-verified consolidated GEO
snapshot (schema v2 or compact v3) from one repeatable-read transaction. Run:

    python scripts/audit_publication_reuse.py <local-snapshot.jsonl> --expected-sha256 <digest>

The audit screens the priority cross-source subset, requires native exact
single-asset roles in both publications, verified source identity, no region
or point-group conflict, active donor and fresh current input/snapshot binding,
provider exact cadastral contour and a matching fresh stock cache observation.
A different current point or cache geometry is rejected. Apartment or premise
building-level points aren't exact object geometry. Stored registry proof
pointers/hashes are not an independent legal boundary certification.

The output identifies candidates for independent final validation of the
normal stock replay path; it never chooses a donor, writes a point, schedules
a task, or changes map eligibility. No population-wide correctness conclusion
is appropriate from candidate counts. Source role, geometry and input
freshness should be reverified immediately before any separately authorized
production replay.


## Future verified donor handoff (plan only)

The normalized stock cache is not a retained native primary NSPD response.
Never turn the former into a synthetic receipt. A future donor needs the
actual response bytes or an authorized immutable artifact with matching SHA,
exact primary URL and query, timestamp no older than 24 hours, independently
matched native feature and current exact source/parcel role. The donor's
current snapshot must bind that SHA, URL and observation timestamp. Historical
normalization alone does not establish CRS or the role of an apparent contour.

`plan_native_parcel_handoff` is a pure receipt-binding gate for the independent
review, not an alternate save route. It returns a fingerprint of the exact
target/source/donor/snapshot/cache identities and response proof, no point,
raw body, or write authorization. Subsequent work must use the independent
parcel validator (including authoritative CRS, polygon/multipolygon and
interior-point validation), exact source-specific singleton asset scope
(not merely one KN in text), and identical normalized geometry/point digest
under a shared normalization contract. Run stock cache validation and the
final save guard for the target; reject if either disagrees. Recheck current
source identities, input hashes, snapshot/cache conflicts and receipt under
the existing lock inside the authorized stock persistence path. The trusted
cache replay remains the only normal write route, not direct coordinate SQL.
If the payload CRS cannot be verified or the independent geometry digest
cannot be compared under the same contract, stop.

The audit and planner do not acquire leases, make provider requests, increment
cache hits or alter the scheduler. No new provider source or fallback is enabled.