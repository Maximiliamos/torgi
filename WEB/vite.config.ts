import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { buildMapFrameHtml, MAP_CHANNEL, MAP_PARENT_ORIGIN, validateIsolatedMapOrigin } from "./src/features/map/mapFrameDocument";
import { yandexMapsApiUrl } from "./src/features/map/mapGeometry";

const apiProxyTarget = process.env.VITE_API_PROXY_TARGET || "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react(), {
    name: "isolated-yandex-frame",
    apply: "build",
    writeBundle(options) {
      const enabled = process.env.VITE_YANDEX_ISOLATED_FRAME_ENABLED === "1";
      const origin = validateIsolatedMapOrigin(process.env.VITE_YANDEX_MAP_FRAME_ORIGIN);
      if (enabled && !origin) this.error("An exact, separate HTTPS map origin is required");
      if (enabled && origin) {
        const headersPath = resolve(options.dir || "dist", "_headers");
        const headers = readFileSync(headersPath, "utf8").replace(
          "frame-src https://api-maps.yandex.ru;", "frame-src https://api-maps.yandex.ru " + origin + ";");
        if (!headers.includes("frame-src https://api-maps.yandex.ru " + origin + ";")) this.error("Missing scoped frame CSP");
        writeFileSync(headersPath, headers, "utf8");
      }
      const buildFrame = process.env.VITE_YANDEX_ISOLATED_FRAME_BUILD === "1";
      const key = process.env.VITE_YANDEX_MAPS_API_KEY?.trim();
      if ((enabled || buildFrame) && !key) this.error("Yandex JS API key required for isolated map frame");
      // The regular WEB deployment must not generate or publish the dedicated
      // third-party runtime. Build it separately, explicitly, from the same SHA.
      if (!buildFrame || !key) return;
      const html = buildMapFrameHtml(MAP_CHANNEL, yandexMapsApiUrl(key), MAP_PARENT_ORIGIN);
      const inline = html.match(/<script>([\s\S]*?)<\/script>/)?.[1];
      if (!inline) this.error("Missing isolated map runtime");
      const hash = createHash("sha256").update(inline).digest("base64");
      const csp = [
        "default-src 'none'",
        "script-src 'sha256-" + hash + "' https://api-maps.yandex.ru https://*.api-maps.yandex.ru https://suggest-maps.yandex.ru https://core-renderer-tiles.maps.yandex.net https://yandex.ru https://yastatic.net",
        "style-src 'unsafe-inline' https://api-maps.yandex.ru https://*.api-maps.yandex.ru https://yastatic.net",
        "img-src data: https://api-maps.yandex.ru https://*.api-maps.yandex.ru https://*.maps.yandex.net https://yandex.ru https://yastatic.net",
        "connect-src https://api-maps.yandex.ru https://*.api-maps.yandex.ru https://suggest-maps.yandex.ru https://*.maps.yandex.net https://yandex.ru https://*.taxi.yandex.net",
        "worker-src data: https://api-maps.yandex.ru https://*.api-maps.yandex.ru https://yastatic.net",
        "frame-src https://api-maps.yandex.ru",
        "frame-ancestors " + MAP_PARENT_ORIGIN,
        "base-uri 'none'", "form-action 'none'",
      ].join("; ");
      // Never deploy the third-party SDK document on the authenticated app origin.
      const frameDist = resolve("isolated-map-frame-dist");
      mkdirSync(frameDist, { recursive: true });
      writeFileSync(resolve(frameDist, "map-frame.html"), html, "utf8");
      writeFileSync(resolve(frameDist, "_headers"),
        "/*\n  Referrer-Policy: origin\n  X-Content-Type-Options: nosniff\n  Permissions-Policy: camera=(), microphone=(), geolocation=()\n  Cache-Control: no-store\n  Content-Security-Policy: " + csp + "\n", "utf8");
    },
  }],
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}", "edge-proxy/**/*.test.mjs", "api-proxy/**/*.test.mjs"]
  },
  server: {
    port: 5173,
    proxy: {
      "/api": apiProxyTarget,
      "/health": apiProxyTarget
    }
  }
});
