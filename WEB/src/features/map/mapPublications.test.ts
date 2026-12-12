import { describe, expect, it, vi } from "vitest";
import type { MapLot } from "../../lib/api";
import { MapPublicationResolver, publicationSources, sameMapPublication } from "./mapPublications";

const lot = (id: number, patch: Partial<MapLot> = {}) => ({
  id, source: id === 1 ? "bidexpert.ru" : "torgi.gov.ru", external_id: `source:${id}`,
  title: "Нежилое помещение площадью 4,4 кв.м., кадастровый номер 76:23:010101:144018, кладовая 306",
  cadastral_number: "76:23:010101:144018", start_price: 111666.67, current_price: 111666.67,
  auction_at: "2026-12-17T10:00:00Z", application_deadline: "2026-12-14T23:55:00Z",
  is_archived: false, sources: [], source_url: `https://example.test/lot/${id}`, ...patch,
} as MapLot);

describe("cross-source map publications", () => {
  it("recognizes the reported rounded-price copy with a consistent Moscow time offset", () => {
    expect(sameMapPublication(lot(1, {start_price: 111667, current_price: null,
      auction_at: "2026-12-17T07:00:00Z", application_deadline: "2026-12-14T20:55:00Z"}), lot(2))).toBe(true);
  });
  it.each([
    { cadastral_number: "76:23:010101:111", title: "Помещение площадью 4,4 кв.м. 76:23:010101:111" },
    { title: "Нежилое помещение площадью 5,4 кв.м., кладовая 306" },
    { title: "Нежилое помещение площадью 4,4 кв.м., кладовая 307" },
    { title: "1/2 доля в праве на нежилое помещение площадью 4,4 кв.м., кладовая 306" },
    { source: "bidexpert.ru" }, { start_price: 120000 },
    { auction_at: "2027-01-17T10:00:00Z" }, { application_deadline: null },
    { auction_at: "2026-12-17T07:00:00Z" },
  ])("keeps different sales/units separate: %j", patch => {
    expect(sameMapPublication(lot(1), lot(2, patch))).toBe(false);
  });
  it("preserves source links and their independent record IDs", () => {
    const merged = publicationSources(lot(2), [lot(1)]);
    expect(merged.sources.map(item => item.processed_lot_id)).toEqual([2, 1]);
    expect(merged.sources.map(item => item.is_primary)).toEqual([true, false]);
  });
  it("deduplicates requests, replays a proven group after iframe restart and ignores distinct cadastral objects", async () => {
    const load = vi.fn(async (id: number) => lot(id)), publish = vi.fn();
    const resolver = new MapPublicationResolver(load, publish);
    await resolver.resolve([{id: 1}, {id: 2}]);
    expect(publish).toHaveBeenLastCalledWith([{primaryId: 2, lotIds: [1, 2]}]);
    await resolver.resolve([{id: 2}, {id: 1}]);
    expect(load).toHaveBeenCalledTimes(2);
    expect(publish).toHaveBeenCalledTimes(2);
    await resolver.resolve([{id: 3, title: "76:23:010101:1"}, {id: 4, title: "76:23:010101:2"}]);
    expect(load).toHaveBeenCalledTimes(2);
  });
  it("bounds concurrent detail requests and keeps a failed candidate visible", async () => {
    const pending: Array<() => void> = [];
    let active = 0, peak = 0;
    const load = vi.fn((id: number) => new Promise<MapLot>((resolve, reject) => {
      active++; peak = Math.max(peak, active);
      pending.push(() => {active--; if (id === 3) reject(new Error("unavailable")); else resolve(lot(id));});
    }));
    const publish = vi.fn(), resolver = new MapPublicationResolver(load, publish);
    const result = resolver.resolve([{id: 1}, {id: 2}, {id: 3}]);
    expect(load).toHaveBeenCalledTimes(2);
    pending.shift()!(); await vi.waitFor(() => expect(load).toHaveBeenCalledTimes(3));
    pending.splice(0).forEach(finish => finish()); await result;
    expect(peak).toBe(2);
    expect(publish).toHaveBeenLastCalledWith([{primaryId: 2, lotIds: [1, 2]}]);
  });
});
