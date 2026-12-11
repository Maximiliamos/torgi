export type MapReview = { id: number; review_status: string | null };

/** Personal data stays in this map instance; public tile caches stay anonymous. */
export class MapReviewOverlay {
  private cache = new Map<number, { item: MapReview; at: number }>();
  private saved = new Map<number, MapReview>();
  private pending = new Set<number>();
  private queued = new Set<number>();
  private workers = 0;

  constructor(
    private load: (ids: number[]) => Promise<{ items: MapReview[] }>,
    private publish: (items: MapReview[]) => void,
    private now: () => number = Date.now,
  ) {}

  commit(items: MapReview[]) {
    for (const item of items) {
      this.saved.set(item.id, item);
      this.cache.set(item.id, { item, at: this.now() });
    }
  }

  request(ids: number[]) {
    const cached: MapReview[] = [];
    for (const id of new Set(ids)) {
      const saved = this.saved.get(id);
      const entry = this.cache.get(id);
      if (saved || (entry && this.now() - entry.at < 30_000)) {
        cached.push(saved || entry!.item);
      } else if (!this.queued.has(id)) {
        this.pending.add(id);
        this.queued.add(id);
      }
    }
    if (cached.length) this.publish(cached);
    // Let concurrently arriving tiles join one batch instead of making a GET
    // for every tile, but do not wait for the slowest visible tile to finish.
    queueMicrotask(() => {
      while (this.pending.size && this.workers < 2) void this.drain();
    });
  }

  private async drain() {
    this.workers++;
    try {
      while (this.pending.size) {
        const ids = [...this.pending].slice(0, 500);
        ids.forEach(id => this.pending.delete(id));
        try {
          const response = await this.load(ids);
          const requested = new Set(ids);
          const items = response.items.filter(item => requested.has(item.id)).map(item => this.saved.get(item.id) || item);
          items.forEach(item => this.cache.set(item.id, { item, at: this.now() }));
          this.publish(items);
        } catch {
          // Keep the map usable and let a later viewport retry the overlay.
        } finally {
          ids.forEach(id => this.queued.delete(id));
        }
      }
    } finally {
      this.workers--;
    }
  }
}
