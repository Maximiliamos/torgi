/* global Request, Response */

import { beforeEach, describe, expect, it, vi } from "vitest";
import worker from "./worker.mjs";

describe("canonical Cloudflare edge proxy", () => {
  beforeEach(() => vi.restoreAllMocks());

  it("redirects www to the canonical HTTPS host without a loop", async () => {
    const response = await worker.fetch(new Request("https://www.sterdez.online/path?q=1"));

    expect(response.status).toBe(308);
    expect(response.headers.get("location")).toBe("https://sterdez.online/path?q=1");
    expect(response.headers.get("strict-transport-security")).toContain("max-age=31536000");
  });

  it("bypasses stale cache for deployment provenance", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      Response.json({ commit: "a".repeat(40) }),
    );

    const response = await worker.fetch(new Request("https://sterdez.online/deployment.json"));

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1]).toEqual({ cache: "no-store" });
    expect(response.headers.get("cache-control")).toBe("no-store");
  });

  it("caches content-addressed assets immutably at the edge", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("export default 1", { headers: { "cache-control": "max-age=0" } }),
    );

    const response = await worker.fetch(new Request(
      "https://sterdez.online/assets/index-D0C3FuAH.js",
    ));

    expect(fetchMock.mock.calls[0][1]).toEqual({
      cf: { cacheEverything: true, cacheTtlByStatus: { "200": 31_536_000, "201-599": -1 } },
    });
    expect(response.headers.get("cache-control"))
      .toBe("public, max-age=31536000, immutable");
  });

  it("does not give unhashed frontend paths an immutable lifetime", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("html", { headers: { "cache-control": "max-age=0" } }),
    );

    const response = await worker.fetch(new Request("https://sterdez.online/"));

    expect(response.headers.get("cache-control")).toBe("max-age=0");
  });

  it("routes API requests directly to the dedicated API Worker", async () => {
    const pagesFetch = vi.spyOn(globalThis, "fetch");
    const apiFetch = vi.fn().mockResolvedValue(
      Response.json({ detail: "Not authenticated" }, { status: 401 }),
    );

    const response = await worker.fetch(new Request("https://sterdez.online/api/auth/me", {
      headers: { cookie: "session=signed" },
    }), { API_PROXY: { fetch: apiFetch } });

    const upstream = apiFetch.mock.calls[0][0];
    expect(upstream.url).toBe("https://api.sterdez.online/api/auth/me");
    expect(upstream.headers.get("cookie")).toBe("session=signed");
    expect(response.status).toBe(401);
    expect(pagesFetch).not.toHaveBeenCalled();
  });

  it("attributes a synthetic API binding 503 and keeps the trace ID without a retry", async () => {
    const apiFetch = vi.fn().mockRejectedValue(new TypeError("unavailable"));
    const traceId = "ed8c78a2-8a37-4c39-b80e-953857e4f0ae";
    const response = await worker.fetch(new Request("https://sterdez.online/api/reliability/summary", {
      headers: { "x-request-id": traceId },
    }), { API_PROXY: { fetch: apiFetch } });
    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(apiFetch.mock.calls[0][0].headers.get("x-request-id")).toBe(traceId);
    expect(response.status).toBe(503);
    expect(response.headers.get("x-request-id")).toBe(traceId);
    expect(response.headers.get("retry-after")).toBe("5");
    expect(response.headers.get("x-bankrotai-failure-origin")).toBe("edge-api-binding-exception");
    expect(await response.json()).toEqual({ detail: "Service temporarily unavailable" });
  });

  it("preserves an upstream 503, trace headers and body without a retry", async () => {
    const traceId = "ed8c78a2-8a37-4c39-b80e-953857e4f0ae";
    const apiFetch = vi.fn().mockResolvedValue(new Response("upstream hold", {
      status: 503,
      headers: { "x-request-id": traceId, "retry-after": "30", "server-timing": "reliability;dur=12", "cf-ray": "0123456789abcdef-LHR", "x-bankrotai-failure-origin": "misleading" },
    }));
    const response = await worker.fetch(new Request("https://sterdez.online/api/reliability/summary", {
      headers: { "x-request-id": "invalid id" },
    }), { API_PROXY: { fetch: apiFetch } });
    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(apiFetch.mock.calls[0][0].headers.get("x-request-id")).toMatch(/^[a-f0-9-]{36}$/);
    expect(response.status).toBe(503);
    expect(response.headers.get("x-request-id")).toBe(traceId);
    expect(response.headers.get("retry-after")).toBe("30");
    expect(response.headers.get("server-timing")).toBe("reliability;dur=12");
    expect(response.headers.get("cf-ray")).toBe("0123456789abcdef-LHR");
    expect(response.headers.get("x-bankrotai-failure-origin")).toBe("upstream-response");
    expect(await response.text()).toBe("upstream hold");
  });

  it("returns a controlled error when Pages is unreachable", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("network down"));

    const response = await worker.fetch(new Request("https://sterdez.online/"));

    expect(response.status).toBe(503);
    expect(response.headers.get("retry-after")).toBe("5");
    expect(await response.text()).toContain("Сервис временно недоступен");
  });

  it("retries one failed immutable asset fetch and returns the completed body", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockRejectedValueOnce(new TypeError("transient Pages failure"))
      .mockResolvedValueOnce(new Response("export default 2", {
        headers: { "content-type": "text/javascript" },
      }));

    const response = await worker.fetch(new Request(
      "https://sterdez.online/assets/index-RETRY123.js",
    ));

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(response.status).toBe(200);
    expect(await response.text()).toBe("export default 2");
    expect(response.headers.get("cache-control"))
      .toBe("public, max-age=31536000, immutable");
  });

  it("retries a Pages 5xx once for immutable assets", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response("bad gateway", { status: 502 }))
      .mockResolvedValueOnce(new Response("ok"));

    const response = await worker.fetch(new Request(
      "https://sterdez.online/assets/index-RETRY500.js",
    ));

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(response.status).toBe(200);
    expect(await response.text()).toBe("ok");
  });

  it("fails closed after the bounded immutable asset retry budget", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockRejectedValue(new TypeError("Pages unavailable"));

    const response = await worker.fetch(new Request(
      "https://sterdez.online/assets/index-DEAD999.js",
    ));

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(response.status).toBe(503);
    expect(response.headers.get("retry-after")).toBe("5");
  });

  it("retries a transient Pages navigation failure without caching HTML", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockRejectedValueOnce(new TypeError("navigation upstream timeout"))
      .mockResolvedValueOnce(new Response("<html>ready</html>"));

    const response = await worker.fetch(new Request("https://sterdez.online/"));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0][1]).toEqual({ cache: "no-store" });
    expect(response.status).toBe(200);
    expect(await response.text()).toBe("<html>ready</html>");
  });

  it("retries a navigation when the upstream body fails after headers", async () => {
    const failedResponse = new Response("incomplete");
    vi.spyOn(failedResponse, "arrayBuffer").mockRejectedValueOnce(new TypeError("body disconnected"));
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(failedResponse)
      .mockResolvedValueOnce(new Response("complete"));

    const response = await worker.fetch(new Request("https://sterdez.online/lots", {
      headers: { accept: "text/html" },
    }));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(await response.text()).toBe("complete");
  });

  it("never assigns an immutable lifetime to missing assets", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("not found", { status: 404, headers: { "cache-control": "max-age=31536000" } }),
    );
    const response = await worker.fetch(new Request("https://sterdez.online/assets/index-MISSING1.js"));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(response.status).toBe(404);
    expect(response.headers.get("cache-control")).toBe("no-store");
  });

  it("does not retry API mutations even when upstream fails", async () => {
    const apiFetch = vi.fn().mockRejectedValue(new TypeError("unavailable"));
    const response = await worker.fetch(new Request("https://sterdez.online/api/lots", {
      method: "DELETE",
    }), { API_PROXY: { fetch: apiFetch } });
    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(response.status).toBe(503);
  });
});
