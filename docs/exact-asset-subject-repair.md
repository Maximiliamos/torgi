# Primary asset subject and cadastral identity

The read-only audit of six current lots found five Torgi Russia medical devices
whose location belongs to the equipment, not the property being sold (external
IDs 7375112, 7375101, 7375100, 7375102 and 7375104). All five had been admitted
as real estate; one also had conflicting source region metadata. No coordinates
are appropriate for these sale objects. A narrow two-grammar primary title
predicate rejects them from current catalogue intake, legacy map eligibility,
recorded source exclusions and automatic coordinate persistence. Any competing
property evidence or cadastral identifier disables this new exclusion. Do not
repair the incorrect region on excluded equipment.

Sistematorg 68178:1 is a different case: an explicitly offered apartment with
one primary title cadastral identifier, 69:40:0400077:362. The retained exact
individual card and current lot agree, but both persisted cadastral fields and
region are missing. The current detail parser already extracts a number from
the title/description, so the historic loss is not attributable to a proven
current parser defect without a fresh source observation. The normal exact
source-detail repair now normalizes the narrowly evidenced title claim and
validates persisted source/current/canonical identity before filling the missing
field. It cannot overwrite points or conflicting identity; it requeues existing
normal GEO work. The automatic final-save guard rejects an unresolved primary
cadastral claim and address-only results for that claim. Building search alone
does not establish the identity of the apartment.

Fixtures retain only public object/address/cadastre wording, no original serial
numbers, person references, account or unit number. No network calls, data
changes, or automatic production recovery are performed by this change. A
future exact-source refresh must preview the stock repair and then obtain normal
cadastral proof before saving any point; the medical lots cannot be geocoded
as properties. No claim of new production coordinates is made.
