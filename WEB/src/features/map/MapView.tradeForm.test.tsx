import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

vi.mock("../../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../../lib/api")>();
  return {
    ...original,
    fetchCurrentMapDataset: vi.fn(),
    fetchCurrentUser: vi.fn(),
    fetchMapLotDetail: vi.fn(),
    fetchProcedure: vi.fn(),
    fetchMapReviewStatuses: vi.fn().mockResolvedValue({ items: [] }),
    fetchMapLotsSWR: vi.fn(),
    fetchMapTile: vi.fn(),
    fetchOperationsProgress: vi.fn(),
    pauseGeocoding: vi.fn(),
    resumeGeocoding: vi.fn(),
    fetchRegions: vi.fn(),
    fetchMapSourceOptions: vi.fn(),
    searchCadastre: vi.fn(),
    setReviewStatus: vi.fn(),
  };
});

import { fetchCurrentMapDataset, fetchCurrentUser, fetchMapLotDetail, fetchProcedure, fetchMapTile,
  fetchOperationsProgress, fetchRegions, fetchMapSourceOptions, type MapDataset, type MapLot } from "../../lib/api";
import { MapView } from "./MapView";

function sendViewport(
  frame: HTMLIFrameElement,
  bounds: [number, number, number, number] = [37.4, 55.6, 37.9, 55.9],
  zoom = 10,
) {
  const match = frame.srcdoc.match(/const channel=("[^"]+")/);
  if (!match) throw new Error("Map iframe channel was not found");
  window.dispatchEvent(new MessageEvent("message", {
    source: frame.contentWindow,
    data: {
      type: "bankrotai-viewport",
      channel: JSON.parse(match[1]) as string,
      bounds,
      zoom,
    },
  }));
}

const dataset = (version: string): MapDataset => ({
  version,
  point_count: 100,
  tile_count: 20,
  max_zoom: 14,
  point_zoom: 12,
  published_at: "2026-09-06T00:00:00",
});

const mapLot = (id: number, reviewStatus: string | null = null): MapLot => ({
  id,
  external_id: `lot-${id}`,
  title: `Лот ${id}`,
  description: "Описание",
  address: "Москва",
  cadastral_number: null,
  category: "real_estate",
  region: "Москва",
  status: "active",
  is_archived: false,
  review_status: reviewStatus,
  current_price: 1_000_000,
  minimum_price: null,
  price_observed_at: null,
  next_interval_price: null,
  next_price_reduction_at: null,
  lat: 55.6,
  lon: 37.4,
  geometry: null,
  confidence: "high",
  source: "test",
  source_name: "Test",
  source_url: null,
  gis_torgi_url: null,
  etp_url: null,
  torgi_russia_url: null,
  image_url: null,
  image_urls: [],
  procedure_number: null,
  application_deadline: null,
  auction_at: null,
  sources: [],
});

function sendMapMessage(frame: HTMLIFrameElement, type: string, payload: Record<string, unknown> = {}) {
  const match = frame.srcdoc.match(/const channel=("[^"]+")/);
  if (!match) throw new Error("Map iframe channel was not found");
  window.dispatchEvent(new MessageEvent("message", {
    source: frame.contentWindow,
    data: { type, channel: JSON.parse(match[1]) as string, ...payload },
  }));
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchCurrentUser).mockResolvedValue({ id: 1, username: "reader", role: "reader" });
  vi.mocked(fetchRegions).mockResolvedValue([]);
  vi.mocked(fetchCurrentMapDataset).mockResolvedValue(dataset("trade-form-selection"));
});
afterEach(cleanup);

it("requests trade form only for the exact selected primary publication", async () => {
    vi.mocked(fetchMapSourceOptions).mockResolvedValue({items: []});
    vi.mocked(fetchOperationsProgress).mockResolvedValue({sync: null, geocoding: {total: 0, geocoded: 0, remaining: 0, terminal_failures: 0, percent: 0, task: null}});
    vi.mocked(fetchMapLotDetail).mockImplementation(async id => ({ ...mapLot(id), sources: [{
      processed_lot_id: id, source_system: "test", external_id: `lot-${id}`, title: `lot ${id}`, price: 1000, url: null, is_primary: true
    }] }));
    vi.mocked(fetchProcedure).mockResolvedValue({trade_type: "COMPETITION", trade_type_verified: true});
    vi.mocked(fetchMapTile).mockResolvedValue({ features: [
      {kind: "lot", id: 1, lat: 55.6, lon: 37.4}, {kind: "lot", id: 2, lat: 55.61, lon: 37.41},
    ] });
    render(<MapView refreshToken={0}/>);
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    act(() => sendMapMessage(frame, "bankrotai-ready"));
    act(() => sendViewport(frame, [37.4, 55.6, 37.41, 55.61], 10));
    await waitFor(() => expect(fetchMapTile).toHaveBeenCalled());
    expect(fetchProcedure).not.toHaveBeenCalled();
    act(() => sendMapMessage(frame, "bankrotai-select", { lotId: 1 }));
    expect(await screen.findByText("Конкурс", { exact: true })).toBeInTheDocument();
    expect(fetchProcedure).toHaveBeenCalledExactlyOnceWith(1);
  });
