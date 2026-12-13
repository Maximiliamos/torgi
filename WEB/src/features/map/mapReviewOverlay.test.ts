import { describe, expect, it, vi } from "vitest";
import { MapReviewOverlay, type MapReview } from "./mapReviewOverlay";

describe("personal map review overlay", () => {
  it("does not replace a saved review with a response started before the save", async () => {
    let resolve!: (value: { items: MapReview[] }) => void;
    const load = vi.fn(() => new Promise<{ items: MapReview[] }>(r => { resolve = r; }));
    const publish = vi.fn();
    const overlay = new MapReviewOverlay(load, publish);
    overlay.request([1]);
    await Promise.resolve();
    overlay.commit([{ id: 1, review_status: "rejected" }]);
    resolve({ items: [{ id: 1, review_status: null }] });
    await vi.waitFor(() => expect(publish).toHaveBeenCalledWith([{ id: 1, review_status: "rejected" }]));
    overlay.request([1]);
    expect(load).toHaveBeenCalledTimes(1);
    expect(publish).toHaveBeenLastCalledWith([{ id: 1, review_status: "rejected" }]);
  });

  it("deduplicates adjacent tile requests and batches up to 500 IDs", async () => {
    const load = vi.fn(async (ids: number[]) => ({ items: ids.map(id => ({ id, review_status: "approved" })) }));
    const overlay = new MapReviewOverlay(load, vi.fn());
    overlay.request(Array.from({ length: 600 }, (_, i) => i + 1));
    overlay.request([1, 2, 600, 601]);
    await vi.waitFor(() => expect(load).toHaveBeenCalledTimes(2));
    const requested = load.mock.calls.flatMap(([ids]) => ids);
    expect(requested.length).toBe(601);
    expect(new Set(requested).size).toBe(601);
    expect(load.mock.calls.every(([ids]) => ids.length <= 500)).toBe(true);
  });

  it("refreshes lifecycle even when a review was saved locally", async () => {
    let now = 0;
    const publish = vi.fn();
    const load = vi.fn(async () => ({ items: [{ id: 1, inactive: true, review_status: null }] }));
    const overlay = new MapReviewOverlay(load, publish, () => now);
    overlay.commit([{ id: 1, review_status: "approved" }]);
    now = 60_000;
    overlay.request([1]);
    await vi.waitFor(() => expect(publish).toHaveBeenCalledWith(
      [{ id: 1, inactive: true, review_status: "approved" }],
    ));
  });
});
