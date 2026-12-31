# GEO: defer exact-input retries while the failed provider is still blocked

## Evidence and limits

Read-only Home snapshot, 31 Dec 19:17 UTC: 613 current scoped network
waits (524 due/89 cooling), 530 runnable due, 90 identity blocked,
624 actionable. The separate global table has many out-of-scope rows;
do not confuse the two populations. Prior P11 52994659424 recorded 661
network waits and failed the map-publication-last-attempt check. This
change does not tune either gate. The new exact SHA P11 53023656820
was still pending at investigation time.

The exact read-only scoped failure snapshot at 19:21:16 UTC had 613
network-wait rows, of which 557 (481 due) had only circuit-open
operational attempts; all 557 blocked provider identities were
nspdmps_tooltips. Remaining attempts were explicit no_coordinates,
low_confidence or other definitive validation rejection. Examples of
the most frequent trace: 419 rows with two Photon no_coordinates,
one low_confidence, then tooltips circuit_open. The circuit-open
failure alone does not represent a network request, yet existing
operational retry counts incremented. Provider health at 19:20
showed no open shared circuits; stale historical circuit traces
cannot certify current unavailability or predict geocoding yield.

## Corrected behavior

- Carry a known circuit-reopen timestamp from the existing Redis gate
  and the existing local NSPD/NSPDMPS holds. This does not change the
  provider circuit, quota or rate policy.
- Only a circuit-open operational trace does not consume another
  operational retry; semantic rejection and real transport failure
  counters remain unchanged. A real mixed provider failure still
  follows the existing schedule. If previous healthy routes gave
  definitive rejection of the same input, repeat no earlier than the
  first blocked route can reopen (60-second floor; re-evaluation
  horizon bounded to 24 hours, never bypassing a provider gate).
- On scheduled ordinary batches only, examine a bounded oldest-first
  set of due waits carrying exact, complete pre-compaction circuit
  evidence and an unchanged input hash. Check each known provider once
  outside the DB transaction. Defer only if every recorded blocked
  provider still has explicit future shared-circuit proof; if even one
  reopened, leave due. Compare failure generation, message and current
  input/eligibility before changing next_retry_at. No reset of failure
  status, attempt counts, last_failed_at or map coordinates. Legacy
  traces without the new proof do not receive speculative deferral.
- Keep network_wait and P11 thresholds intact. Added batch counter
  network_circuit_deferred is distinct from resolver attempts and from
  geocoded results. Earlier provider success can still release waits.

## Deterministic before/after

For the same trace with two earlier operational failures, two
definitive semantic rejects and circuit deadlines 120s and 240s:
before, the operational count advanced to 3 and the generic retry was
300s; after, operational count stays 2, wait 120s, pending remains
network_wait. After the deadline, the next normal batch can resolve
the row. Another unrelated fresh lot succeeds during the hold. A
mixed actual read_timeout still advances the retry count; an input
change or a recovered provider invalidates deferral proof.

The 557 historical records above establish prevalence, **not** 557
successful coordinates or skips. No live provider requests, production
queue writes, configuration or data changes were made to test this
patch. For controlled deployment verification, compare fixed
publication IDs over two normal scheduled batches and hold-to-reopen:
record before/after network_wait total, due/cooling, deferred count,
provider request counters, actual validated new coordinates, and
unaffected healthy-provider work. Confirm pending total is not reduced
by a hold, and rerun P11 unchanged only after real prerequisites
recover. Do not mark production acceptance passed on deferral alone.
