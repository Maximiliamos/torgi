import { describe, expect, it } from "vitest";
import { reliabilityResponseDiagnostic } from "../../e2e/reliability-diagnostics";

describe("Reliability failed sample diagnostics", () => {
  it("retains only fixed-format trace headers and the fixed attribution", () => {
    expect(reliabilityResponseDiagnostic(503, {
      "x-request-id": "ed8c78a2-8a37-4c39-b80e-953857e4f0ae",
      "cf-ray": "0123456789abcdef-LHR",
      "server-timing": 'reliability;dur=12.34;desc="private", secret;dur=99',
      "retry-after": "5",
      "x-bankrotai-failure-origin": "edge-api-binding-exception",
      "set-cookie": "session=private",
    })).toEqual({
      status: 503, requestId: "ed8c78a2-8a37-4c39-b80e-953857e4f0ae",
      cfRay: "0123456789abcdef-LHR", serverTiming: "reliability;dur=12.34",
      retryAfter: "5", failureOrigin: "edge-api-binding-exception",
    });
  });

  it("rejects arbitrary header values instead of serializing sensitive text", () => {
    expect(reliabilityResponseDiagnostic(503, {
      "x-request-id": "private", "cf-ray": "private", "server-timing": "private",
      "retry-after": "private", "x-bankrotai-failure-origin": "private",
    })).toEqual({
      status: 503, requestId: null, cfRay: null, serverTiming: null,
      retryAfter: null, failureOrigin: "unattributed",
    });
  });
});
