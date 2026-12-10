# Quality KPI: applicability, completeness and value validation

Date: 2026-12-11
Owner: Agent 5 — Data Quality
Policy version: 2026-12-11.1

## Scope

This policy applies to the current, non-archived, non-duplicate lot population whose auction status is not in the configured ended-status set. The service is read-only and streams selected scalar columns in batches; it does not materialize complete ProcessedLot ORM objects or write to the database.

## Field applicability

Each lot/field pair is classified as one of:

- Present: an applicable field has at least one valid value.
- Applicable Missing: the field is required but has no value.
- Not Applicable: the field is explicitly not required for a known asset category.
- Unknown Applicability: the category/evidence is insufficient; it is not silently treated as Not Applicable.
- Invalid: values exist but no valid value is available for the field.

Address and cadastral number applicability follows the category values emitted by the existing asset classifiers:

- Property: apartment, living, commercial_room, commercial_building, commercial_building_with_land, house, land, parking, real_estate, unfinished.
- Movable assets/rights: car, vehicle, transport, equipment, receivable, receivables (and explicit movable aliases).
- other, complex, commodity and unrecognized categories remain unknown unless property_type supplies positive property evidence.
- A non-empty property_type that conflicts with a movable/right category results in unknown applicability.

Price, status, region and source URL remain applicable to all current lots. ProcessedLot does not carry a canonical procedure type. SourceLot has an auction_type field, but there is no validated mapping from its values to a no-price procedure; the KPI therefore does not invent a price exemption.

## Formula

Per-field completeness:

\`Present / Applicable Fields × 100%\`

Overall completeness is calculated across applicable field/lot pairs. Not Applicable and Unknown Applicability are reported separately and excluded from the denominator. A zero denominator returns null, not 0%.

Per-field defect_percent counts applicable missing fields and invalid-only fields. A partially invalid alternative is reported separately: when one alternative is valid, the field remains Present and is not counted as a field-level defect.

## Validation rules

- Address: empty is missing; known placeholder values, URL/domain-only strings and values without letters (for example, "Адрес не указан", "-", "unknown", "123", "www.example.com") are invalid. Other non-empty source text is retained as present; the KPI does not invent a strict postal-address grammar.
- Cadastral number: uses the application's existing CADASTRAL_RE contract. Both the scalar cadastral_number and the cadastral_numbers list are considered. Duplicate values are deduplicated before validation.
- Price: start_price and current_price are alternatives. A lot has a valid price if at least one value is finite and greater than zero. If one value is invalid but the other is valid, the field remains Present; the invalid raw value is counted in invalid_values and the lot is counted as partial_invalid. If all supplied values are invalid, the field is Invalid. If both are absent, it is Applicable Missing. Zero and negative values are invalid.
- Status: empty is missing; values in the configured ended-status set plus active, scheduled and paused are valid; other non-empty values, including unknown, are invalid.
- Region: empty is missing; non-empty values must resolve through the canonical normalize_region_code directory.
- URL: at least one of lot_url/source_url must be an absolute HTTP(S) URL with a syntactically valid host/port. Invalid alternative URLs are counted in invalid_values; the field is Invalid only if no valid URL remains, otherwise it is Present with partial_invalid.

## Counts and compatibility

New field summaries expose:
- applicable_fields, present, applicable_missing, not_applicable, unknown_applicability;
- invalid (lot-fields with no valid value), invalid_values (raw invalid values), partial_invalid;
- completeness_percent and defect_percent.

The totals object exposes the same aggregate counts and both percentages. The top-level response exposes completeness_percent and defect_percent.

Legacy API counters and percentages remain available with their original per-lot meaning and population denominator. The new applicability-aware metrics are additive; old consumers are not forced to reinterpret legacy percentages.

## Safety and limitations

- Read-only calculation; no migration, backfill or production mutation.
- Selected columns are streamed in batches of 1,000 rows to bound Python memory use.
- Category policy follows the repository's existing classifier outputs; ambiguous categories remain unknown.
- Price exemptions are not inferred without an explicit procedure-type contract.
- A future policy change requires tests and a policy-version bump.

## Verification

Regression coverage includes every emitted property category, movable/right categories, unknown and conflicting categories, zero denominator, address/cadastre/status/region/URL validation, cadastral list fallback, all requested start/current price combinations, partial invalid alternatives and legacy API compatibility.
