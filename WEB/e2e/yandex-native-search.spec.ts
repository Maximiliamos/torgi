import { expect, test } from "@playwright/test";

// The embedded frame owns this lexical binding, accessed only inside frame.evaluate.
declare const map: { controls: { get(name: string): {
  clear(): void;
  search(query: string): Promise<unknown>;
  showResult(index: number): void;
  getResultsArray(): { properties: { get(key: string): {
    GeocoderMetaData?: { kind?: string; precision?: string };
  } | undefined } }[];
} } };

test.skip(process.env.E2E_YANDEX_NATIVE_SEARCH !== "1", "Run only the explicit production address-search canary.");

test("native Yandex map finds the exact Tver building", async ({ page }) => {
  test.setTimeout(150_000);
  const username = process.env.E2E_USERNAME || "reader";
  const password = process.env.E2E_PASSWORD;
  if (!password) throw new Error("Production reader credential is not configured");
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.getByRole("heading", { name: "Вход" })).toBeVisible({ timeout: 30_000 });
  await page.getByLabel("Логин").fill(username);
  await page.getByLabel("Пароль").fill(password);
  await page.getByRole("button", { name: "Войти", exact: true }).click();
  try {
    await expect(page.getByRole("button", { name: "Карта", exact: true })).toBeVisible({ timeout: 40_000 });
  } finally {
    const passwordField = page.locator('input[autocomplete="current-password"]');
    if (await passwordField.isVisible()) await passwordField.fill("");
  }
  await page.getByRole("button", { name: "Карта", exact: true }).click();
  const embedded = page.frameLocator('iframe[title="Яндекс.Карта лотов"]');
  await expect(embedded.locator("#hint")).toBeHidden({ timeout: 30_000 });
  const input = embedded.getByRole("textbox");
  await expect(input).toHaveCount(1, { timeout: 15_000 });
  const requested = process.env.E2E_MAP_LOT_IDS?.trim();
  if (requested) {
    test.setTimeout(480_000);
    expect(requested).toMatch(/^\d{1,10}(,\d{1,10}){0,24}$/u);
    const frame = await page.locator('iframe[title="Яндекс.Карта лотов"]').elementHandle().then(handle => handle?.contentFrame());
    if (!frame) throw new Error("Missing native map");
    let checked = 0;
    for (const id of new Set(requested.split(","))) {
      const response = await page.request.get("/api/map/lots/" + id);
      if (response.status() === 429) throw new Error("Lot API rate limited");
      const lot = response.ok() ? await response.json() : null;
      if (!lot?.address || String(lot.id) !== id || !lot.external_id?.startsWith("electro-torgi.ru:")) {
        console.log(id, "unavailable", response.status());
        continue;
      }
      const address = lot.address.split(/,\s*(?:кв\.?\s*\d|бокс\s+\d|стоящее на |с правом аренды|к\/н:)/iu)[0];
      // Use the real search control. Do not copy coordinates or provider data to logs or DB.
      const state = await frame.evaluate(async (query: string) => {
        const control = map.controls.get("searchControl");
        control.clear();
        try {
          await Promise.race([
            Promise.resolve(control.search(query)),
            new Promise((_, reject) => setTimeout(reject, 12000)),
          ]);
          const results = control.getResultsArray();
          if (!results.length) return "empty";
          await control.showResult(0);
          const props = results[0].properties.get("metaDataProperty")?.GeocoderMetaData;
          return props?.kind === "house" && props.precision === "exact" ? "house_candidate" : "unverified";
        } catch { return "search_error"; }
      }, address);
      console.log(id, state);
      if (state !== "search_error") checked++;
      await page.waitForTimeout(1800);
    }
    expect(checked).toBe(new Set(requested.split(",")).size);
    return;
  }
  await input.fill("г. Тверь, ул. Дарвина, д. 4, корп. 2");
  await input.press("Enter");
  // Only inspect visible native UI. Do not fetch an HTTP geocoder, retain coordinates,
  // or mutate a lot. A city/street-only result or a provider error is not acceptance.
  await expect.poll(async () => {
    const text = (await embedded.locator("body").innerText()).replace(/\s+/gu, " ");
    if (/Сервер не смог обработать запрос|Поиск недоступен|Ничего не найдено/iu.test(text)) return "provider_rejected_or_no_match";
    if (/Тверь/iu.test(text) && /Дарвина[^\d]{0,20}4[\s,]*(?:к(?:орп(?:ус)?\.?)?\s*)2(?!\d)/iu.test(text)) return "exact_building";
    return "no_exact_visible_result";
  }, { timeout: 30_000, message: "Native map must visibly resolve Tver, Darvina 4k2" }).toBe("exact_building");
});
