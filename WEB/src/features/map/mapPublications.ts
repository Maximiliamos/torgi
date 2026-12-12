import type { MapLot } from "../../lib/api";

export type PublicationGroup = { primaryId: number; lotIds: number[] };
type Candidate = { id: number | string; title?: string };
const CAD = /\b\d{1,2}:\d{1,2}:\d{4,10}:\d+\b/g;
const cadastre = (lot: MapLot) => [...new Set([lot.cadastral_number || "", lot.title].join(" ").match(CAD) || [])].sort();
const area = (title: string) => title.match(/(?:площад(?:ью|ь|и)|пл\.)\s*([\d.,]+)\s*(?:кв|м²)/i)?.[1]?.replace(",", ".");
const unit = (title: string) => title.match(/(?:кладовая|квартира|помещение|гараж|бокс|машино.?место)\s*(?:№\s*)?(\d+[а-яa-z/-]*)(?=$|[\s,.;])/i)?.[1]?.toLowerCase();
const source = (lot: MapLot) => lot.sources?.find(item => item.is_primary)?.source_system || lot.source;

/** Display copies of one sale together; never infer identity from coordinates alone. */
export function sameMapPublication(a: MapLot, b: MapLot): boolean {
  if (!source(a) || !source(b) || source(a) === source(b) || a.is_archived !== b.is_archived) return false;
  const one = cadastre(a), two = cadastre(b);
  if (one.length !== 1 || two.length !== 1 || one[0] !== two[0]) return false;
  if ([a, b].some(lot => /дол[яиюе]|аренд|прав[оа]\s+требован/i.test(lot.title))) return false;
  if (area(a.title) !== area(b.title) || unit(a.title) !== unit(b.title)) return false;
  const p = a.start_price ?? a.current_price, q = b.start_price ?? b.current_price;
  if (p == null || q == null || Math.abs(p - q) > 1) return false;
  const offsets = ["auction_at", "application_deadline"].map(key => {
    const left = a[key as "auction_at"], right = b[key as "auction_at"];
    return left && right ? Date.parse(left) - Date.parse(right) : NaN;
  });
  // Some sources encode Moscow wall time as UTC. Both verified dates must
  // differ by the exact same offset; a nearby date alone is not proof.
  return offsets.every(Number.isFinite) && offsets[0] === offsets[1]
    && [0, 3 * 3600_000].includes(Math.abs(offsets[0]));
}

export function publicationSources(primary: MapLot, details: MapLot[]): MapLot {
  const sources = new Map<string, MapLot["sources"][number]>();
  for (const lot of [primary, ...details]) {
    const items = lot.sources?.length ? lot.sources : [{ processed_lot_id: lot.id,
      source_system: lot.source, external_id: lot.external_id, title: lot.title,
      price: lot.current_price ?? lot.start_price ?? null, url: lot.source_url, is_primary: lot.id === primary.id }];
    for (const item of items) sources.set(`${item.processed_lot_id}|${item.source_system}|${item.external_id}`,
      { ...item, is_primary: item.processed_lot_id === primary.id });
  }
  return { ...primary, sources: [...sources.values()], display_publication_ids: details.map(lot => lot.id) };
}

/** Only inspect coincident candidates, with two bounded workers and shared requests. */
export class MapPublicationResolver {
  private queue: Array<() => Promise<void>> = [];
  private workers = 0;
  private details = new Map<number, Promise<MapLot>>();
  private seen = new Set<string>();
  private proven = new Map<string, PublicationGroup[]>();
  private disposed = false;
  constructor(private load: (id: number) => Promise<MapLot>, private publish: (groups: PublicationGroup[]) => void) {}
  activate() { this.disposed = false; this.drain(); }
  dispose() { this.disposed = true; }
  private detail(id: number) {
    if (!this.details.has(id)) this.details.set(id, new Promise<MapLot>((resolve, reject) => {
      this.queue.push(async () => { try { resolve(await this.load(id)); } catch (error) { reject(error); this.details.delete(id); } });
      this.drain();
    }));
    const result = this.details.get(id)!;
    if (this.details.size > 512) this.details.delete(this.details.keys().next().value!);
    return result;
  }
  private drain() {
    while (!this.disposed && this.workers < 2 && this.queue.length) {
      this.workers++;
      void this.queue.shift()!().finally(() => { this.workers--; this.drain(); });
    }
  }
  async resolve(candidates: Candidate[]) {
    const unique = [...new Map(candidates.map(item => [Number(item.id), item])).values()];
    const ids = unique.map(item => Number(item.id)).sort((a, b) => a - b);
    const key = ids.join(",");
    if (ids.length < 2 || this.disposed) return;
    if (this.seen.has(key)) { this.publish(this.proven.get(key) || []); return; }
    this.seen.add(key);
    if (this.seen.size > 512) { const oldest = this.seen.values().next().value!; this.seen.delete(oldest); this.proven.delete(oldest); }
    const known = unique.map(item => (item.title || "").match(CAD) || []);
    if (known.every(items => items.length === 1) && new Set(known.flat()).size === ids.length) return;
    const results = await Promise.allSettled(ids.map(id => this.detail(id)));
    if (this.disposed) return;
    if (results.some(item => item.status === "rejected")) this.seen.delete(key);
    const groups: MapLot[][] = [];
    for (const result of results) if (result.status === "fulfilled") {
      const group = groups.find(items => items.every(item => sameMapPublication(item, result.value)));
      if (group) group.push(result.value); else groups.push([result.value]);
    }
    const proven = groups.filter(items => items.length > 1).map(items => {
      const primary = items.find(item => source(item) === "torgi.gov.ru") || items.find(item => source(item) !== "bidexpert.ru") || items[0];
      return { primaryId: primary.id, lotIds: items.map(item => item.id) };
    });
    this.proven.set(key, proven);
    this.publish(proven);
  }
}
