# GIS nested native pagination evidence

The catalogue client accepted a nested content envelope (for example
`data.content` with `data.page`) but extracted pagination metadata
only from the outer envelope. Raw count and pagination evidence could
therefore be lost before the connector's unique-ID count check. A
short page could also terminate early despite a nested native
`totalPages` indicating further pages.

The client now follows the same recognized content envelope as lot
extraction, retaining native page position and count proof. Conflicting
explicit fields in wrappers fail closed; irrelevant sibling envelopes
are ignored. The existing category-specific count and boundary gates
continue to determine completeness; normalized eligible IDs are not
substituted for native IDs.

## Reproduction (same synthetic API inputs, no live traffic)

- One raw ID, nested `totalElements: 2`, native terminal: before, no
  advertised count reached the connector; after, terminal count mismatch.
- Short first page with nested `totalPages: 2`: before, page number
  absent and generic count arithmetic ended the walk; after, next page
  is requested.
- Outer/native duplicate metadata disagreement for count (2 vs 3),
  position (0 vs 1) or terminal vote (true vs false): before, no error;
  after, rejected with the exact contradictory field.
- Two nested batch pages, two native IDs: terminal only when advertised
  total=2; if total=3, count mismatch; empty selected category preserved.
- Unselected sibling envelope is ignored.

These regressions use the real scraper and connector entry points with
mocked JSON requests. Five new regressions failed on unmodified main;
all pass after this fix.

## Historical evidence limit

The separately retained 31 Dec local read-only GIS journal had 607
batches (1,825 native page receipts): 1,642 more, 176 unknown without
count-proof issue, five unknown with it, two terminal. No missing
receipt claim follows. The export does not retain the original response
wrapper or numeric native page totals, so these observations cannot
identify which live receipts used the nested form. Do not claim this
fix resolves historical overlaps or closes the catalogue. It does not
alter provider traffic limits, reconciliation eligibility, archives,
production rows, queues or readiness gates.
