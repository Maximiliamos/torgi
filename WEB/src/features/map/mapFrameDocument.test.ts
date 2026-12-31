import { describe, expect, it } from "vitest";
import { buildMapFrameHtml, isolatedMapFrameUrl, MAP_CHANNEL, MAP_PARENT_ORIGIN, validateIsolatedMapOrigin } from "./mapFrameDocument";

const MAP_FRAME_ORIGIN = "https://map.example";

describe("isolated native map origin", () => {
  it("is disabled unless explicitly enabled on the canonical parent", () => {
    expect(isolatedMapFrameUrl(undefined, MAP_PARENT_ORIGIN)).toBeNull();
    expect(isolatedMapFrameUrl("0", MAP_PARENT_ORIGIN)).toBeNull();
    expect(isolatedMapFrameUrl("1", MAP_FRAME_ORIGIN)).toBeNull();
    expect(isolatedMapFrameUrl("1", "https://untrusted.example")).toBeNull();
    expect(isolatedMapFrameUrl("1", MAP_PARENT_ORIGIN)).toBeNull();
    expect(isolatedMapFrameUrl("1", MAP_PARENT_ORIGIN, MAP_FRAME_ORIGIN)).toBe(MAP_FRAME_ORIGIN + "/map-frame.html");
    expect(isolatedMapFrameUrl("0", MAP_PARENT_ORIGIN, MAP_FRAME_ORIGIN)).toBeNull();
    expect(isolatedMapFrameUrl("1", "https://untrusted.example", MAP_FRAME_ORIGIN)).toBeNull();
    for (const bad of ["http://map.example", "https://*.example", "https://user@map.example", "https://map.example/", "https://map.example?q=1", "https://map.example#hash", "https://map.example:8443", "https://sterdez.online", "https://api.sterdez.online", "https://bankrotai.pages.dev", "https://127.0.0.1"]) {
      expect(validateIsolatedMapOrigin(bad), bad).toBeNull();
    }
  });
  it("scopes origin policy and both message directions to the isolated document", () => {
    const sdk = "https://api-maps.yandex.ru/test";
    const ordinary = buildMapFrameHtml(MAP_CHANNEL, sdk);
    const isolated = buildMapFrameHtml(MAP_CHANNEL, sdk, MAP_PARENT_ORIGIN);
    expect(ordinary).not.toContain('name="referrer"');
    expect(isolated).toContain('<meta name="referrer" content="origin">');
    expect(isolated).toContain('const parentOrigin="' + MAP_PARENT_ORIGIN + '"');
    expect(isolated).toContain("event.source!==parent||(parentOrigin&&event.origin!==parentOrigin)");
    expect(isolated).toContain("parent.postMessage({type,channel,...payload},parentOrigin||'*')");
    expect(isolated).toContain("control.search(address)");
    expect(isolated).not.toContain("ymaps.geocode(");
  });
});
