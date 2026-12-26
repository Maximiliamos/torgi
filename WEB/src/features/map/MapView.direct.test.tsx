import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../../lib/api")>();
  return {
    ...original,
    fetchCurrentMapDataset: vi.fn(),
    fetchCurrentUser: vi.fn(),
    fetchMapLotDetail: vi.fn(),
    fetchMapLotsSWR: vi.fn(),
    fetchMapTile: vi.fn(),
    fetchYandexMapTile: vi.fn(),
    fetchPublicYandexMapTile: vi.fn(),
    fetchPublicYandexMapBundleTile: vi.fn(),
    fetchFilteredYandexMapTile: vi.fn(),
    fetchMapReviewStatuses: vi.fn(),
    fetchOperationsProgress: vi.fn(),
    fetchRegions: vi.fn(),
    fetchMapSourceOptions: vi.fn(),
    setReviewStatus: vi.fn(),
  };
});

vi.mock("../../lib/lotIssueReportApi", () => ({
  reportLotIssue: vi.fn(),
}));

import {
  ApiError,
  fetchCurrentMapDataset,
  fetchCurrentUser,
  fetchMapLotDetail,
  fetchMapLotsSWR,
  fetchMapTile,
  fetchYandexMapTile,
  fetchPublicYandexMapTile,
  fetchPublicYandexMapBundleTile,
  fetchFilteredYandexMapTile,
  fetchMapReviewStatuses,
  fetchOperationsProgress,
  fetchRegions,
  fetchMapSourceOptions,
  setReviewStatus,
  type MapDataset,
  type YandexMapTilePayload,
} from "../../lib/api";
import { reportLotIssue } from "../../lib/lotIssueReportApi";

