import { expect, test, type Page, type TestInfo } from "@playwright/test";

test.skip(
  process.env.E2E_PRODUCTION_AUDIT !== "1",
  "The read-only production suite runs only in the dedicated reliability job.",
);

type BrowserFailure = { kind: string; value: string };

function observeBrowserFailures(page: Page, failures: BrowserFailure[]) {
  let pendingYandexTelemetryConsoleDuplicate = 0;
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    if (message.text().includes("https://log.api-maps.yandex.ru/services/logging/error-booster")) {
      pendingYandexTelemetryConsoleDuplicate += 1;
      return;
    }
    if (message.text() === "Failed to load resource: net::ERR_FAILED" && pendingYandexTelemetryConsoleDuplicate > 0) {
      pendingYandexTelemetryConsoleDuplicate -= 1;
      return;
    }
    // Chromium emits a URL-less console error for every expected negative HTTP
    // response. The response listener below records unexpected 4xx/5xx with
    // their URL, so keeping this generic duplicate would create false failures.
    if (/^Failed to load resource: the server responded with a status of (401|404) \(\)$/.test(message.text())) return;
    failures.push({ kind: "console.error", value: message.text() });
  });
  page.on("pageerror", (error) => failures.push({ kind: "pageerror", value: error.message }));
  page.on("requestfailed", (request) => {
    const reason = request.failure()?.errorText || "unknown";
    if (request.url().startsWith("https://log.api-maps.yandex.ru/services/logging/error-booster")) return;
    if (!reason.includes("ERR_ABORTED") && !reason.includes("NS_BINDING_ABORTED")) {
      failures.push({ kind: "requestfailed", value: `${request.method()} ${request.url()} ${reason}` });
    }
  });
  page.on("response", (response) => {
    if (response.status() < 400) return;
    const url = new URL(response.url());
    if (
      [502, 503, 504].includes(response.status()) &&
      response.request().headers()["x-production-retry-probe"] === "1"
    ) return;
    const expectedNegativeResponse =
      (response.status() === 401 && url.pathname === "/api/auth/login" && response.request().method() === "POST") ||
      (response.status() === 401 && url.pathname === "/api/auth/me") ||
      (response.status() === 404 && url.pathname === "/api/lots/2147483647");
    if (!expectedNegativeResponse) failures.push({ kind: `http-${response.status()}`, value: response.url() });
  });
}

async function login(page: Page) {
  const username = process.env.E2E_USERNAME || "reader";
  const password = process.env.E2E_PASSWORD;
  if (!password) throw new Error("E2E_PASSWORD is required for the production audit");

  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.getByRole("heading", { name: "Вход" })).toBeVisible({ timeout: 30_000 });

  await page.getByLabel("Логин").fill(username);
  await page.getByLabel("Пароль").fill(password);
  await page.getByRole("button", { name: "Войти" }).click();
  try {
    await expect(page.getByRole("button", { name: new RegExp(`Выйти: ${username}`) }))
      .toBeVisible({ timeout: 40_000 });
  } finally {
    const passwordField = page.locator('input[autocomplete="current-password"]');
    if (await passwordField.isVisible()) {
      await passwordField.fill("");
    }
  }
}

async function browserJson<T>(page: Page, path: string): Promise<{ status: number; body: T }> {
  return page.evaluate(async (url) => {
    let response: Response | undefined;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      response = await fetch(url, {
        credentials: "same-origin",
        headers: { "X-Production-Retry-Probe": "1" },
      });
      if (![502, 503, 504].includes(response.status)) break;
      await new Promise((resolve) => window.setTimeout(resolve, 500));
    }
    if (!response) throw new Error("Production request was not attempted");
    return { status: response.status, body: await response.json() as T };
  }, path);
}

async function attachFailures(testInfo: TestInfo, failures: BrowserFailure[]) {
  if (!failures.length) return;
  await testInfo.attach("browser-failures.json", {
    body: Buffer.from(JSON.stringify(failures, null, 2)),
    contentType: "application/json",
  });
}

