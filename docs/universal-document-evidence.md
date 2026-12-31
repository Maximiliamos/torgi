# Universal offline document evidence, first phase

Production read-only snapshot 2026-12-31 at approximately 19:22 UTC counted
**0 LotDocument and 0 LotDocumentVersion**. A bounded inventory of technical
public-auction sample directories found three office files, but no established
exact source lot + immutable document version binding. They were not opened,
copied or exposed. There is therefore **no real retained authorized version
for a replay**; no production field recovery can be claimed.

Existing `record_document_version` supplies immutable per-document digests and
version IDs. Existing GIS attachment decoder handles bounded DOCX, PDF, DOC
and OCR (Linux toolchain). The new service uses this decoder without touching
the live attachment downloader. There is no new network call, external model,
schedule, persistent storage or automatic database field update.

## Integration contract

A future authorized source-specific collector must preserve the exact native
attachment linkage from its individual lot, then call the existing writer with
`document_kind=notice` or `auction_notice` and version metadata containing
`scope=lot`, `source_external_id` and string `native_lot_number`. The matching
native lot number must also be retained in the SourceLot raw_card metadata
(`lotNumber` or `lot_number`). Do not derive the binding from a filename,
procedure URL, shared notice, or an inferred lot number. The consumer refuses
inactive, excluded-source, mismatched, superseded, oversize, digest-invalid,
unknown-scope, ambiguous-lot and OCR inputs. Exact price currency and explicit
clock timezone are mandatory. Deposit, organizer address, unrelated text,
malformed values and contradictions do not become usable field evidence.
PDF extraction is bounded to the existing decoder's page limit and therefore
even a candidate is not full-document completeness evidence. The current
scope deliberately supports explicit standalone field labels, not arbitrary
legal prose, scanned/OCR documents, spreadsheets or unverified contracts.
Address and cadastral candidate values are in-memory only: the CLI emits
statuses and digests, never full text, URL, address or field value.

## Bounded production canary

1. After access and native attachment policy are confirmed and user authorizes a
   bounded collection, choose one exact public auction notice for an active
   source outside TBankrot/EFРСБ, record authoritative current version and bytes
   through the existing writer, preserve the documented lot-binding metadata.
   Do not process private participation/identity documents.
2. Operator supplies the locally retained file, exact native ID, SourceLot and
   version IDs. Run in the deployed worker's usual environment (PostgreSQL
   transaction read-only):
   `python -m bankrotai.services.document_evidence_cli --source-id ID --version-id ID --source-system SOURCE --external-id NATIVE --local-file PATH`.
3. Compare independent native card evidence with candidate labels; count
   candidate, corroborated and review. Re-read unchanged DB dates/prices/GEO
   and current version; verify no write took place. This launch is not an
   approval to fill fields. Any application needs a separate evidence-backed
   reconciliation decision and test.
4. Synthetic SQLite test exercises the actual version writer and service:
   seven independently labelled fields become review candidates, stored price
   and auction date remain NULL; a later version invalidates the earlier one.
   Tests also cover duplicate/mismatched lot headers, invalid dates, missing
   currency/timezone, conflicting stored price, mismatched document binding,
   malformed digest/scope and OCR rejection.
