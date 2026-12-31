import { expect, test } from "@playwright/test";
import { buildMapFrameHtml, MAP_CHANNEL, MAP_PARENT_ORIGIN } from "../src/features/map/mapFrameDocument";

declare const pending: unknown[];

const MAP_FRAME_ORIGIN = "https://map.example";

test("isolated cross-origin map sends only its legitimate origin and cannot read the parent", async ({ page }) => {
  const provider = "https://api-maps.yandex.ru";
  const requests = new Map<string, string | null>();
  await page.route(MAP_PARENT_ORIGIN + "/private?example=secret", route => route.fulfill({
    contentType: "text/html",
    headers: { "referrer-policy": "no-referrer" },
    body: '<iframe sandbox="allow-scripts allow-same-origin" src="' + MAP_FRAME_ORIGIN + '/map-frame.html"></iframe><img src="' + provider + '/parent.gif">',
  }));
  await page.route(MAP_FRAME_ORIGIN + "/map-frame.html", route => route.fulfill({
    contentType: "text/html",
    headers: { "referrer-policy": "origin" },
    body: buildMapFrameHtml(MAP_CHANNEL, provider + "/test-sdk.js", MAP_PARENT_ORIGIN),
  }));
  await page.route(provider + "/**", async route => {
    const path = new URL(route.request().url()).pathname;
    requests.set(path, (await route.request().allHeaders()).referer ?? null);
    // Synthetic SDK fixture only: do not contact Yandex or use a real API key.
    await route.fulfill({ contentType: "application/javascript", body: path === "/test-sdk.js" ? `
      let blocked = false;
      try { void parent.document.body; } catch { blocked = true; }
      const mark = document.createElement("script");
      mark.src = "${provider}/search.js";
      document.head.append(mark);
      window.parentReadBlocked = blocked;
    ` : "" });
  });
  await page.goto(MAP_PARENT_ORIGIN + "/private?example=secret");
  await expect.poll(() => requests.get("/test-sdk.js")).toBe(MAP_FRAME_ORIGIN + "/");
  await expect.poll(() => requests.get("/search.js")).toBe(MAP_FRAME_ORIGIN + "/");
  await expect.poll(() => requests.get("/parent.gif")).toBeNull();
  const frame = page.frames().find(value => value.url() === MAP_FRAME_ORIGIN + "/map-frame.html");
  expect(frame).toBeDefined();
  expect(await frame!.evaluate(() => (window as unknown as { parentReadBlocked: boolean }).parentReadBlocked)).toBe(true);
  expect(await frame!.evaluate(() => window.origin)).toBe(MAP_FRAME_ORIGIN);
  // The mock SDK never marks the map ready, so valid commands queue.
  await frame!.evaluate(channel => {
    window.dispatchEvent(new MessageEvent("message", {
      source: parent, origin: "https://untrusted.example", data: { type: "resume", channel },
    }));
  }, MAP_CHANNEL);
  expect(await frame!.evaluate(() => pending.length)).toBe(0);
  await page.evaluate(({ channel, origin }) => {
    document.querySelector("iframe")!.contentWindow!.postMessage({ type: "resume", channel }, origin);
  }, { channel: MAP_CHANNEL, origin: MAP_FRAME_ORIGIN });
  await expect.poll(() => frame!.evaluate(() => pending.length)).toBe(1);
});