function channelFrom(frame: HTMLIFrameElement) {
  const match = frame.srcdoc.match(/const channel=("[^"]+")/);
  if (!match) throw new Error("Map iframe channel was not found");
  return JSON.parse(match[1]) as string;
}

function send(frame: HTMLIFrameElement, type: string, payload: Record<string, unknown> = {}) {
  window.dispatchEvent(new MessageEvent("message", {
    source: frame.contentWindow,
    data: { type, channel: channelFrom(frame), ...payload },
  }));
}

const emptyPayload: YandexMapTilePayload = {
  type: "FeatureCollection",
  features: [],
};

const dataset: MapDataset = {
  version: "direct-v1",
  point_count: 123,
  tile_count: 456,
  max_zoom: 14,
  point_zoom: 12,
  published_at: "2026-09-24T16:00:00",
  bootstrap_zoom: 7,
  bootstrap_center: [57.6261, 39.8845],
  bootstrap_tiles: [{
    z: 7,
    x: 78,
    y: 39,
    etag: "bootstrap",
    payload: emptyPayload,
  }],
  tile_source: "regru-s3",
  tile_base_url: "https://storage.example.test/public/datasets/direct-v1/tiles",
};

describe("direct Yandex tile transport", () => {
  it("shows a verified public-offer period without inventing an auction date", async () => {
    const { auctionTimingText } = await import("./MapView");
    const lot = { auction_at: null, application_start_at: "2026-12-01T10:00:00+03:00",
      application_deadline: "2026-12-15T18:00:00+03:00", auction_timing_kind: "public_offer" as const };
    expect(auctionTimingText(lot)).toContain("Публичное предложение: заявки с");
    expect(auctionTimingText(lot)).toContain("15.12.2026");
    expect(auctionTimingText({ ...lot, auction_timing_kind: "sealed_bids",
      result_at: "2027-01-18T10:00:00+03:00" })).toBe("Закрытая подача ценовых предложений");
    expect(auctionTimingText({ ...lot, auction_timing_kind: "minimum_price" })).toBe("Продажа по минимально допустимой цене");
    expect(auctionTimingText({ ...lot, auction_timing_kind: "direct_sale" })).toBe("Прямая продажа");
    expect(auctionTimingText({ ...lot, auction_timing_kind: "auction" })).toBe("");
    expect(auctionTimingText({ ...lot, auction_timing_kind: "competition",
      application_deadline: "2001-12-27T18:59:00+03:00" })).toContain("приём заявок завершён");
    expect(auctionTimingText({ ...lot, auction_timing_kind: "competition",
      application_deadline: "2099-12-27T18:59:00+03:00" })).toContain("заявки до");
    expect(auctionTimingText({ ...lot, auction_timing_kind: "own_price" })).toContain("Своя цена");
    expect(auctionTimingText({ ...lot, auction_timing_kind: "competition", source: "bidexpert.ru" }))
      .toContain("по BidExpert");
    expect(auctionTimingText({ ...lot, unverified_auction_fields: ["auction_at"] })).toBe("Требует проверки на площадке");
  });
  beforeEach(async () => {
    vi.stubEnv("VITE_DIRECT_MAP_TILES", "true");
    vi.clearAllMocks();
    vi.mocked(fetchCurrentMapDataset).mockResolvedValue(dataset);
    vi.mocked(fetchCurrentUser).mockResolvedValue({
      id: 1,
      username: "reader",
      role: "reader",
    });
    vi.mocked(fetchRegions).mockResolvedValue([{ code: "76", name: "Ярославская область" }]);
    vi.mocked(fetchMapSourceOptions).mockResolvedValue({
      items: [
        { id: "lot-online.ru", label: "Lot-online / РАД", ingestion_stage: "connected", has_database_records: true },
        { id: "rts-tender.ru", label: "РТС-тендер", ingestion_stage: "pilot", has_database_records: false },
      ],
    });
    vi.mocked(fetchOperationsProgress).mockResolvedValue({
      sync: null,
      geocoding: {
        total: 100,
        geocoded: 100,
        remaining: 0,
        terminal_failures: 0,
        percent: 100,
        task: null,
      },
    });
    vi.mocked(fetchYandexMapTile).mockResolvedValue({
      type: "FeatureCollection",
      features: [{
        type: "Feature",
        id: 77,
        geometry: { type: "Point", coordinates: [55.7, 37.6] },
        properties: {
          kind: "lot",
          lotId: 77,
          title: "Direct lot",
          current_price: 1_000_000,
        },
        options: { preset: "islands#grayDotIcon" },
      }],
    });
    vi.mocked(fetchPublicYandexMapTile).mockResolvedValue({
      type: "FeatureCollection",
      features: [{
        type: "Feature",
        id: 77,
        geometry: { type: "Point", coordinates: [55.7, 37.6] },
        properties: {
          kind: "lot",
          lotId: 77,
          title: "Direct lot",
          current_price: 1_000_000,
        },
        options: { preset: "islands#grayDotIcon" },
      }],
    });
    vi.mocked(fetchPublicYandexMapBundleTile).mockResolvedValue({
      type: "FeatureCollection",
      features: [{
        type: "Feature",
        id: 77,
        geometry: { type: "Point", coordinates: [55.7, 37.6] },
        properties: {
          kind: "lot",
          lotId: 77,
          title: "Bundled lot",
          current_price: 1_000_000,
          region_code: "76",
        },
        options: { preset: "islands#grayDotIcon" },
      }],
    });
    vi.mocked(fetchMapReviewStatuses).mockResolvedValue({
      items: [{ id: 77, review_status: "approved" }],
    });
    vi.mocked(fetchMapLotDetail).mockResolvedValue({
      id: 77,
      external_id: "77",
      title: "Direct lot",
      description: "Тестовый лот",
      address: "Ярославль",
      cadastral_number: null,
      category: "commercial",
      region: "76",
      status: "active",
      is_archived: false,
      review_status: null,
      current_price: 1_000_000,
      start_price: 1_000_000,
      minimum_price: null,
      price_observed_at: null,
      next_interval_price: null,
      next_price_reduction_at: null,
      lat: 55.7,
      lon: 37.6,
      geometry: null,
      confidence: "exact",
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
    vi.mocked(reportLotIssue).mockResolvedValue({
      id: 1,
      lot_id: 77,
      content: "Неверная цена",
      created_at: "2026-11-08T19:00:00",
    });
    vi.mocked(fetchFilteredYandexMapTile).mockResolvedValue({
      type: "FeatureCollection",
      features: [{
        type: "Feature",
        id: 88,
        geometry: { type: "Point", coordinates: [57.62, 39.88] },
        properties: {
          kind: "lot",
          lotId: 88,
          title: "Filtered lot",
          start_price: 2_000_000,
          region_code: "76",
        },
        options: { preset: "islands#grayDotIcon" },
      }],
    });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllEnvs();
  });

  it("keeps credentials in the parent and sends ready FeatureCollections to the sandbox", async () => {
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);

    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    expect(frame.srcdoc).toContain("bankrotai-request-tiles");
    expect(frame.srcdoc).not.toContain("allow-same-origin");

    await waitFor(() => expect(fetchCurrentMapDataset).toHaveBeenCalled());
    const postMessage = vi.spyOn(frame.contentWindow!, "postMessage");

    act(() => send(frame, "bankrotai-ready"));
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "set-direct-dataset",
        enabled: true,
        dataset: expect.objectContaining({ version: "direct-v1" }),
      }),
      "*",
    ));

    act(() => send(frame, "bankrotai-request-tiles", {
      version: "direct-v1",
      generation: 4,
      visible: [{ z: 12, x: 2475, y: 1280 }],
      prefetch: [],
    }));

    await waitFor(() => expect(fetchPublicYandexMapTile).toHaveBeenCalledWith(
      "https://storage.example.test/public/datasets/direct-v1/tiles",
      12,
      2475,
      1280,
    ));
    expect(fetchYandexMapTile).not.toHaveBeenCalled();
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "install-direct-tile",
        generation: 4,
        key: "direct-v1/12/2475/1280",
        payload: expect.objectContaining({ type: "FeatureCollection" }),
      }),
      "*",
    ));

    await waitFor(() => expect(fetchMapReviewStatuses).toHaveBeenCalledWith([77]));
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "apply-review-statuses",
        items: [{ id: 77, review_status: "approved" }],
      }),
      "*",
    ));

    expect(fetchMapTile).not.toHaveBeenCalled();
    expect(fetchMapLotsSWR).not.toHaveBeenCalled();
  });

  it("uses the regional bundle transport without changing iframe tile semantics", async () => {
    vi.mocked(fetchCurrentMapDataset).mockResolvedValueOnce({
      ...dataset,
      version: "bundle-v1",
      tile_base_url: null,
      object_store_layout: "regional-bundles-v1",
      bundle_root_url: "https://storage.example.test/sterdez-map",
      bundle_manifest_url: "https://storage.example.test/sterdez-map/datasets/bundle-v1/manifest.json",
      priority_regions: ["31", "50", "76", "77"],
    });
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);

    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    const postMessage = vi.spyOn(frame.contentWindow!, "postMessage");
    await waitFor(() => expect(fetchCurrentMapDataset).toHaveBeenCalled());

    act(() => send(frame, "bankrotai-ready"));
    act(() => send(frame, "bankrotai-request-tiles", {
      version: "bundle-v1",
      generation: 5,
      visible: [{ z: 12, x: 2475, y: 1280 }],
      prefetch: [],
    }));

    await waitFor(() => expect(fetchPublicYandexMapBundleTile).toHaveBeenCalledWith(
      {
        layout: "regional-bundles-v1",
        rootUrl: "https://storage.example.test/sterdez-map",
        manifestUrl: "https://storage.example.test/sterdez-map/datasets/bundle-v1/manifest.json",
      },
      "bundle-v1",
      12,
      2475,
      1280,
    ));
    expect(fetchPublicYandexMapTile).not.toHaveBeenCalled();
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "install-direct-tile",
        generation: 5,
        key: "bundle-v1/12/2475/1280",
      }),
      "*",
    ));
  });

  it("falls back to the authenticated Yandex tile API when REG.RU storage is unavailable", async () => {
    vi.mocked(fetchPublicYandexMapTile).mockRejectedValueOnce(new ApiError("storage unavailable", 503));
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);

    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    const postMessage = vi.spyOn(frame.contentWindow!, "postMessage");
    await waitFor(() => expect(fetchCurrentMapDataset).toHaveBeenCalled());

    act(() => send(frame, "bankrotai-ready"));
    act(() => send(frame, "bankrotai-request-tiles", {
      version: "direct-v1",
      generation: 6,
      visible: [{ z: 12, x: 2476, y: 1281 }],
      prefetch: [],
    }));

    await waitFor(() => expect(fetchYandexMapTile).toHaveBeenCalledWith(
      "direct-v1",
      12,
      2476,
      1281,
    ));
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "install-direct-tile",
        generation: 6,
        key: "direct-v1/12/2476/1281",
      }),
      "*",
    ));
  });

  it("selects Lot-online and RTS together and requests only source-filtered tiles", async () => {
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);
    await waitFor(() => expect(fetchMapSourceOptions).toHaveBeenCalled());
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    const postMessage = vi.spyOn(frame.contentWindow!, "postMessage");

    fireEvent.click(screen.getByText("Источники ЭТП: все"));
    const lotOnline = await screen.findByRole("checkbox", { name: "Lot-online / РАД" });
    const rts = screen.getByRole("checkbox", { name: "РТС-тендер" });
    fireEvent.click(lotOnline);
    fireEvent.click(rts);
    expect(screen.getByText("Источники ЭТП: выбрано 2")).toBeInTheDocument();
    expect(screen.getByText(/Пока нет записей · пилот/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Применить" }));

    act(() => send(frame, "bankrotai-ready"));
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "set-direct-dataset", enabled: true,
        filterKey: "|||lot-online.ru,rts-tender.ru",
      }),
      "*",
    ));
    act(() => send(frame, "bankrotai-request-tiles", {
      version: "direct-v1",
      filterKey: "|||lot-online.ru,rts-tender.ru",
      generation: 12,
      visible: [{ z: 12, x: 2501, y: 1301 }],
      prefetch: [],
    }));
    await waitFor(() => expect(fetchFilteredYandexMapTile).toHaveBeenCalledWith(
      "direct-v1", 12, 2501, 1301,
      expect.objectContaining({ sources: "lot-online.ru,rts-tender.ru" }),
    ));

    fireEvent.click(screen.getByRole("button", { name: "Сбросить" }));
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "set-direct-dataset", enabled: true, filterKey: "",
      }),
      "*",
    ));
  });

  it("always renders the four core lot fields and leaves missing values blank", async () => {
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);

    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    act(() => send(frame, "bankrotai-select", { lotId: 77 }));

    await waitFor(() => expect(fetchMapLotDetail).toHaveBeenCalledWith(77, undefined, expect.any(AbortSignal)));

    const addressLabel = await screen.findByText("Адрес:");
    const cadastralLabel = screen.getByText("Кадастр:");
    const deadlineLabel = screen.getByText("Подача заявок до:");
    const auctionLabel = screen.getByText("Торги:");

    expect(addressLabel.nextElementSibling?.textContent).toBe("Ярославль");
    expect(cadastralLabel.nextElementSibling?.textContent).toBe("");
    expect(deadlineLabel.nextElementSibling?.textContent).toBe("");
    expect(auctionLabel.nextElementSibling?.textContent).toBe("");
  });

  it("opens a stale marker card without reviving invalidated coordinates", async () => {
    const detail = await vi.mocked(fetchMapLotDetail)(77);
    vi.mocked(fetchMapLotDetail).mockResolvedValueOnce({ ...detail, lat: null, lon: null, geometry: null, address: "г. Тверь, ул. Дарвина, д. 4, корп. 2, квартира № 75" });
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    act(() => send(frame, "bankrotai-select", { lotId: 77 }));
    expect(await screen.findByText("Координаты требуют проверки. Метка из предыдущей версии карты может быть неточной.")).toBeInTheDocument();
    expect(screen.getByText("Адрес:")).toBeInTheDocument();
    expect(screen.queryByText(/Не удалось загрузить полную карточку/)).not.toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Проверить адрес в Яндекс Картах" });
    expect(new URL(link.getAttribute("href")!).searchParams.get("text")).toBe("г. Тверь, ул. Дарвина, д. 4, корп. 2");
    expect(link).toHaveAttribute("target", "_blank");
    const postMessage = vi.spyOn(frame.contentWindow!, "postMessage");
    fireEvent.click(screen.getByRole("button", { name: "Показать адрес на этой карте" }));
    expect(postMessage).toHaveBeenCalledWith(expect.objectContaining({ type: "preview-address", address: "г. Тверь, ул. Дарвина, д. 4, корп. 2" }), "*");
    act(() => send(frame, "bankrotai-address-search-error"));
    expect(await screen.findByText("Поиск адреса Яндекс недоступен. Используйте ссылку на Яндекс Карты.")).toBeInTheDocument();
  });

  it("retries a rate-limited selected lot once", async () => {
    vi.mocked(fetchMapLotDetail).mockRejectedValueOnce(new ApiError("Rate limit exceeded", 429, 0.05));
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    act(() => send(frame, "bankrotai-select", { lotId: 77 }));
    await waitFor(() => expect(fetchMapLotDetail).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/Rate limit exceeded/)).not.toBeInTheDocument();
  });

  it("keeps the four core rows visible when lot detail loading fails", async () => {
    vi.mocked(fetchMapLotDetail).mockRejectedValueOnce(new ApiError("detail unavailable", 503));

    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);

    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    act(() => send(frame, "bankrotai-select", { lotId: 77 }));

    await waitFor(() => expect(fetchMapLotDetail).toHaveBeenCalledWith(77, undefined, expect.any(AbortSignal)));
    expect(await screen.findByText("Адрес:")).toBeInTheDocument();
    expect(screen.getByText("Кадастр:")).toBeInTheDocument();
    expect(screen.getByText("Подача заявок до:")).toBeInTheDocument();
    expect(screen.getByText("Торги:")).toBeInTheDocument();
    expect(
      await screen.findByText("Не удалось загрузить полную карточку: detail unavailable"),
    ).toBeInTheDocument();
  });

  it("submits a simple user error report from the lot card", async () => {
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);

    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    act(() => send(frame, "bankrotai-select", { lotId: 77 }));

    await waitFor(() => expect(fetchMapLotDetail).toHaveBeenCalledWith(77, undefined, expect.any(AbortSignal)));
    fireEvent.click(await screen.findByRole("button", { name: "Сообщить об ошибке" }));
    fireEvent.change(screen.getByLabelText("Описание ошибки лота"), {
      target: { value: "Неверная цена" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));

    await waitFor(() => expect(reportLotIssue).toHaveBeenCalledWith(77, "Неверная цена"));
    expect(await screen.findByText("Спасибо. Сообщение об ошибке отправлено.")).toBeInTheDocument();
  });

  it("keeps region and price filters on runtime-filtered direct tiles", async () => {
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);

    await waitFor(() => expect(fetchRegions).toHaveBeenCalled());
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    const postMessage = vi.spyOn(frame.contentWindow!, "postMessage");

    const regionLabel = screen.getByText("Субъект РФ").closest("label");
    const regionSelect = regionLabel?.querySelector("select");
    const minLabel = screen.getByText("Стартовая цена от").closest("label");
    const minInput = minLabel?.querySelector("input");
    expect(regionSelect).not.toBeNull();
    expect(minInput).not.toBeNull();

    fireEvent.change(regionSelect!, { target: { value: "76" } });
    fireEvent.change(minInput!, { target: { value: "1500000" } });
    fireEvent.click(screen.getByRole("button", { name: "Применить" }));

    act(() => send(frame, "bankrotai-ready"));
    await waitFor(() => expect(postMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "set-direct-dataset",
        enabled: true,
        filterKey: "76|1500000|",
      }),
      "*",
    ));

    act(() => send(frame, "bankrotai-request-tiles", {
      version: "direct-v1",
      filterKey: "76|1500000|",
      generation: 9,
      visible: [{ z: 12, x: 2501, y: 1301 }],
      prefetch: [{ z: 12, x: 2502, y: 1301 }],
    }));

    await waitFor(() => expect(fetchFilteredYandexMapTile).toHaveBeenCalledWith(
      "direct-v1",
      12,
      2501,
      1301,
      {
        region_code: "76",
        min_start_price: 1_500_000,
        max_start_price: undefined,
      },
    ));
    expect(fetchFilteredYandexMapTile).not.toHaveBeenCalledWith(
      "direct-v1",
      12,
      2502,
      1301,
      expect.anything(),
    );
    expect(fetchMapLotsSWR).not.toHaveBeenCalled();
    expect(fetchMapTile).not.toHaveBeenCalled();
    expect(fetchPublicYandexMapTile).not.toHaveBeenCalled();
    expect(fetchPublicYandexMapBundleTile).not.toHaveBeenCalled();
    await waitFor(() => expect(fetchMapReviewStatuses).toHaveBeenCalledWith([88]));
  });

  it("collapses an already open point when the platform match arrives", async () => {
    const base = await fetchMapLotDetail(77);
    vi.mocked(fetchMapLotDetail).mockImplementation(async id => ({
      ...base, id, sources: [], title: id === 88 ? "Гараж на площадке" : "Копия",
      source: id === 88 ? "fabrikant.ru" : "torgi-russia.ru",
      publication_target_id: id === 77 ? 88 : null,
      image_urls: id === 77 ? ["https://example.test/garage.jpg"] : [],
    }));
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    const lots = [77, 88].map(id => ({ id, kind: "lot", lat: 57.63, lon: 39.86, title: "Гараж" }));
    act(() => {
      send(frame, "bankrotai-publication-candidates", { lots });
      send(frame, "bankrotai-cluster-select", { lotIds: [77, 88], lots });
    });
    expect(await screen.findByText("Гараж на площадке")).toBeInTheDocument();
    expect(screen.queryByText("Лоты в этой точке: 2")).not.toBeInTheDocument();
    expect(screen.getByAltText("Фотография лота")).toHaveAttribute("src", "https://example.test/garage.jpg");
    fireEvent.click(screen.getByRole("button", { name: "Закрыть" }));
    act(() => send(frame, "bankrotai-cluster-select", { lotIds: [88, 77], lots }));
    expect(await screen.findByText("Гараж на площадке")).toBeInTheDocument();
    expect(screen.queryByText("Лоты в этой точке: 2")).not.toBeInTheDocument();
  });

  it("opens a direct-tile group in the left list and selects a specific publication", async () => {
    const base = await fetchMapLotDetail(77);
    vi.mocked(fetchMapLotDetail).mockImplementation(async id => ({ ...base, id, title: `Помещение ${id}` }));
    vi.mocked(fetchMapLotDetail).mockClear();
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    act(() => send(frame, "bankrotai-cluster-select", {
      lotIds: [77, 88], lots: [77, 88].map(id => ({
        kind: "lot", id, lat: 57.6359864, lon: 39.8678415,
        title: `Помещение ${id}, Октября 46`, current_price: id * 1000,
      })),
    }));
    expect(screen.getByText("Лоты в этой точке: 2")).toBeInTheDocument();
    expect(screen.getByText("Помещение 77, Октября 46")).toBeInTheDocument();
    expect(screen.getByText("Помещение 88, Октября 46")).toBeInTheDocument();
    expect(fetchMapLotDetail).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Помещение 88, Октября 46"));
    await waitFor(() => expect(fetchMapLotDetail).toHaveBeenCalledWith(88, undefined, expect.any(AbortSignal)));
    expect(await screen.findByText("Помещение 88")).toBeInTheDocument();
    expect(screen.getByText("Лоты в этой точке: 2")).toBeInTheDocument();
    act(() => send(frame, "bankrotai-select", {lotId: 99}));
    expect(screen.queryByText("Лоты в этой точке: 2")).not.toBeInTheDocument();
    expect(await screen.findByText("Помещение 99")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", {name: "Закрыть"}));
    expect(screen.queryByText("Лоты в этой точке: 2")).not.toBeInTheDocument();

  });

  it.each(["api", "regru-s3"] as const)("hydrates bootstrap and newly loaded reviews from %s snapshots", async source => {
    const point = (id: number) => ({
      type: "Feature" as const, id,
      geometry: { type: "Point" as const, coordinates: [57.63, 39.86] as [number, number] },
      properties: { kind: "lot" as const, lotId: id, title: `Лот ${id}`, review_status: null },
    });
    vi.mocked(fetchCurrentMapDataset).mockResolvedValue({ ...dataset, tile_source: source,
      tile_base_url: source === "api" ? null : dataset.tile_base_url,
      bootstrap_tiles: [{ z: 7, x: 78, y: 39, etag: "boot", payload: { type: "FeatureCollection", features: [point(77)] } }],
    });
    vi.mocked(fetchMapReviewStatuses).mockImplementation(async ids => ({ items: ids.map(id => ({ id, review_status: "rejected" })) }));
    const loaded: YandexMapTilePayload = { type: "FeatureCollection", features: [point(88)] };
    vi.mocked(fetchYandexMapTile).mockResolvedValue(loaded);
    vi.mocked(fetchPublicYandexMapTile).mockResolvedValue(loaded);
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    const post = vi.spyOn(frame.contentWindow!, "postMessage");
    act(() => send(frame, "bankrotai-ready"));
    await waitFor(() => expect(post).toHaveBeenCalledWith(expect.objectContaining({
      type: "apply-review-statuses", items: [{ id: 77, review_status: "rejected" }],
    }), "*"));
    act(() => send(frame, "bankrotai-request-tiles", { version: dataset.version, generation: 7, visible: [{ z: 12, x: 2501, y: 1301 }], prefetch: [] }));
    await waitFor(() => expect(post).toHaveBeenCalledWith(expect.objectContaining({
      type: "apply-review-statuses", items: [{ id: 88, review_status: "rejected" }],
    }), "*"));
  });

  it("sends both saved reviews rather than forgetting the previous lot", async () => {
    const base = await fetchMapLotDetail(77);
    vi.mocked(fetchMapLotDetail).mockImplementation(async id => ({ ...base, id, title: `Публикация ${id}` }));
    vi.mocked(setReviewStatus).mockResolvedValue({});
    const { MapView } = await import("./MapView");
    render(<MapView refreshToken={0} />);
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    const post = vi.spyOn(frame.contentWindow!, "postMessage");
    act(() => send(frame, "bankrotai-ready"));
    for (const id of [77, 88]) {
      act(() => send(frame, "bankrotai-select", { lotId: id }));
      await screen.findByText(`Публикация ${id}`);
      fireEvent.click(screen.getByRole("button", { name: "Плохой" }));
      await waitFor(() => expect(setReviewStatus).toHaveBeenCalledWith(id, "rejected"));
    }
    await waitFor(() => expect(post).toHaveBeenCalledWith(expect.objectContaining({
      type: "commit-review-statuses", items: expect.arrayContaining([
        { id: 77, review_status: "rejected" }, { id: 88, review_status: "rejected" },
      ]),
    }), "*"));
  });

});
