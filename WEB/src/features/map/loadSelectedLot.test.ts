import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, fetchMapLotDetail, type MapLot } from "../../lib/api";
import { loadSelectedLot } from "./loadSelectedLot";

vi.mock("../../lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../lib/api")>(),
  fetchMapLotDetail: vi.fn(),
}));

const lot = (id: number): MapLot => ({
  id, external_id: String(id), title: `lot ${id}`, description: "", address: null,
  cadastral_number: null, category: "real_estate", region: null, status: "active",
  is_archived: false, review_status: null, current_price: null, minimum_price: null,
  price_observed_at: null, next_interval_price: null, next_price_reduction_at: null,
  lat: null, lon: null, geometry: null, confidence: "high", source: "test",
  source_name: "Test", source_url: null, gis_torgi_url: null, etp_url: null,
  torgi_russia_url: null, image_url: null, image_urls: [], procedure_number: null,
  application_deadline: null, auction_at: null, sources: [],
});
const flush = () => vi.advanceTimersByTimeAsync(0);

describe("selected map-card cancellation", () => {
  const request = vi.mocked(fetchMapLotDetail);
  beforeEach(() => {
    vi.useFakeTimers();
    request.mockReset();
  });
  afterEach(() => vi.useRealTimers());

  it("aborts the first detail request and never displays a late primary result", async () => {
    let finish!: (value: MapLot) => void;
    request.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    const display = vi.fn(), error = vi.fn(), loading = vi.fn();
    const cancel = loadSelectedLot(1, [], display, error, loading);
    const signal = request.mock.calls[0][2];
    cancel();
    expect(signal?.aborted).toBe(true);
    finish(lot(1));
    await flush();
    expect(display).not.toHaveBeenCalled();
    expect(error).not.toHaveBeenCalled();
    expect(loading).not.toHaveBeenCalled();
  });

  it("aborts the last grouping read and suppresses a late response", async () => {
    let finish!: (value: MapLot) => void;
    request.mockResolvedValueOnce(lot(1))
      .mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(lot(3));
    const display = vi.fn(), error = vi.fn(), loading = vi.fn();
    const cancel = loadSelectedLot(1, [1, 2], display, error, loading);
    await flush();
    expect(display).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith(2, "grouping", request.mock.calls[0][2]);
    cancel();
    expect(request.mock.calls[1][2]?.aborted).toBe(true);
    const next = loadSelectedLot(3, [3], display, error, loading);
    await flush();
    finish(lot(2)); // transport may have completed just as the old card was closed
    await flush();
    expect(display.mock.calls.map(([value]) => value.id)).toEqual([1, 3]);
    expect(error).not.toHaveBeenCalled();
    expect(loading).toHaveBeenCalledTimes(1);
    next();
  });

  it("cancels the scheduled 429 retry when selection changes", async () => {
    request.mockRejectedValueOnce(new ApiError("Rate limit exceeded", 429, 60));
    const display = vi.fn(), error = vi.fn(), loading = vi.fn();
    const cancel = loadSelectedLot(1, [1], display, error, loading);
    await flush();
    expect(vi.getTimerCount()).toBe(1);
    cancel();
    await flush();
    expect(vi.getTimerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(request).toHaveBeenCalledTimes(1);
    expect(display).not.toHaveBeenCalled();
    expect(loading).not.toHaveBeenCalled();
  });

  it("honors Retry-After once for the current card", async () => {
    request.mockRejectedValue(new ApiError("Rate limit exceeded", 429, 2));
    const display = vi.fn(), error = vi.fn(), loading = vi.fn();
    const cancel = loadSelectedLot(1, [], display, error, loading);
    await flush();
    await vi.advanceTimersByTimeAsync(1999);
    expect(request).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(request).toHaveBeenCalledTimes(2);
    expect(error).toHaveBeenLastCalledWith(expect.stringContaining("Rate limit exceeded"));
    expect(loading).toHaveBeenCalledWith(false);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(request).toHaveBeenCalledTimes(2);
    cancel();
  });
});
