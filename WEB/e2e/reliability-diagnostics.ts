// Only fixed-format, allowlisted diagnostics; never persist response bodies,
// arbitrary server-timing metric names/descriptions, cookies or auth headers.
export function reliabilityResponseDiagnostic(status: number, headers: Record<string, string>) {
  const requestId = headers["x-request-id"] || "";
  const ray = headers["cf-ray"] || "";
  const retry = headers["retry-after"] || "";
  const timing = (headers["server-timing"] || "").match(/(?:^|,)\s*reliability;dur=(\d{1,10}(?:\.\d{1,6})?)(?=\s*(?:[,;]|$))/);
  const origin = headers["x-bankrotai-failure-origin"];
  return {
    status,
    requestId: /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(requestId) ? requestId : null,
    cfRay: /^[a-f0-9]{16}(?:-[A-Z]{3})?$/i.test(ray) ? ray : null,
    serverTiming: timing ? `reliability;dur=${timing[1]}` : null,
    retryAfter: /^\d{1,10}$/.test(retry) || /^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4} \d{2}:\d{2}:\d{2} GMT$/.test(retry) ? retry : null,
    failureOrigin: origin === "edge-api-binding-exception" || origin === "upstream-response" ? origin : "unattributed",
  };
}
