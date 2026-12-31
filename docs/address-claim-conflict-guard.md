# Production address-claim conflict guard

This follow-up to #1644 changes only conflicting, explicitly numbered street
claims in asset title/description (including exact "address of asset" label).
Candidate building suffix, locality, district and explicit unit identity are
checked before ranking. If two claims conflict, the ordinary address query
builder returns no candidates rather than falling back to either text claim
or its stored generic field. The stored-field preference helper itself still
preserves the input if no unambiguous evidence exists. Direct resolver supplemental candidates and address-only reserves also respect
the conflict guard. Cadastral identity and independent provider proofs are not changed.

Offline reproduction on the shared private 60-row sample at
2026-12-31 16:05:28 UTC (SHA256
4e661a8e3db5f919fae4e781adbec7301c4b18bae34b15b7b943d2ca5fe7255d):
25 present address inputs, 25 nonempty query sets before and after. The export
does not retain the paired role-confirmed title/description needed to identify
actual conflicting claims. The remaining sample rows have no input; no gain,
coordinate accuracy, or restored point count is claimed.

Five independent synthetic address pairs reproduce production behavior:
slash 12/1 vs corpus 12k1; building 7s2 vs corpus 7k2; suffix 12a vs 12;
apartment 2 vs 3; identical street/number in Tver vs Rzhev.
Before: 4/5 selected a text assertion, 5/5 generated a query. After:
0/5 selected either assertion, 0/5 generated queries; equivalent explicitly
numbered addresses still generate queries. No live provider calls or private
raw card data are needed. This is not a claim that those synthetic pairs are
actual source rows or that the current map was incorrect.

A relative-landmark input, parcel vs building identity, unknown/ambiguous
single-source labels and the unverified cohort in #1644 remain separate;
this patch makes no claim that address-based matches locate apartments,
plots, or mixed bundles. No database changes, provider/queue policy changes,
or promotion.
