# Yandex address viewing (web map)

BankrotAI uses Yandex Maps JavaScript API 2.1 to render its existing approved
latitude/longitude markers; rendering does not resolve an address. The native
SearchControl now lets an operator enter an address and view Yandex's own
search result on the same map. The selected lot card can also submit its building address on explicit click without a new tab. It searches beyond the current viewport,
hides separate address suggestions, and does not add the result
to the BankrotAI lot manager. The ordinary registry can open the same embedded map and invoke the native search even for a lot without coordinates. The request is dispatched only once after the map reports readiness; an unavailable map retains an external search link. The ordinary registry and selected map lot
card also link to a Yandex Maps building search, including when coordinates
are missing, invalidated, or the map service fails. This is a separate,
user-initiated viewing operation. It neither confirms a cadastral identity
nor modifies GEO status, coordinates, source provenance, map publication
or reliability metrics.

The official JS API 2.1 SearchControl documentation:
https://yandex.ru/dev/jsapi-v2-1/doc/ru/v2-1/ref/reference/control.SearchControl

A JavaScript map key alone does not establish entitlement for server-side
geocoding. The Geocoder is separately licensed:
https://yandex.ru/maps-api/docs/js-api/object/geocode/index.html
https://yandex.ru/dev/tariffs/doc/ru/geocoder/terms/

Do not reuse the frontend key for bulk requests, automate the public Maps
website, or permanently retain its results. If a separate appropriate
license is chosen in the future, build a distinct opt-in backend fallback
with separate key, contractual limits and result-retention policy; verify
house, city, region and precision against source evidence; reject ambiguous
or street/locality results; preserve cadastral-first and publication guards.

The explicitly dispatched `Native map address canary` workflow tests a single known public building in the current production WEB using the existing reader test account, and requires the exact deployed SHA. It never writes a lot or changes the GEO database.

Manual acceptance: in the embedded map's native search type
г. Тверь, ул. Дарвина, д. 4, корп. 2 and submit; select the correct native
result. If the existing key is not entitled or network fails, the external
lot-card link remains available. Check clearing search and switching lots
does not alter any stored coordinates or counts. The public map URL has
been checked separately: it resolves this building (4к2) by address;
no Yandex-derived coordinates are persisted.