test("real production auth, registry, sources, GEO, images and source links", async ({ page, context, request }, testInfo) => {
  test.setTimeout(360_000);
  const failures: BrowserFailure[] = [];
  observeBrowserFailures(page, failures);

  await login(page);

  const session = (await context.cookies()).find((cookie) => cookie.name === "bankrotai_session");
  expect(session).toMatchObject({ httpOnly: true, secure: true, sameSite: "Strict" });
  const me = await browserJson<{ username: string; role: string }>(page, "/api/auth/me");
  expect(me.status).toBe(200);
  expect(me.body.username).toBe(process.env.E2E_USERNAME || "reader");

  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.getByRole("button", { name: /Выйти:/ })).toBeVisible({ timeout: 40_000 });

  await page.getByRole("button", { name: "Реестр", exact: true }).click();
  const firstRow = page.locator(".lotRow").first();
  await expect(firstRow).toBeVisible({ timeout: 40_000 });
  await firstRow.click();
  await expect(page.locator(".detailPanel")).toBeVisible();
  const registrySource = page.locator(".detailPanel a", { hasText: "Источник" });
  if (await registrySource.count()) {
    expect(new URL(await registrySource.getAttribute("href") || "").protocol).toMatch(/^https?:$/);
  }
  await page.locator(".detailPanel .iconButton").click();

  const search = page.locator(".searchBox input");
  const missingQuery = `no-result-${Date.now()}`;
  const emptySearchResponse = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === "/api/lots" && url.searchParams.get("search") === missingQuery;
  });
  await search.fill(missingQuery);
  expect((await emptySearchResponse).status()).toBe(200);
  await expect(page.getByText("Загрузка лотов", { exact: true })).toBeHidden({ timeout: 30_000 });
  await expect(page.locator(".lotRow")).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByText("0 найдено", { exact: true })).toBeVisible();
  await expect(page.getByText("По заданным фильтрам лотов нет", { exact: true })).toBeVisible();
  await search.fill("");
  await page.getByLabel("Сортировка").selectOption("price_asc");
  const categoryRequest = page.waitForResponse((response) =>
    response.url().includes("/api/lots?") && response.url().includes("categories=land"),
  );
  await page.getByRole("button", { name: "Земля", exact: true }).click();
  expect((await categoryRequest).status()).toBe(200);
  await page.getByRole("button", { name: "Земля", exact: true }).click();
  const regionRequest = page.waitForResponse((response) =>
    response.url().includes("/api/lots?") && response.url().includes("city_slug=76"),
  );
  await page.getByLabel("Регион реестра").selectOption("76");
  expect((await regionRequest).status()).toBe(200);

  const invalidLot = await browserJson<{ detail: string }>(page, "/api/lots/2147483647");
  expect(invalidLot.status).toBe(404);

  await page.getByRole("button", { name: "Поиск", exact: true }).click();
  const searchView = page.getByRole("region", { name: "Онлайн-поиск" });
  await searchView.getByLabel("Регион онлайн-поиска").fill("Ярославская область");
  const gisResponsePromise = page.waitForResponse((response) =>
    new URL(response.url()).pathname === "/api/search/torgi-gov",
  );
  await searchView.getByLabel("Регион онлайн-поиска").press("Enter");
  const gisRegionalResponse = await gisResponsePromise;
  expect(gisRegionalResponse.status()).toBe(200);
  const gisRegionalPayload = await gisRegionalResponse.json() as { items?: unknown[] };
  expect(Array.isArray(gisRegionalPayload.items)).toBe(true);

  // A live source does not guarantee inventory in a specific region. Prove that
  // the regional empty state is healthy, then use current nationwide inventory
  // to verify real GIS rendering and source mapping without fixtures.
  await searchView.getByLabel("Регион онлайн-поиска").fill("");
  const gisNationwideResponsePromise = page.waitForResponse((response) =>
    new URL(response.url()).pathname === "/api/search/torgi-gov",
  );
  await searchView.getByRole("button", { name: "Найти онлайн" }).click();
  const gisNationwideResponse = await gisNationwideResponsePromise;
  expect(gisNationwideResponse.status()).toBe(200);
  const gisNationwidePayload = await gisNationwideResponse.json() as {
    items?: unknown[];
    meta?: { warnings?: string[]; source_available?: boolean };
  };
  if ((gisNationwidePayload.items?.length ?? 0) > 0) {
    const gisCard = searchView.locator(".onlineCard").first();
    await expect(gisCard).toBeVisible({ timeout: 90_000 });
    const gisLink = gisCard.getByRole("link", { name: /Источник/ });
    await expect(gisLink).toBeVisible();
    expect(new URL(await gisLink.getAttribute("href") || "").protocol).toMatch(/^https?:$/);
  } else {
    expect(gisNationwidePayload.meta?.source_available).toBe(false);
    expect(gisNationwidePayload.meta?.warnings?.length ?? 0).toBeGreaterThan(0);
  }

  await searchView.getByLabel("Регион онлайн-поиска").fill("Ярославская область");
  for (const source of ["Т‑Банкрот", "РАД / ЛОТ‑ОНЛАЙН"]) {
    await searchView.getByRole("button", { name: source, exact: true }).click();
    await searchView.getByRole("button", { name: "Найти онлайн" }).click();
    const card = searchView.locator(".onlineCard").first();
    await expect(card, `${source} must return actual visible lots`).toBeVisible({ timeout: 90_000 });
    const link = card.getByRole("link", { name: /Источник/ });
    await expect(link).toBeVisible();
    expect(new URL(await link.getAttribute("href") || "").protocol).toMatch(/^https?:$/);
  }

  await searchView.getByRole("button", { name: "Федресурс", exact: true }).click();
  await searchView.getByLabel("Регион онлайн-поиска").fill("Республика Ингушетия");
  type FedPayload = {
    items: Array<{ external_id: string; source_system: string; source_url: string; cadastral_number?: string; region_name?: string }>;
    meta: { search_state: string; has_more: boolean; next_cursor?: string; warnings?: string[] };
  };
  let fedPayload: FedPayload | undefined;
  const collectFed = async (response: import("@playwright/test").Response) => {
    if (new URL(response.url()).pathname === "/api/search/fedresurs") {
      expect(response.status()).toBe(200);
      fedPayload = await response.json() as FedPayload;
    }
  };
  page.on("response", collectFed);
  try {
    await searchView.getByRole("button", { name: "Найти онлайн" }).click();
    await expect.poll(() => fedPayload?.meta.search_state, {timeout: 180_000})
      .toMatch(/^(ready|complete)$/);
    const first = fedPayload!;
    expect(first.items.length).toBeGreaterThan(1);
    if (first.meta.has_more) expect(first.items).toHaveLength(15);
    for (const lot of first.items) {
      expect(lot.external_id).toMatch(/^[a-f0-9-]{36}:\d+$/);
      expect(lot.source_system).toBe("fedresurs.ru");
      expect(new URL(lot.source_url).hostname).toBe("fedresurs.ru");
      if (lot.cadastral_number) expect(lot.cadastral_number).toMatch(/^06:/);
      expect(lot.region_name).toBe("Республика Ингушетия");
    }
    await expect(searchView.locator(".onlineCard").first()).toBeVisible();
    if (first.meta.has_more) {
      fedPayload = undefined;
      await searchView.getByRole("button", { name: "Вперёд", exact: true }).click();
      await expect.poll(() => fedPayload?.meta.search_state, {timeout: 180_000})
        .toMatch(/^(ready|complete)$/);
      const firstIds = new Set(first.items.map((lot) => lot.external_id));
      expect(fedPayload!.items.every((lot) => !firstIds.has(lot.external_id))).toBe(true);
    }
  } finally {
    page.off("response", collectFed);
  }

  const mapResponse = await browserJson<{
    items: Array<{ id: number; lat: number; lon: number }>;
    truncated: boolean;
  }>(page, "/api/map/lots?limit=100");
  expect(mapResponse.status).toBe(200);
  expect(mapResponse.body.items.length).toBeGreaterThan(0);
  expect(mapResponse.body.items.every((item) => Number.isFinite(item.lat) && Number.isFinite(item.lon))).toBe(true);

  if (testInfo.repeatEachIndex === 0) {
    const wideViewportSamples = [
      [20, 45, 60, 70],
      [21, 45, 61, 70],
      [22, 45, 62, 70],
      [23, 45, 63, 70],
      [24, 45, 64, 70],
    ];
    const wideViewportTimings: Array<{ bounds: number[]; status: number; durationMs: number }> = [];
    for (const [west, south, east, north] of wideViewportSamples) {
      const startedAt = Date.now();
      let response = await page.context().request.get(
        `/api/map/lots?limit=250&west=${west}&south=${south}&east=${east}&north=${north}`,
        { headers: { "Cache-Control": "no-cache", "X-Production-Retry-Probe": "1" }, timeout: 30_000 },
      );
      for (let attempt = 1; attempt < 3 && [502, 503, 504].includes(response.status()); attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 500));
        response = await page.context().request.get(
          `/api/map/lots?limit=250&west=${west}&south=${south}&east=${east}&north=${north}`,
          { headers: { "Cache-Control": "no-cache", "X-Production-Retry-Probe": "1" }, timeout: 30_000 },
        );
      }
      const durationMs = Date.now() - startedAt;
      wideViewportTimings.push({ bounds: [west, south, east, north], status: response.status(), durationMs });
      expect(response.status(), `wide viewport ${west},${south},${east},${north}`).toBe(200);
      expect(durationMs, `wide viewport ${west},${south},${east},${north}`).toBeLessThan(30_000);
      const payload = await response.json() as { items: unknown[]; limit: number };
      expect(payload.limit).toBe(250);
      expect(payload.items.length).toBeLessThanOrEqual(250);
    }
    await testInfo.attach("wide-viewport-timings.json", {
      body: Buffer.from(JSON.stringify(wideViewportTimings, null, 2)),
      contentType: "application/json",
    });
  }

  const detailCandidates: Array<{ status: number; body: {
      id: number;
      source_url: string | null;
      gis_torgi_url: string | null;
      etp_url: string | null;
      image_url: string | null;
      image_urls: string[];
  } }> = [];
  for (const item of mapResponse.body.items.slice(0, 100)) {
    detailCandidates.push(await browserJson<{
      id: number;
      source_url: string | null;
      gis_torgi_url: string | null;
      etp_url: string | null;
      image_url: string | null;
      image_urls: string[];
    }>(page, `/api/map/lots/${item.id}`));
    if (
      detailCandidates.length >= 20 &&
      detailCandidates.some(({ body }) => body.image_url || body.image_urls.length > 0)
    ) {
      break;
    }
  }
  expect(detailCandidates.some(({ body }) => [body.source_url, body.gis_torgi_url, body.etp_url]
    .some((url) => url && /^https?:\/\//.test(url)))).toBe(true);
  expect(detailCandidates.some(({ body }) => body.image_url || body.image_urls.length > 0),
    "At least one sampled production map lot must expose a parsed image").toBe(true);

  // Browser fetch transparently turns a successful cache revalidation into a
  // synthetic 200 response. APIRequestContext exposes the actual wire status,
  // which is what this production check needs to verify.
  const firstMapResponse = await page.context().request.get("/api/map/lots?limit=25");
  const etag = firstMapResponse.headers()["etag"];
  const secondMapResponse = await page.context().request.get("/api/map/lots?limit=25", {
    headers: etag ? { "If-None-Match": etag } : {},
  });
  const etagResult = {
    etag,
    secondEtag: secondMapResponse.headers()["etag"],
    status: secondMapResponse.status(),
  };
  expect(etagResult.etag).toBeTruthy();
  // Playwright may expose a revalidated cached response as 200, and an edge
  // compressor may append `-gzip` to the otherwise identical entity tag.
  expect([200, 304]).toContain(etagResult.status);
  const normalizedEtag = (value: string | undefined) => value?.replace(/-gzip(?="?$)/, "");
  expect(normalizedEtag(etagResult.secondEtag)).toBe(normalizedEtag(etagResult.etag));

  const cadastre = await browserJson<Record<string, unknown>>(
    page,
    "/api/cadastre/search?query=76%3A17%3A010101%3A20019",
  );
  expect(cadastre.status).toBe(200);
  expect(cadastre.body).toMatchObject({
    kind: "object",
    query: "76:17:010101:20019",
    object: { cadastral_number: "76:17:010101:20019" },
  });

  await page.getByRole("button", { name: "Карта", exact: true }).click();
  const mapFrame = page.locator('iframe[title="Яндекс.Карта лотов"]');
  await expect(mapFrame).toBeVisible({ timeout: 40_000 });
  await expect(page.getByLabel("Состояние карты")).toContainText("Система готова", { timeout: 60_000 });
  await page.evaluate(() => {
    (window as unknown as { auditMapContentWindow?: Window | null }).auditMapContentWindow =
      document.querySelector<HTMLIFrameElement>('iframe[title="Яндекс.Карта лотов"]')?.contentWindow;
  });
  await page.getByRole("button", { name: "Реестр", exact: true }).click();
  await page.getByRole("button", { name: "Карта", exact: true }).click();
  expect(await page.evaluate(() =>
    (window as unknown as { auditMapContentWindow?: Window | null }).auditMapContentWindow ===
      document.querySelector<HTMLIFrameElement>('iframe[title="Яндекс.Карта лотов"]')?.contentWindow,
  )).toBe(true);

  await page.getByRole("button", { name: "Сделка", exact: true }).click();
  await expect(page.getByText("Работа со сделкой")).toBeVisible();
  await page.getByRole("button", { name: "Надёжность", exact: true }).click();
  await expect(page.getByRole("table", { name: "Состояние источников" }))
    .toBeVisible({ timeout: 30_000 });

  const logoutResponse = page.waitForResponse(
    (response) => response.url().endsWith("/api/auth/logout") && response.request().method() === "POST",
    { timeout: 30_000 },
  );
  await page.getByRole("button", { name: new RegExp(`Выйти: ${process.env.E2E_USERNAME || "reader"}`) }).click();
  expect((await logoutResponse).status()).toBe(200);
  await expect(page.getByRole("heading", { name: "Вход" })).toBeVisible({ timeout: 30_000 });
  await context.addCookies([{
    name: "bankrotai_session",
    value: "invalid.audit.session",
    domain: "sterdez.online",
    path: "/",
    secure: true,
    httpOnly: true,
    sameSite: "Strict",
  }]);
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.getByRole("heading", { name: "Вход" })).toBeVisible({ timeout: 30_000 });

  await login(page);
  const repeatedMe = await browserJson<{ username: string; role: string }>(page, "/api/auth/me");
  expect(repeatedMe.status).toBe(200);
  expect(repeatedMe.body.username).toBe(process.env.E2E_USERNAME || "reader");

  const apiHealthSamples: Array<{ target: string; cycle: number; status: number; duration_ms: number }> = [];
  for (let cycle = 1; cycle <= 30; cycle += 1) {
    const cycleSamples = await Promise.all([
      ["live", "https://api.sterdez.online/health/live"] as const,
      ["ready", "https://api.sterdez.online/health/ready"] as const,
    ].map(async ([target, url]) => {
      const started = performance.now();
      const response = await request.get(url, { failOnStatusCode: false });
      return { target, cycle, status: response.status(), duration_ms: Math.round((performance.now() - started) * 10) / 10 };
    }));
    apiHealthSamples.push(...cycleSamples);
  }

  const browserSoakSamples = await page.evaluate(async () => {
    const targets = [
      ["auth_me", "/api/auth/me", 200],
      ["lots", "/api/lots?city_slug=yaroslavl&page=1&per_page=1", 200],
    ] as const;
    const samples: Array<{ target: string; cycle: number; status: number; duration_ms: number }> = [];
    for (let cycle = 1; cycle <= 30; cycle += 1) {
      const cycleSamples = await Promise.all(targets.map(async ([target, url]) => {
        const started = performance.now();
        let status = 0;
        try {
          status = (await fetch(url, { credentials: "include", cache: "no-store" })).status;
        } catch {
          status = 0;
        }
        return { target, cycle, status, duration_ms: Math.round((performance.now() - started) * 10) / 10 };
      }));
      samples.push(...cycleSamples);
    }
    return samples;
  });
  const soakSamples = [...apiHealthSamples, ...browserSoakSamples];
  const soakSummary = Object.fromEntries(["live", "ready", "auth_me", "lots"].map((target) => {
    const samples = soakSamples.filter((sample) => sample.target === target);
    const durations = samples.map((sample) => sample.duration_ms).sort((a, b) => a - b);
    const percentile = (value: number) => durations[Math.floor((durations.length - 1) * value)];
    return [target, {
      success: samples.filter((sample) => sample.status === 200).length,
      timeouts: samples.filter((sample) => sample.status === 0).length,
      server_errors: samples.filter((sample) => sample.status >= 500).length,
      statuses: Object.fromEntries([...new Set(samples.map((sample) => sample.status))]
        .map((status) => [status, samples.filter((sample) => sample.status === status).length])),
      p50_ms: percentile(0.50),
      p95_ms: percentile(0.95),
      max_ms: durations.at(-1),
    }];
  }));
  await testInfo.attach("authenticated-production-soak.json", {
    body: Buffer.from(JSON.stringify(soakSummary, null, 2)),
    contentType: "application/json",
  });
  expect(soakSamples.filter((sample) => sample.status !== 200), "30-cycle authenticated soak must be clean")
    .toEqual([]);

  await attachFailures(testInfo, failures);
  expect(failures, "No unknown browser/runtime/network/5xx failures are allowed").toEqual([]);
});

test("selected map lot during concurrent grouping reads", async ({ page }) => {
  test.setTimeout(150000);
  const limiting: number[] = [];
  page.on("response", r => {
    if (new URL(r.url()).pathname.startsWith("/api/") && r.status() === 429) limiting.push(429);
  });
  await login(page);
  const release = await browserJson<{commit: string}>(page, "/deployment.json");
  expect(release.body.commit).toBe("12da14f719764fe417e18de96e518681f8c2702b");
  const results = await page.evaluate(async () => {
    const counts: Record<string,number> = {};
    for (let i=0; i<10; i++) {
      const paths = ["/api/map/lots/1057393", "/api/map/lots/1069717?purpose=grouping",
        "/api/map/lots/1454363?purpose=grouping"];
      await Promise.all(paths.map(async (path,index) => {
        const response = await fetch(path, {credentials:"same-origin", cache:"no-store"});
        const key = (index === 0 ? "card" : "grouping") + response.status;
        counts[key] = (counts[key] || 0) + 1;
        if (response.ok && !index) {
          const lot = await response.json();
          if (lot.id !== 1057393 || !lot.cadastral_number || !lot.auction_at || !lot.application_deadline ||
               !Number.isFinite(lot.lat) || !Number.isFinite(lot.lon)) throw Error("Incomplete card");
        }
      }));
      await new Promise(resolve => setTimeout(resolve, 600));
    }
    return counts;
  });
  console.log("Map responses", results, "rate-limited", limiting.length);
  expect(results).toEqual({card200:10,grouping200:20});
  expect(limiting).toHaveLength(0);
});
