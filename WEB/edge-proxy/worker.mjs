/* global AbortSignal, URL, Response, fetch, Request, Headers, crypto */

const PAGES_ORIGIN = "https://bankrotai.pages.dev";
const API_ORIGIN = "https://api.sterdez.online";
const PRIMARY_HOST = "sterdez.online";
const SECURITY_HEADERS = {
  "strict-transport-security": "max-age=31536000; includeSubDomains",
  "x-content-type-options": "nosniff",
  "x-frame-options": "DENY",
  "referrer-policy": "same-origin",
};

const IMMUTABLE_ASSET = /^\/assets\/[^/]+-[A-Za-z0-9_-]{6,}\.(?:css|js|mjs|woff2?|png|jpe?g|svg|webp|avif)$/i;
const PAGES_FETCH_TIMEOUT_MS = 8_000;
const PAGES_FETCH_ATTEMPTS = 2;
const IMMUTABLE_CACHE_OPTIONS = {
  cf: { cacheEverything: true, cacheTtlByStatus: { "200": 31_536_000, "201-599": -1 } },
};

// Bound both headers and body for browser-critical, replayable Pages reads.
// Do not retry API calls or requests with a body.
async function fetchCriticalPagesResource(upstreamRequest, options) {
  let lastError;
  for (let attempt = 0; attempt < PAGES_FETCH_ATTEMPTS; attempt += 1) {
    try {
      const timedRequest = new Request(upstreamRequest, {
        signal: AbortSignal.timeout(PAGES_FETCH_TIMEOUT_MS),
      });
      const response = await fetch(timedRequest, options);
      if (response.status >= 500 && attempt + 1 < PAGES_FETCH_ATTEMPTS) {
        void response.body?.cancel().catch(() => undefined);
        continue;
      }
      const body = timedRequest.method === "HEAD" || response.body === null
        ? null
        : await response.arrayBuffer();
      return new Response(body, {
        status: response.status,
        statusText: response.statusText,
        headers: response.headers,
      });
    } catch (error) {
      lastError = error;
      if (attempt + 1 >= PAGES_FETCH_ATTEMPTS) throw error;
    }
  }
  throw lastError || new Error("Critical Pages fetch failed");
}

function withSecurityHeaders(headers = new Headers()) {
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) {
    headers.set(name, value);
  }
  headers.set("x-bankrotai-edge", "cloudflare");
  return headers;
}

const SAFE_REQUEST_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

function unavailableResponse(incoming, requestId) {
  const headers = withSecurityHeaders(new Headers({
    "cache-control": "no-store",
    "retry-after": "5",
  }));
  if (incoming.pathname.startsWith("/api/")) {
    headers.set("content-type", "application/json; charset=utf-8");
    headers.set("x-request-id", requestId);
    headers.set("x-bankrotai-failure-origin", "edge-api-binding-exception");
    return new Response(JSON.stringify({ detail: "Service temporarily unavailable" }), {
      status: 503,
      headers,
    });
  }
  headers.set("content-type", "text/html; charset=utf-8");
  return new Response(
    "<!doctype html><html lang=\"ru\"><meta charset=\"utf-8\"><title>BankrotAI временно недоступен</title><main><h1>Сервис временно недоступен</h1><p>Повторите попытку через несколько секунд.</p></main></html>",
    { status: 503, headers },
  );
}

export default {
  async fetch(request, env) {
    const incoming = new URL(request.url);

    if (incoming.protocol !== "https:" || incoming.hostname === `www.${PRIMARY_HOST}`) {
      const canonical = new URL(`${incoming.pathname}${incoming.search}`, `https://${PRIMARY_HOST}`);
      return new Response(null, {
        status: 308,
        headers: withSecurityHeaders(new Headers({ location: canonical.toString() })),
      });
    }

    // API requests already have a dedicated Worker route. Sending them through
    // Pages adds an unnecessary proxy hop and caused observed 41-second stalls.
    const origin = incoming.pathname.startsWith("/api/") ? API_ORIGIN : PAGES_ORIGIN;
    const upstream = new URL(`${incoming.pathname}${incoming.search}`, origin);
    const upstreamHeaders = new Headers(request.headers);
    const isApi = incoming.pathname.startsWith("/api/");
    const suppliedRequestId = upstreamHeaders.get("x-request-id") || "";
    const requestId = isApi
      ? (SAFE_REQUEST_ID.test(suppliedRequestId) ? suppliedRequestId : crypto.randomUUID())
      : null;
    if (requestId) upstreamHeaders.set("x-request-id", requestId);
    upstreamHeaders.delete("host");
    const upstreamRequest = new Request(upstream, {
      method: request.method,
      headers: upstreamHeaders,
      body: request.method === "GET" || request.method === "HEAD" ? undefined : request.body,
      redirect: "manual",
    });
    const immutableAsset = IMMUTABLE_ASSET.test(incoming.pathname);
    const safeRead = request.method === "GET" || request.method === "HEAD";
    const isNavigation = incoming.pathname === "/" ||
      (request.headers.get("accept") || "").includes("text/html");
    let response;
    try {
      response = incoming.pathname.startsWith("/api/")
        ? await env.API_PROXY.fetch(upstreamRequest)
        : safeRead && (immutableAsset || isNavigation || incoming.pathname === "/deployment.json")
          ? await fetchCriticalPagesResource(upstreamRequest,
            immutableAsset ? IMMUTABLE_CACHE_OPTIONS : { cache: "no-store" })
          : await fetch(upstreamRequest);
    } catch {
      return unavailableResponse(incoming, requestId);
    }
    const headers = withSecurityHeaders(new Headers(response.headers));
    if (requestId) {
      const returnedRequestId = headers.get("x-request-id") || "";
      headers.set("x-request-id", SAFE_REQUEST_ID.test(returnedRequestId) ? returnedRequestId : requestId);
      // Only this Worker can attribute its synthetic error. A returned 503
      // is an upstream response, not evidence of a particular origin failure.
      headers.delete("x-bankrotai-failure-origin");
      if (response.status === 503) headers.set("x-bankrotai-failure-origin", "upstream-response");
    }
    const location = headers.get("location");

    if (location) {
      const redirect = new URL(location, upstream);
      if (redirect.hostname === "bankrotai.pages.dev" || redirect.hostname === new URL(API_ORIGIN).hostname) {
        redirect.hostname = PRIMARY_HOST;
        headers.set("location", redirect.toString());
      }
    }

    if (incoming.pathname === "/deployment.json") {
      headers.set("cache-control", "no-store");
    } else if (immutableAsset && response.status === 200) {
      headers.set("cache-control", "public, max-age=31536000, immutable");
    } else if (immutableAsset && response.status >= 400) {
      headers.set("cache-control", "no-store");
    }
    return new Response(response.body, {
      status: response.status,
      statusText: response.statusText,
      headers,
    });
  },
};
