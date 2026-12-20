import { describe, expect, it, vi } from "vitest";
import type { MapLot } from "../../lib/api";
import { MapPublicationResolver, publicationSources, sameMapPublication } from "./mapPublications";

const lot = (id: number, patch: Partial<MapLot> = {}) => ({
  id, source: id === 1 ? "bidexpert.ru" : "torgi.gov.ru", external_id: `source:${id}`,
  title: "Нежилое помещение площадью 4,4 кв.м., кадастровый номер 76:23:010101:144018, кладовая 306",
  cadastral_number: "76:23:010101:144018", start_price: 111666.67, current_price: 111666.67,
  auction_at: "2026-12-17T10:00:00Z", application_deadline: "2026-12-14T23:55:00Z",
  is_archived: false, sources: [], source_url: `https://example.test/lot/${id}`,
  publication_identity_key: "a".repeat(64), ...patch,
} as MapLot);

describe("cross-source map publications", () => {
  it("collapses two independently resolved mirrors with the official sale", async () => {
    const data = [
      lot(1, { publication_target_id: 3, publication_identity_key: null }),
      lot(2, { source: "lot-online.ru", publication_target_id: 3 }),
      lot(3, { publication_identity_key: null }),
      lot(4, { source: "bidexpert.ru", publication_target_id: 5, publication_identity_key: null }),
    ];
    const publish = vi.fn();
    const resolver = new MapPublicationResolver(async id => data[id - 1], publish);
    await resolver.resolve(data);
    expect(publish).toHaveBeenCalledWith([{primaryId: 3, lotIds: [1, 2, 3]}]);
    expect(publicationSources(data[2], data).sources).toHaveLength(3);
    expect(sameMapPublication(data[0], data[3])).toBe(false);
    expect(sameMapPublication(data[0], { ...data[3], publication_target_id: 3 })).toBe(true);
  });
  it("never guesses identity from matching cadastral, price and a three-hour offset", () => {
    expect(sameMapPublication(lot(1, {publication_identity_key: null, start_price: 111667,
      auction_at: "2026-12-17T07:00:00Z", application_deadline: "2026-12-14T20:55:00Z"}),
    lot(2, {publication_identity_key: null}))).toBe(false);
  });
  it("recognizes exact server-side identity regardless of a missing display clock", () => {
    expect(sameMapPublication(lot(1), lot(2, {application_deadline: null}))).toBe(true);
  });
  it.each([
    { publication_identity_key: "b".repeat(64) }, { publication_identity_key: null },
    { publication_identity_key: "same-CAD" }, { source: "bidexpert.ru" }, { is_archived: true },
  ])("keeps unmatched sales separate: %j", patch => {
    expect(sameMapPublication(lot(1), lot(2, patch))).toBe(false);
  });
  it("does not attach a former display group if fresh details disagree", () => {
    const group = publicationSources(lot(2), [lot(1, {publication_identity_key: "b".repeat(64)})]);
    expect(group.sources.map(source => source.processed_lot_id)).toEqual([2]);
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

describe("sale history at a point", () => {
  const stage = (id: number, date: string, price: string, source = "torgi-russia.ru") =>
    lot(id, { source, publication_identity_key: null, start_price: Number(price), current_price: Number(price),
      description: "Квартира трехкомнатная с кадастровым номером 76:23:041702:326 общей площадью 76,5 кв. м, г. Ярославль",
      sale_evidence: { assets: ["76:23:041702:326"], gis: null, deadline: date, auction: null, price } });
  const first = stage(10, "2026-10-20T10:00", "9100000");
  const second = stage(11, "2026-12-08T10:00", "8190000");
  it("uses the last round, preserves previous dates, links and prices", async () => {
    const publish = vi.fn();
    const resolver = new MapPublicationResolver(async id => id === 10 ? first : second, publish);
    await resolver.resolve([second, first]);
    expect(publish).toHaveBeenCalledWith([{primaryId: 11, lotIds: [10, 11]}]);
    const card = publicationSources(second, [first]);
    expect(card.current_price).toBe(8190000);
    expect(card.sources.map(row => [row.price, row.round_deadline])).toEqual([
      [8190000, "2026-12-08T10:00"], [9100000, "2026-10-20T10:00"],
    ]);
  });
  it("keeps other property, shares and sale rights separate", () => {
    expect(sameMapPublication(first, { ...second, sale_evidence: { ...second.sale_evidence!, assets: ["76:23:041702:327"] } })).toBe(false);
    for (const title of ["1/2 доли квартиры", "Право аренды квартиры"]) {
      expect(sameMapPublication(first, { ...second, title })).toBe(false);
    }
  });
  it("requires a verified link for indistinguishable GIS catalogue copies", () => {
    const bid = stage(12, "2026-12-08T10:00", "8190000", "bidexpert.ru");
    const gis = stage(13, "2026-12-08T10:00", "8190000", "torgi.gov.ru");
    gis.sale_evidence!.gis = "21000002970000001145_1";
    expect(sameMapPublication(bid, gis)).toBe(false);
    bid.sale_evidence!.gis = "21000002970000001145_2";
    expect(sameMapPublication(bid, gis)).toBe(false);
    bid.sale_evidence!.gis = gis.sale_evidence!.gis;
    expect(sameMapPublication(bid, gis)).toBe(true);
  });
});

it("requires the same assets, price and lot within a verified procedure", () => {
  const evidence = { assets: ["76:23:010101:144018"], procedure: "mets:123", lot_number: "1",
    price: "100000", deadline: "2027-01-21T10:00", auction: null, gis: null };
  const a = lot(1, { source: "fedresurs.ru", title: "Здание", description: "Здание", sale_evidence: evidence, publication_identity_key: null });
  const b = lot(2, { source: "m-ets.ru", title: "Лот", description: "Лот", sale_evidence: evidence, publication_identity_key: null });
  expect(sameMapPublication(a, b)).toBe(true);
  for (const change of [{ assets: ["76:23:010101:144019"] }, { lot_number: "2" }, { price: "90000" }, { procedure: "mets:124" }]) {
    expect(sameMapPublication(a, { ...b, sale_evidence: { ...evidence, ...change } })).toBe(false);
  }
});
