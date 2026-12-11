import { afterEach, describe, expect, it, vi } from "vitest";
import { PUBLIC_MAP_TILE_WAIT_MS, withTileDeadline } from "./mapTileDeadline";

afterEach(() => vi.useRealTimers());
describe("public map latency budget", () => {
  it("starts fallback after the budget even when public storage never responds", async () => {
    vi.useFakeTimers();
    const fallback = vi.fn().mockResolvedValue("api tile");
    const result = withTileDeadline(new Promise<string>(() => undefined)).catch(fallback);
    await vi.advanceTimersByTimeAsync(PUBLIC_MAP_TILE_WAIT_MS - 1);
    expect(fallback).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(await result).toBe("api tile");
    expect(fallback).toHaveBeenCalledTimes(1);
  });

  it("uses a fast public tile directly and clears its timer", async () => {
    vi.useFakeTimers();
    expect(await withTileDeadline(Promise.resolve("public tile"))).toBe("public tile");
    expect(vi.getTimerCount()).toBe(0);
  });
});
