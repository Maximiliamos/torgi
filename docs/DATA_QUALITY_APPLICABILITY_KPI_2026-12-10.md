# Quality KPI: applicability-aware completeness

Date: 2026-12-10
Owner: Agent 5 — Data Quality

## Problem

The previous current-quality calculation used the entire active, non-duplicate population as the denominator for every field. This penalized records when a field does not apply to the offered asset (for example, a cadastral number for a vehicle), and did not expose unknown applicability separately.

## Contract

Each field/lot pair is classified as one of:

- Present: applicable field with a valid non-empty value.
- Applicable Missing: field is required but has no value.
- Not Applicable: field is explicitly not required by the known asset category.
- Unknown Applicability: category/evidence is insufficient to decide; it is not silently treated as Not Applicable.
- Invalid: a value exists but violates the field's validity rule.

The per-field denominator is the number of applicable field/lot pairs. Completeness is:

`Present / Applicable Fields * 100`

A zero denominator returns `null`, not 0%.

## Current conservative policy

- Address and cadastral number are applicable to known real-estate categories.
- Address and cadastral number are not applicable to known movable-asset/right categories (vehicle, equipment, receivable).
- `other`, `complex`, `commodity`, empty and unrecognized categories have unknown applicability unless a non-empty `property_type` gives positive property evidence.
- A contradictory `property_type` on a movable/right category makes applicability unknown.
- Price, auction status, region and source URL remain applicable to all current lots. The current schema does not carry a verified procedure-level signal proving that a no-price procedure is expected, so excluding price automatically would be unsafe.
- Non-positive prices and `unknown` statuses are Invalid, not valid Present values.

This is deliberately fail-closed: it does not infer Not Applicable from missing data.

## API

The existing `/api/reliability/summary` payload keeps its legacy numeric fields and `percentages` for old clients. It additionally returns:

- `policy_version`
- `fields` with per-field applicable_fields, present, applicable_missing, not_applicable, unknown_applicability, invalid, completeness_percent and defect_percent
- `totals` across field/lot pairs
- `completeness_percent` overall
- `policy_description_ru`

The legacy percentages now represent the defect rate over applicable fields for each field. A zero denominator is null.

## Safety and limitations

- Read-only calculation; no database writes or backfill.
- No production records are changed.
- Category values are the existing ingestion category contract. Ambiguous category labels remain unknown rather than being guessed.
- A future change to the policy requires tests and a version bump.

## Verification

Regression tests cover property vs movable assets, unknown applicability, zero denominator and invalid price handling. CI evidence is linked from the pull request.
