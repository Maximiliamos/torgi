import type { MapLot } from "../../lib/api";
import { compareSales } from "./mapSaleRelation";

export type PublicationGroup = { primaryId: number; lotIds: number[] };
type Candidate = { id: number | string; title?: string };
const CAD = /\b\d{1,2}:\d{1,2}:\d{4,10}:\d+\b/g;
const source = (lot: MapLot) => lot.sources?.find(item => item.is_primary)?.source_system || lot.source;
const SALE_KEY = /^[a-f0-9]{64}$/;

function pointsTo(mirror: MapLot, native: MapLot): boolean {
  const target = mirror.publication_target_id;
  return target != null && target > 0 &&
    (target === native.id || target === native.publication_target_id ||
      !!native.sources?.some(item => item.processed_lot_id === target));
}

/** Keep map grouping separate from persistent source identity and sale timing. */
export function sameMapPublication(a: MapLot, b: MapLot): boolean {
  if (a.id === b.id || !source(a) || !source(b) || a.is_archived !== b.is_archived) return false;
  const relation = compareSales(a, b);
  if (relation !== "unknown") return relation !== "separate";
  const key = a.publication_identity_key;
  const sharedTarget = !!a.publication_target_id && a.publication_target_id === b.publication_target_id;
  return (source(a) !== source(b) || sharedTarget)
    && (pointsTo(a, b) || pointsTo(b, a) ||
      (typeof key === "string" && SALE_KEY.test(key) && key === b.publication_identity_key));
}

export function publicationSources(primary: MapLot, details: MapLot[]): MapLot {
  const sources = new Map<string, MapLot["sources"][number]>();
  const proven = details.filter(lot => sameMapPublication(primary, lot));
  const history = proven.some(lot => compareSales(primary, lot) === "repeat");
  const rounds = [primary, ...proven];
  if (history) rounds.sort((a, b) => (b.sale_evidence?.deadline || "").localeCompare(a.sale_evidence?.deadline || ""));
  for (const lot of rounds) {
    const items = lot.sources?.length ? lot.sources : [{ processed_lot_id: lot.id,
      source_system: lot.source, external_id: lot.external_id, title: lot.title,
      price: lot.current_price ?? lot.start_price ?? null, url: lot.source_url, is_primary: lot.id === primary.id }];
    for (const item of items) {
      const key = `${item.processed_lot_id}|${item.source_system}|${item.external_id}`;
      if (!sources.has(key) || item.processed_lot_id === lot.id) sources.set(key,
        { ...item, is_primary: item.processed_lot_id === primary.id,
          round_deadline: history ? lot.sale_evidence?.deadline : null });
    }
  }
  const images = [...new Set([primary, ...proven].flatMap(lot =>
    lot.image_urls?.length ? lot.image_urls : lot.image_url ? [lot.image_url] : []))];
  return { ...primary, image_urls: images, image_url: images[0] ?? null,
    sources: [...sources.values()], display_publication_ids: proven.map(lot => lot.id) };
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
  groupsForPoint(ids: number[]) {
    return this.proven.get([...new Set(ids)].sort((a, b) => a - b).join(","));
  }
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
      const history = items.some(item => compareSales(items[0], item) === "repeat");
      const latest = history ? items.map(item => item.sale_evidence?.deadline || "").sort().pop() : null;
      const choices = latest ? items.filter(item => item.sale_evidence?.deadline === latest) : items;
      const primary = choices.find(item => source(item) === "torgi.gov.ru") ||
        choices.find(item => !["bidexpert.ru", "torgi-russia.ru", "fedresurs.ru"].includes(source(item))) || choices[0];
      return { primaryId: primary.id, lotIds: items.map(item => item.id) };
    });
    this.proven.set(key, proven);
    this.publish(proven);
  }
}
