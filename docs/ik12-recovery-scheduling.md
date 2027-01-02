# Isolated IK12 recovery lane
The periodic IK12 fallback does not consume ordinary GEO retry budgets. However,
without its own last-attempt state the same unchanged deferred NSPD miss could be
selected every five minutes. A refusal from an open circuit was counted as a
failed attempt even when no provider request occurred.

The recovery-only ledger uses the existing AppSetting table, without a migration,
under the existing distributed GEO lock. It contains one private internal key,
a bounded scan offset and at most 1024 digest-bound entries. It stores no native
ID, lot ID, KN, raw error, address, title, description, coordinates or provider
credentials. Expired entries can be replaced; unexpired entries cannot be evicted
to create more attempts. A short reservation is committed before a provider
call, so process failure cannot immediately repeat the same work. A malformed
ledger or unavailable database does not authorize a provider call.

An open circuit is a deferred scheduler job, not an attempted or failed lookup.
A race at the existing provider gate is likewise deferred. Real transport
failures retain their bounded category and back off from 30 minutes to six hours
for the exact input; semantic misses wait 24 hours. A genuine successful IK12
query can release a transport hold early; a TLS route probe cannot. Input or
source changes use a new digest. The bounded scan iterates beyond the previous
top-100 window, and does not replace existing points or ignore normal queued
retry windows. The recovery state never changes ordinary failure counters,
retry deadlines or provider settings. A validated success uses the existing
save guard, snapshot and failure resolution. The final fresh PostgreSQL transaction locks the current projection and normal failure row, rechecks eligibility and exact source/input before saving, and rechecks pause after acquiring those locks. No database lock is held across provider I/O. No source request is made by tests.

Task results and diagnostic aggregates distinguish deferred jobs and candidates
from actual processed, failed and recovered counts. This changes scheduling and
reporting, not the success threshold or map coverage. It cannot recover an object
while the provider itself remains unavailable.
