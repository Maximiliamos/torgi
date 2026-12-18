# Read-only review of overdue active auction cards

Run on a test DB or authorized read-only Home session:

```sh
python scripts/plan_stale_status_reviews.py --source torgi-russia.ru --scan-limit 250 --limit 50
```

Pass `--after NEXT_AFTER` from the previous response until it returns null.
Omit `--source` to scan all exact individual source rows. The scan has a
fixed page size (maximum 1,000), no network requests, and a PostgreSQL
REPEATABLE READ / READ ONLY transaction with a 5-second statement timeout
(or a SQLite query-only guard). It contains identifiers and status/clock
evidence only, not report texts or user information.

A locally stored deadline or auction clock at least 24 hours in the past
prioritizes the check, not an archive decision. If both fields exist the
latest governs priority; the queue does not invent an auction for sales
whose only applicable clock is the application deadline. Missing clocks
stay in the separate existing date-repair lane. The existing refresh
worker keeps doing the bounded, rate-limited provider fetch; no additional
scheduler, worker, configuration or automatic run is introduced.

A 12-hour status receipt binds the exact source, publication, projection,
source URL, time and outcome. Operational access refusal (including 403),
schema/identity failure, empty detail and unknown status are distinct and
cannot retire a lot. The map detail API supplies `status_verification` to qualify stale or
blocked status observations without replacing the stored status. Only a fresh exact terminal observation can reach the
existing locked closure transaction. For ГИС Торги the receipt retains
the official code (e.g. `CANCELED` or `SUCCEED`); for «Торгов России» a
scoped detail identity and explicit status are required. A standalone
`expired` value is not proof. No closure from an elapsed date, absent
catalogue entry, shared CAD, republished lot ID or arbitrary procedure
history. The preview has no apply or deployment option.
