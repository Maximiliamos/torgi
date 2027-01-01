# Cross-publication GEO reuse audit

The existing nspd_reuse stock path uses recent exact query cache entries, not
arbitrary saved coordinates belonging to a different publication. Same KN,
same region and an unflagged current donor are screening predicates only.

The read-only audit consumes the externally SHA-verified consolidated GEO
snapshot (schema v2) from one repeatable-read transaction. Run:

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
