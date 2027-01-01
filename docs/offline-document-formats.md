# Offline document format gate and GEO evidence

Based on the existing version-bound interpreter (#1665, in main dcc0aa52).
Compatible with independent private storage #1672: no storage, intake or
authorization surface is changed; scope/lot/version/hash checks still occur
before decoding. Existing GIS attachment fetcher is unchanged.

Formats: exact MIME + magic, UTF-8 text, DOCX body paragraphs, worksheet XLSX
one visible worksheet with explicit A/B label/value rows, PDF at most 12
unencrypted pages. Legacy DOC and unsupported/unknown ZIPs return review.
DOCX and XLSX use bounded ZIP/XML reads, no external relationships/links,
macros, formulas, entity declarations, path traversal or embedded execution.
Archives have 512 entries, 4 MiB per member, 16 MiB expanded and ratio limits.
Text limited to 500k chars and 20k rows. Complex/ambiguous document shapes
(Word revisions, headers/footers, multiple XLSX sheets or cells of unexpected
shape) remain review, not silently partial evidence.

PDF native parsing: fixed local poppler tool invocations using prlimit,
timeout, CPU/memory/file-size bounds and temporary directory, no shell or
remote OCR. Page count and encryption are checked first. A PDF with one or
more text-sparse pages cannot supply evidence; a single scanned page may be
rendered to max 1800 pixels and tried with local Tesseract, always review-only.
Unavailable/failing OCR is explicit review. OCR text is not persisted or emitted.

inspect_version preserves structural field locations (text line, PDF
page/line, DOCX body paragraph, XLSX sheet/cell range). It uses existing exact
lot-header and explicit role rules. Multiple distinct cadastral numbers
require review, even if one is explicitly labelled; competing addresses and
existing field conflicts also remain review. No coordinate construction from
document text. CLI continues to report only findings/status/location/digests,
not values, URLs or raw text.

Synthetic fixtures: actual ZIP bytes for DOCX and XLSX, UTF-8 text, generated
real PDF conditional on bounded Linux local tools, mocked PDF tool
boundary/scan/OCR failure. Windows local run: 36 passed, 1 skipped (Linux PDF
tools not available). No actual retained production document: shared snapshot
baseline is 0 documents and versions; no independent production scan. No real
GEO or new coordinates claimed. Keep document_review_paused and current intake
authorization unchanged. First real canary remains separately authorized,
exact source/lot/version/hash with native role proof; compare only read-only
findings and independently confirmed native object identity.
