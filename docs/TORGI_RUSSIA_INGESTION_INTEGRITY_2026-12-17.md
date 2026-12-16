# Torgi Russia ingestion integrity

## Containment and scope

- The GIS Torgi, Lot-online, BidExpert and T-Bankrot core specs and concrete
  connectors do not reconcile missing lots. This also applies to the scoped
  regional specs. A missing pagination marker or a short page is not evidence
  of absence. Ordinary ingestion and explicit verified terminal statuses are
  not disabled. No existing counters or archived rows are mass-updated.
- Torgi Russia already ran as non-reconciling; its connector now rejects a
  reconciling spec as well. Its production first page requires the named
  catalogue and metadata, not adjacent widget records. Unrecognised rows
  reach quarantine; exact positive string IDs are accepted. Reported page
  identity, regional total drift, repeated IDs and cumulative count at the
  end of a region are checked. Retries of incomplete regions never prove a
  nationwide inventory.
- Timeline extraction separates public offers from auction clocks, never
  converts a date-only token into a midnight deadline, and preserves and
  flags contradictory visible labels. Older stored unconfirmed timestamps
  are not projected as current facts after an exact conflict.
- Property address extraction keeps a separately labelled property address
  but not contact/inspection clauses. Cadastral shape is validated for
  structured lists; multi-object lots keep the list without choosing the
  first ID as primary. If the exact address and single cadastre both
  identify different subjects, the card is quarantined rather than writing
  either that composite or an unverified catalogue replacement. This is
  not a substitute for official cadastral/address verification.
- Detailed parser v8 is applied when cards are next due under the existing
  detail freshness limits. Version 7 remains temporarily cache-compatible;
  no immediate full detail refetch or database repair is requested.

## Retained evidence (not a new production run)

- [P16 Home read-only baseline, 15 December 2026](https://github.com/Maximiliamos/torgi/actions/runs/49596639119/job/152728346672),
  commit `3acf1e73d984a3042f361e707a097c64d448bc66`, observed at approximately
  17:02 UTC. On the Torgi Russia portion of the published map: 16,498 lots;
  15,207 have complete applicable timing, 1,291 unresolved (1,153 without
  exact receipt, 17 error, 104 empty, 17 partial). Visible field gaps overlap:
  1,188 application starts, 1,221 deadlines, 2,451 auction timestamps.
  Of the latter, 1,189 public offers have no separate auction clock by design.
- [Postdeploy date queue, 15 December](https://github.com/Maximiliamos/torgi/actions/runs/49596639103/job/152728346172)
  said `already_submitted`. It does not certify a fresh repair or its results.
- [Historical source GEO backlog, 10 November 2026](https://github.com/Maximiliamos/torgi/actions/runs/42924253597/job/130206551372)
  included 21,805 unarchived rows with unresolved GEO for this source. Of
  those, 19,540 lacked a stored address and 4,050 lacked a stored cadastral
  number. The cohorts overlap, and the counts are not current or counts of
  incorrect values. The December evidence does not contain an independently
  verified count of bad source addresses or bad cadastral numbers.

## Read-only operator follow-through

From the authorized Home environment with the branch code and a read-only DB
connection:

    PYTHONPATH=src python scripts/torgi-russia-runs-readonly.py --runs 3

The report uses current rows whose last-seen pointer still identifies each
completed source run, so older rows refreshed again will not be counted and
current field fixes can affect its output. It reports aggregate gap, shape,
identity and mismatch signals, not personal data or provider requests.
Manually validate a bounded mismatch cohort against the exact provider card
and official registries before any historical corrections. Verify a full
bounded canary, not just the first/last page, before deployment. Do not reset
circuits, promote a new map dataset, or re-enable missing-lot reconciliation
until section-level coverage has independent positive evidence. Do not carry
legacy missing counters forward as previously proven absences.
