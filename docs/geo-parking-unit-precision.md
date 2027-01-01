# Individual parking-space precision guard

An actual ordinary worker outcome reported a high-confidence address point for
a parking-space sale whose original exact detail included a numbered premise.
The returned address identified the building only; neither an exact parking
cadastral identity nor a retained native unit geometry was available. The
current stock street/house check deliberately verifies building identity, not
the individual space. This must not be counted as an exact parking-space
coordinate.

The new predicate is narrow: only a primary singular parking-space title in
both the linked source detail and projection, both classified as parking or
generic real estate, an exactly matching verified detail identity, and no
explicit additional property or conflicting cadastral number. A whole garage,
a mixed package, a different or unverified source identity, or a non-address
provider remains on its existing policy path. A native cadastral candidate is
not proven by this guard; it continues through existing validation.

The final GEO write guard uses the same predicate for cached and live address
observations. It reports `parking_exact_unit_unverified`; no new snapshot or
coordinate is saved as a successful result. The existing-map input query binds
the same current source facts and point provider so a new build refuses such
a point and the eligibility audit can diagnose it. Active sale counts remain
unchanged; the sale-quality GEO gap and validation counters include the
unconfirmed address observation. Physical DB coordinates, original failure
history, user decisions and old dataset contents are not rewritten.
The separate read-only loss audit explicitly reports this case even if the
previous published dataset still serves the point.

No production action is authorized by this patch. Existing publication shrink,
retention, GEO access and revision gates stay in force; old map datasets are
not edited. Any later reviewed remediation of the current projection must
compare the exact native source and current snapshot in a bounded transaction.
Address-only building visualization, if wanted, needs its own explicit
precision/rendering contract rather than a fake exact parking point.

The parking identity marker uses native JSON Boolean type checks in both
SQLite and PostgreSQL; strings, numbers and malformed literals do not become
a true detail receipt or raise a Boolean cast error. Direct viewport queries
apply the same parking predicate before the item limit is finalized and
subtract rejected markers from exact mapped statistics. The direct detail
remains readable with null coordinates and the explicit diagnostic reason.
This keeps old immutable tiles explainable without editing them.
