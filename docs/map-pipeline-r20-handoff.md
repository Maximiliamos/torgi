# r21 map pipeline handoff

The verified building-only marker and exact parking-unit address rejection changed
public map payloads and membership. Both old and new datasets were formerly
labelled `r19`. A valid older database-API dataset could remain current through a
code deployment because only the S3 delivery branch checked revision and layout.

`r21` identifies the installed public semantics, including reversible review holds. The prior r20 handoff candidate and r19 are stale; this deployment handoff is not a database schema migration.
Home deployment checks the installed pipeline and the one ready, published
current dataset in **both** database API and S3 delivery modes. Installed delivery
mode and, for S3, layout must match the protected configured values. A revision mismatch
produces one normal dirty notification unless a generation or build is already
pending. Subsequent polling is read-only and bounded by the existing 15-minute
publication window. The minute watchdog retains the existing quiet/cadence
windows, exact fingerprint, build lock, upstream-work fence, regional/source
coverage thresholds, and immutable promotion checks. Deployment does not run
or enqueue an independent build. A blocked or rejected build preserves the old
working dataset and reports code installed/map publication pending rather than
claiming the new pipeline is current. P11 also independently rejects an older
revision in DB mode, even if old tiles happen to match the current member count.
S3 manifest verification remains mandatory only when S3 delivery is configured.

No special transition certificate or coverage waiver is added. Existing data,
previous datasets, snapshots and retry state are not changed by the revision
notification. If an existing source/region coverage guard rejects the new
candidate, investigate the actual rejection before attempting any later release.
