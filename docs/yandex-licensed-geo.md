# Optional licensed Yandex GEO reserve

This is a distinct, server-side account with its own API Geocoder key. The
existing public browser map key is never used by this adapter. The provider
is off by default. It runs only for bulk building categories without a
cadastral number, after the existing address/cadastral chain fails. It never
moves existing accepted coordinates or substitutes a building point for
cadastral identity. The precision must be exact and the returned locality,
street, house/corpus, region and district (where given) must agree with the
source; a truncated or ambiguous result is rejected. The result is a
building address point with medium confidence, not a polygon or a cadastral
object. It uses only building address input, with explicit apartment/room
suffixes removed. It does not send the lot title or legal description.

Activation requires a dedicated key in the owner's Yandex developer console
and real contractual rights to store, publish and retain the derived point
in BankrotAI's historical snapshots, maps, exported tiles and backups, even
through license expiry or removal. Ordinary JS API terms or a standard
geocoder license are not sufficient. Even extended license terms may require
deletion when the term ends; do not activate unless the contract actually
covers the project's retention architecture. Contract review is the owner's
decision; do not buy a license or mark authorization true simply to run a
test. No credentials have been created or reused.

Official references:
- https://yandex.ru/maps-api/docs/geocoder-api/request.html
- https://yandex.ru/maps-api/docs/geocoder-api/response.html
- https://yandex.ru/maps-api/docs/js-api/object/geocode/index.html
- https://yandex.ru/dev/tariffs/doc/ru/geocoder/terms/

The home deployment workflow forwards settings only to the GEO worker.
After license/retention review, configure the dedicated secret
YANDEX_GEOCODER_API_KEY, the secret GEO_YANDEX_STORAGE_AGREEMENT (contract
reference), and repository variables GEO_YANDEX_LICENSE_EXPIRES_AT (true
contract expiry with timezone), GEO_YANDEX_DAILY_LIMIT (100 pilot, at most
1000 and not above the actual subscription), GEO_YANDEX_ENABLED and
GEO_YANDEX_PERSISTENT_MAP_STORAGE_AUTHORIZED. Both flags default false.
Do not paste key in chat or commit it. The quota counts attempted calls
before sending, survives Redis loss, blocks concurrent calls across workers,
and defers on 401/403/429 for at least 24 hours, honoring longer Retry-After.
Do not reuse this dedicated API key for another system.

Run the included synthetic tests first. The live canary must use the exact
deployed worker and 5-10 explicit address-only building IDs with unresolved
GEO, run the bounded read-only canary inside the GEO worker (no lot/cache/map writes, quota and health are counted):

    python -m bankrotai.services.yandex_geo_canary --lot-id 1233005 --lot-id 9068

Validate exact coordinates against source
address and native selection, then explicitly approve bounded production
replay through the normal source-identity and map-publication guards.
Do not manually write coordinates or change coverage thresholds. A real
provider response is not available until a dedicated entitled key is
configured; synthetic API fixtures are not real endpoint verification.
