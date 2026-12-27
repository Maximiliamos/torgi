import { expect, test } from "@playwright/test";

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
  const map = page.frameLocator('iframe[title="Яндекс.Карта лотов"]');
  await expect(map.locator("#hint")).toBeHidden({ timeout: 30_000 });
  const input = map.getByRole("textbox");
  await expect(input).toHaveCount(1, { timeout: 15_000 });
  await input.fill("г. Тверь, ул. Дарвина, д. 4, корп. 2");
  await input.press("Enter");
  // Only inspect visible native UI. Do not fetch an HTTP geocoder, retain coordinates,
  // or mutate a lot. A city/street-only result or a provider error is not acceptance.
  await expect.poll(async () => {
    const text = (await map.locator("body").innerText()).replace(/\s+/gu, " ");
    if (/Сервер не смог обработать запрос|Поиск недоступен|Ничего не найдено/iu.test(text)) return "provider_rejected_or_no_match";
    if (/Тверь/iu.test(text) && /Дарвина[^\d]{0,20}4[\s,]*(?:к(?:орп(?:ус)?\.?)?\s*)2(?!\d)/iu.test(text)) return "exact_building";
    return "no_exact_visible_result";
  }, { timeout: 30_000, message: "Native map must visibly resolve Tver, Darvina 4k2" }).toBe("exact_building");
});
