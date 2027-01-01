# Readable compound house address canary (2027-01-01)

The six current active source-card rows had independently retained detailed
native identity and address equality, no cadastral number or array, and no
current coordinates. Five were compatible with exact building identity:

- 1215129, 1215130, 1215131, 1215140: Moscow region 77, Skotoprogonnaya street,
  house 35 structure 2 (one building, four publication rows).
- 1233005: Tver, Darwin street, house 4 corpus 2 (building-level only).
- 1215993: same Moscow building address, but stored region 78/St Petersburg.
  Region conflict remains a rejection; this patch does not repair metadata.

On the deployed local Photon 1.3.0 index dated 2026-08-15, 2027-01-01
00:14 UTC: actual read-only, sequential local-only HTTP requests, no provider
health/DB writes, production worker and source sync idle, local provider
gate open. Four HTTP200 results:

| Search form | Features | Exact native building |
|---|---:|---|
| Moscow, Skotoprogonnaya street, 35 structure 2 | 4 | W595114339 |
| Moscow compact 35c2 | 3 | none |
| Tver, Darwin street, 4 corpus 2 | 2 | W89334051 |
| Tver compact 4k2 | 10 | none |

Public OSM building feature W595114339 returned full house 35 structure 2,
Moscow street/city/region and coordinates 55.7263504, 37.7004819. Exact
feature W89334051 returned full house 4 corpus 2, Tver street/city/region and
coordinates 56.8490357, 35.9030164. Both passed the existing strict identity
and region check. Applying region 78 to the Moscow result rejected it as
result_region_mismatch. No points were written; these are two distinct
building candidates for five publication rows, not five independent objects.
OSM data copyright: https://www.openstreetmap.org/copyright

The address parser now renders explicitly labeled house compounds with
full corpus/structure words before the existing compact text query, retaining
the complete normalized strict identity. It supports a number sign after
the compound label and does not reinterpret plots, holdings or unlabeled
locators. Apartment or office identity is not inferred. The route stays
bounded at two potential requests, with the same region bbox, house layer,
and existing validation. No new provider, activation, limits, queue policy,
circuit behavior, DB writes or deployment.

The previous five-case no-match analysis omitted this exact query form.
This observed improvement does not establish general coverage or excuse
stale data; the separate frozen cohort should quantify both improvement
and regression before any wider operator-approved retry.
