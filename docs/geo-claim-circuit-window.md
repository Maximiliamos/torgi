# Selection-bound GEO circuit wait recheck

Read-only production audit at 2026-12-31 21:38 UTC, release aa6f958:
10 normal batches since 20:25:46, 511 processed, 0 coordinates, 500 unique
lot IDs. 10 lots repeated (maximum three occurrences); 7 no-coordinate then
circuit-open, 3 approximate-point controls repeated. The 437 circuit-open
outcomes were distinct IDs, not repeated blocked attempts. 46 lot-level
provider protocol outcomes corresponded to 45 actual sanitized HTTP warnings
(HTTP200 string, 42 HTML-like and 3 non-JSON text); lot count and HTTP events
are not interchangeable. Existing bounded deferral reported 1,406 skips
across these batches. A skip is not a recovered or completed point.

The actual current failure records for the 437 all had circuit-only proof,
the same stored GEO input hash, only nspdmps_tooltips blocked, and preserved
network_wait status; at the time of the read the provider's deadline had
expired, so the due time was legitimate. The data shows real provider
reopening and re-closing, not 437 repeated identical requests. Prior batch
pre-selection failure generations are not retained, so this trace does not
prove exactly how many submissions resulted from the gap below.

Reproduced independent scheduler defect: four due exact circuit-only lots,
two-row preflight window and one healthy fresh lot. The initial preflight
defers the first two, but global ranking selects the third unchanged blocked
lot and submits it. With this patch, only actually selected network-lane IDs
are rechecked using the same exact-generation proof and conditional update,
outside the selection transaction. The third is deferred, healthy fresh work
proceeds, and the fourth remains available to the next bounded normal batch.
No unbounded scans, no provider requests added, no thresholds changed.
A changed hash, changed generation, unknown or reopened alternate provider
remains eligible. Region/identity/pause safeguards and provider-level gates
are unchanged. Explicit targeted or historical replays remain unchanged.
No points or completion are fabricated; network_wait count remains visible.
