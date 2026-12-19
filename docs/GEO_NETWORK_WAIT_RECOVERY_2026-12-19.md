# GEO network waits after the 19 December repeat scan

## What production confirms

The Home deploy on `b1ad202` observed 3,904 active `network_wait` rows, with
operator pause active and the aggregated external circuit closed at the health
snapshot. P11 confirmed that 3,904 was above its threshold of 100. Recent batches
recorded genuine NSPD lookup timeouts and circuit skips; an earlier provider
failure does not prove that the Home network is currently down. A successful DNS
or TLS probe is not evidence that a cadastral API query recovered.

- [Home deploy read-only evidence](https://github.com/Maximiliamos/torgi/actions/runs/50456103925/job/155684901523)
- [P11 acceptance](https://github.com/Maximiliamos/torgi/actions/jobs/155685709385)

The operator pause is not cleared by the patch. A historical P7 replay is a
different queue and does not prove a drain of active network waits.

## Code defects and fixes

- The scheduled selection ranked fresh and CFO lots before due retries,
  including when all provider cooldowns had expired. An uninterrupted supply of
  fresh lots could keep old waits unselected. Reserve up to 10% of each scheduled
  batch (minimum one slot, maximum 50) for due waits, oldest failure first. Empty
  slots remain available to ordinary work. The bounded lane still honors pause,
  map-publication deferral, retry timestamps, provider controls, and source proofs.
- Earlier failed providers were ignored if a later fallback had also failed.
  A newer available success from any specific recorded failed provider can now
  advance that wait's retry time. If another worker changes the failure or its
  retry timestamp during the health read, that generation is not advanced.
- Long operational errors used to be cut mid-JSON at 2,000 characters, hiding
  both the provider and operational backoff counter. Save compact, valid
  diagnostics; legacy invalid strings still qualify for normal due retries.
- Keep `network_wait` unchanged as the total for P11. Expose due versus
  cooling-down counts and scheduled batch retry selection/mapping separately.
  The change does not mark a wait resolved until valid coordinates are saved,
  or otherwise reclassify provider outages as permanent misses.

## Demonstrated and still pending

In a disposable run of the scheduled Celery entry point, three waits started as
two due and one cooling down. Ten lots were mapped, including the oldest due
wait; one due and one cooling-down wait remained. An unchanged baseline skipped
the oldest due wait. Sources and providers were mocked in this regression, not
queried on Home.

After separate approval to deploy and resume, compare due/cooling-down counts,
retry selection/mapping, and actual lookup failures across ordinary batches.
Leave provider rate limits in place and stop the trial if operational failures
rise. No provider, production row, or map dataset was changed by this patch.
