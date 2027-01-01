# Verified RAD compound publication GEO guard

A read-only native card audit identified a historical RAD publication where the
current source and projection retain only one scalar cadastral identity, but the
identically bound native title and description explicitly describe a property
complex. The retained description contained 17 cadastral numbers; 16 distinct
building clauses were independently classified as primary assets. The remaining
stored scalar was not independently proven to represent the whole publication.

The ordinary scalar GEO validator could accept a plausible point for that
stored number, or a matching address point, even though a publication-level
point cannot represent the native multi-building complex. The fixture is
synthetic and contains no real source text, IDs, address or historical point.

The narrow guard in the existing GEO save path uses the SourceLot already
loaded for normal provenance. It requires an active exact RAD native product
binding, verified native detail, matching product URL, identical source and
projection title/description, matching stored cadastral fields and region,
explicit complex subject prefix, and at least two distinct independently
labelled building clauses. It uses the established native clause parser.
Neighbor/encumbrance/share roles, explicit exclusions even after the KN, ambiguous multi-number clauses and repeats
cannot prove several primary buildings. A detached explicit singular exclusion after a semicolon or newline excludes the immediately preceding uniquely identified object only; ambiguous detached scope cannot prove a compound publication. No category or number-count-only
heuristic is used. A mismatching or unavailable native detail does not establish
this particular proof.

The guard rejects only automatic singular coordinate persistence, before a
new GEO snapshot. It keeps native cadastral fields, history, source data,
previous current points and manual review unchanged. It marks the attempted
result as a validation mismatch and requests the normal GEO check. A successful fallback rejected by this exact final guard is a semantic validation failure even if an earlier provider was unavailable; genuine terminal network failures remain operational. The IK12 recovery report records the actual guard reason, not the earlier preliminary validation success. No queue,
provider, source scraping, map publication or migration setting is changed.

It does not recover coordinates. A real composite publication requires separate
independently verified object evidence, with a future publication-to-object
representation; neither one arbitrary asset nor a derived common centroid
can substitute. The current map guard remains unchanged.

An already published incorrect singular current point can still be displayed by the existing map projection. Independently audit exact current source identity and old/new map coverage before any separately authorized removal or replacement; this patch deliberately performs no such repair.
