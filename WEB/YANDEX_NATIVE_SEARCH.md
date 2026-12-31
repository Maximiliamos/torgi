# Native Yandex map address search: isolated origin

The embedded JS API 2.1 map still uses its own `SearchControl` for an explicit
user address search. This is not an HTTP geocoder and never writes Yandex
coordinates to a lot.

## Diagnosis (31 December 2026)

Public `https://sterdez.online/` returned HTTP 200 with Caddy's
`Referrer-Policy: no-referrer`. The original map uses an opaque
`sandbox="allow-scripts"` srcdoc. Chromium suppressed the Referer on both
the SDK and dynamically loaded search script in this frame, even when an
origin-only referrer meta was present. Yandex's own documentation
<https://yandex.ru/maps-api/docs/js-api/limit.html> explains that a map may
render while chargeable searches fail if the key's permitted domain is
missing from Referer. These observations explain the prior key rejection,
but do not establish the current key's entitlement or allowlist.

Do not add `allow-same-origin` to the existing srcdoc or disable the
application's referrer policy. Either would weaken the application's privacy
or script isolation (and changing the parent header alone did not help).

## Activation checklist (operator, currently disabled)

1. Confirm the existing key belongs to the JS API product, permits address
   search in SearchControl, and may be used on the dedicated origin.
   Use the existing key secret, not an API key pasted in chat, source, logs
   or a shell's history.
2. Under the project's own Cloudflare account create an **independent,
   static-only** Pages site on an unused project-owned hostname. Verify that the
   exact origin is actually controlled by this project (for illustration,
   `https://map.example` is a placeholder, not a registered or trusted host).
   Keep the feature disabled until ownership is verified. The host must be
   separate from the application and its subdomains. Do not proxy or serve the main app, API,
   login, authenticated cookies or third-party pages from this host. Only
   after verifying ownership add the actual host to the key's HTTP Referer
   allowlist in the Yandex developer dashboard; do not remove or broaden
   existing restrictions. Allow approximately 15 minutes for the change.
3. Using the existing secure build environment with
   `VITE_YANDEX_MAPS_API_KEY` populated, build the WEB at the same commit
   that will be deployed to the app, with the explicit one-time build flag
   `VITE_YANDEX_ISOLATED_FRAME_BUILD=1`. The ordinary WEB build does not
   generate this separate artifact, even when the map feature is enabled.
   The dedicated build emits
   `WEB/isolated-map-frame-dist/map-frame.html` and `_headers` separately
   from the usual `WEB/dist`. Publish **only** this standalone directory
   to the dedicated Pages site. Do not copy or publish this directory to
   the privileged application's Caddy/Pages root. Verify HTTP 200,
   HTTPS-only, CSP frame-ancestors restricted to app, no redirects,
   `Referrer-Policy: origin`, no session cookies and no API at that
   origin. The app sends map markers, review presentation state and a
   requested address to its frame; this is why the configured host must
   be independently verified as project-owned, not a third-party or
   shared frame host. No provider results are stored or persisted by the
   app. No change is made to global app headers except permission to frame
   the exact designated map host. Cloudflare Pages uses the generated
   `dist/_headers` after opt-in; REG.RU Caddy serves static dist without
   interpreting `_headers` and its current config has no CSP or frame-src
   header. Verify the actual production response on both ingress paths
   before enabling; if CSP changes in Caddy, add only the verified origin
   to frame-src, never relax the global Referrer-Policy.
4. Set GitHub repository variable `YANDEX_MAP_FRAME_ORIGIN` to the verified
   exact HTTPS origin (no path, credentials, query, port or wildcard), and
   `YANDEX_ISOLATED_FRAME_ENABLED` to exactly `1`, then deploy the WEB normally. All other values retain
   the previous opaque sandbox. The feature is additionally gated to the
   canonical `https://sterdez.online` parent, and both postMessage
   directions check the actual sending window and expected origin.
5. Run the existing authenticated `native-map-address-canary.yml`
   without batch lot IDs; the acceptance case is
   «г. Тверь, ул. Дарвина, д. 4, корп. 2». Confirm it visibly returns the
   exact building, not city/street alone. Verify manual search from the map
   and the registry's address preview, map markers, selection, and review
   overlays still function. No credentials, coordinates or provider
   responses should be logged. If unsuccessful, clear the repository
   variable and redeploy the prior opaque frame. Investigate key rights,
   domain restriction and provider errors without switching to another
   unapproved key or circumventing the provider restrictions.

Local regression tests use synthetic browser requests only and prove the
isolated origin Referer and cross-origin parent access prohibition. They
do not prove live Yandex search acceptance. No dedicated Pages project,
key setting or license change is made by the code.
