import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

describe("production security headers", () => {
  it("allows the Cloudflare Web Analytics resources injected at the edge", () => {
    const headers = readFileSync(join(process.cwd(), "public", "_headers"), "utf8");

    expect(headers).toContain("script-src 'self'");
    expect(headers).toContain("'sha256-zGI79vB+L7RhLmTM3omvNCjgXKnyjyWdF9oSBtoeQfw='");
    expect(headers).toContain("https://static.cloudflareinsights.com");
    expect(headers).toContain("connect-src 'self' https://cloudflareinsights.com");
    expect(headers).toMatch(
      /script-src[^;]*https:\/\/core-renderer-tiles\.maps\.yandex\.net[^;]*;/,
    );
    expect(headers).not.toMatch(/script-src[^;]*https:\/\/\*\.maps\.yandex\.net/);
  });
  it("allows only scoped gallery paths on Torgi Russia and GIS Torgi", () => {
    const headers = readFileSync(join(process.cwd(), "public", "_headers"), "utf8");
    const imageSources = headers.match(/img-src ([^;]+);/)?.[1].split(/\s+/);

    expect(imageSources).toContain("https://xn----etbpba5admdlad.xn--p1ai/pictures/");
    expect(imageSources).toContain("https://torgi.gov.ru/new/image-preview/v1/");
    expect(imageSources).not.toContain("https://xn----etbpba5admdlad.xn--p1ai");
    expect(imageSources).not.toContain("https://torgi.gov.ru");
  });
});
