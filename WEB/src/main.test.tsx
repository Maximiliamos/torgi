import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App, AuthenticatedApp, registryActiveFilterCount } from "./main";

vi.mock("./lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("./lib/api")>();
  return { ...original, fetchLots: vi.fn(), fetchStats: vi.fn(), fetchLotDetail: vi.fn(), fetchProcedure: vi.fn(), fetchCurrentUser: vi.fn(), fetchRegions: vi.fn(), searchOnline: vi.fn() };
});

import { ApiError, fetchCurrentUser, fetchLots, fetchLotDetail, fetchProcedure, fetchRegions, fetchStats, searchOnline, type LotDetail } from "./lib/api";

afterEach(async () => {
  cleanup();
  // React schedules part of concurrent unmount work with setImmediate. Let it
  // drain while jsdom still owns `window`, instead of racing environment teardown.
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
});

describe("App states", () => {
  beforeEach(() => {
    vi.mocked(fetchProcedure).mockResolvedValue({});
    vi.mocked(fetchStats).mockResolvedValue({
      total_lots: 0, active_lots: 0, appraised_lots: 0, average_discount: null, region: "yaroslavl"
    });
    vi.mocked(fetchRegions).mockResolvedValue([{ code: "76", name: "Ярославская область" }]);
    vi.mocked(searchOnline).mockResolvedValue({ source: "torgi-gov", items: [], meta: { total: 0, total_pages: 0 } });
  });

  it("renders an empty result without crashing", async () => {
    vi.mocked(fetchLots).mockResolvedValue({ items: [], total: 0 });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Реестр" }));
    await waitFor(() => expect(fetchLots).toHaveBeenCalled());
    expect(screen.getByText("1 / 1")).toBeInTheDocument();
    expect(screen.getByText("По заданным фильтрам лотов нет")).toBeInTheDocument();
  });

  it("does not show a late procedure response for the previously selected lot", async () => {
    const first = { id: 101, external_id: "first", title: "First lot", source_system: "example.ru", category: "real_estate", auction_status: "active", current_price: 1000, start_price: 2000 } as LotDetail;
    const second = { ...first, id: 102, title: "Second lot" };
    vi.mocked(fetchLots).mockResolvedValue({ items: [first, second], total: 2 });
    vi.mocked(fetchLotDetail).mockImplementation(async id => id === 101 ? first : second);
    let resolveFirst!: (value: Awaited<ReturnType<typeof fetchProcedure>>) => void;
    vi.mocked(fetchProcedure).mockImplementation(id => id === 101
      ? new Promise(resolve => { resolveFirst = resolve; }) : Promise.resolve({ trade_type: "COMPETITION", trade_type_verified: true }));
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Реестр" }));
    fireEvent.click(await screen.findByText("First lot"));
    await waitFor(() => expect(fetchProcedure).toHaveBeenCalledWith(101));
    fireEvent.click(screen.getByText("Second lot"));
    expect(await screen.findByText("Конкурс", { exact: true })).toBeInTheDocument();
    await act(async () => resolveFirst({ trade_type: "PUBLIC_OFFER", trade_type_verified: true }));
    expect(screen.queryByText("Публичное предложение", { exact: true })).toBeNull();
    expect(screen.getByText("Конкурс", { exact: true })).toBeInTheDocument();
  });

  it("keeps loaded registry rows visible while a refresh is pending", async () => {
    const lot = {
      id: 42, external_id: "42", title: "Лот без визуального мигания", description: null,
      category: "apartment", region_slug: "yaroslavl", address: "Ярославль",
      current_price: 1_000_000, market_price: 1_400_000, discount_percent: 28.6,
      risk_score: 2, rating: 8, auction_status: "active", lot_url: null,
      building_area: 50, land_area: null, land_area_sotki: null, area: 50,
      last_update: null, needs_human_review: false,
    };
    vi.mocked(fetchLots).mockResolvedValueOnce({ items: [lot], total: 1 });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Реестр" }));
    expect(await screen.findByText("Лот без визуального мигания")).toBeInTheDocument();

    vi.mocked(fetchLots).mockReturnValueOnce(new Promise(() => undefined));
    fireEvent.click(screen.getByRole("button", { name: "Обновить" }));

    expect(await screen.findByText("Обновляем")).toBeInTheDocument();
    expect(screen.getByText("Лот без визуального мигания")).toBeInTheDocument();
  });

  it("opens native map address search for an unmapped lot only after explicit click and map readiness", async () => {
    const lot: LotDetail = {
      id: 1233005, external_id: "sistematorg.com:68178:1", title: "Тестовый лот без GEO", description: null,
      category: "real_estate", region_slug: null, address: "г. Тверь, ул. Дарвина, д. 4, корп. 2, квартира № 75",
      current_price: 1_000_000, market_price: null, discount_percent: null, risk_score: null, rating: null,
      auction_status: "active", lot_url: null, building_area: null, land_area: null, land_area_sotki: null,
      area: null, last_update: null, needs_human_review: false, source: "test", source_system: "sistematorg.com",
      region_name: null, cadastral_number: null, cadastral_numbers: null, vin: null, start_price: null,
      market_price_min: null, market_price_max: null, ai_recommendation: null, links_to_analogs: [],
      floors: null, year_built: null, legal_status: null, encumbrances: null, technical_condition: null,
      published_at: null, geo: null,
    };
    vi.mocked(fetchLots).mockResolvedValue({ items: [lot], total: 1 });
    vi.mocked(fetchLotDetail).mockResolvedValue(lot);
    render(<App />);
    const frame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    const post = vi.spyOn(frame.contentWindow!, "postMessage");
    const calls = () => post.mock.calls.filter(([value]) => value?.type === "preview-address");
    fireEvent.click(screen.getByRole("button", { name: "Реестр" }));
    fireEvent.click(await screen.findByText("Тестовый лот без GEO"));
    const preview = await screen.findByRole("button", { name: "Показать адрес на этой карте" });
    expect(calls()).toHaveLength(0);
    fireEvent.click(preview);
    expect(screen.getByRole("button", { name: "Карта" })).toHaveClass("active");
    expect(screen.getByText("Поиск адреса: г. Тверь, ул. Дарвина, д. 4, корп. 2")).toBeInTheDocument();
    expect(calls()).toHaveLength(0);
    const send = (type: string) => window.dispatchEvent(new MessageEvent("message", {
      source: frame.contentWindow,
      data: { type, channel: "bankrotai-map-v1" },
    }));
    act(() => send("bankrotai-ready"));
    await waitFor(() => expect(calls()).toEqual([[{
      type: "preview-address", channel: "bankrotai-map-v1", address: "г. Тверь, ул. Дарвина, д. 4, корп. 2"
    }, "*"]]));
    act(() => send("bankrotai-ready"));
    expect(calls()).toHaveLength(1);
    act(() => send("bankrotai-address-search-error"));
    expect(await screen.findByText("Поиск адреса Яндекс недоступен. Используйте ссылку на Яндекс Карты.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Проверить адрес в Яндекс Картах" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Реестр" }));
    fireEvent.click(screen.getByRole("button", { name: "Карта" }));
    expect(calls()).toHaveLength(1);
  });

  it("submits online search with Enter and shows an explicit empty state", async () => {
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Поиск" }));
    const field = screen.getByPlaceholderText("Название, адрес, кадастровый номер");
    fireEvent.change(field, { target: { value: "квартира" } });
    fireEvent.keyDown(field, { key: "Enter", code: "Enter", charCode: 13 });
    const form = field.closest("form");
    if (!form) throw new Error("Search form not found");
    fireEvent.submit(form);

    await waitFor(() => expect(searchOnline).toHaveBeenCalled());
    expect(await screen.findByText("Ничего не найдено")).toBeInTheDocument();
  });

  it("pages Fedresurs lots using source cursors, including empty filtered pages", async () => {
    vi.mocked(fetchLots).mockResolvedValue({ items: [], total: 0 });
    vi.mocked(searchOnline).mockClear();
    const cursor = "0:15:0bfb1414-f35a-4333-90b1-4cc43f356eee";
    vi.mocked(searchOnline).mockResolvedValue({
      source: "fedresurs", items: [], meta: { next_cursor: cursor, has_more: true },
    });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Поиск" }));
    fireEvent.click(screen.getByRole("button", { name: "Федресурс" }));
    expect(screen.getByDisplayValue("Вся недвижимость")).toHaveAttribute("readonly");
    fireEvent.click(screen.getByRole("button", { name: "Найти онлайн" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Вперёд" })).not.toBeDisabled());
    fireEvent.click(screen.getByRole("button", { name: "Вперёд" }));
    await waitFor(() => expect(searchOnline).toHaveBeenLastCalledWith(
      "fedresurs", expect.objectContaining({ page: 2, cursor }),
    ));
    await waitFor(() => expect(screen.getByRole("button", { name: "Назад" })).not.toBeDisabled());
    fireEvent.click(screen.getByRole("button", { name: "Назад" }));
    await waitFor(() => expect(searchOnline).toHaveBeenLastCalledWith(
      "fedresurs", expect.objectContaining({ page: 1, cursor: undefined }),
    ));
  });

  it("polls an unfinished Fedresurs search without reporting an empty result", async () => {
    vi.mocked(searchOnline).mockClear();
    vi.mocked(searchOnline).mockResolvedValueOnce({source: "fedresurs", items: [], meta: {search_state: "running", scanned_biddings: 1}})
      .mockResolvedValue({source: "fedresurs", items: [], meta: {search_state: "complete", total: 0}});
    render(<App />);
    fireEvent.click(screen.getByRole("button", {name: "Поиск"}));
    fireEvent.click(screen.getByRole("button", {name: "Федресурс"}));
    fireEvent.click(screen.getByRole("button", {name: "Найти онлайн"}));
    expect(await screen.findByText(/Поиск продолжается/)).toBeInTheDocument();
    expect(screen.queryByText("Ничего не найдено")).not.toBeInTheDocument();
    await waitFor(() => expect(searchOnline).toHaveBeenCalledTimes(2), {timeout: 3000});
    expect(searchOnline).toHaveBeenLastCalledWith("fedresurs", expect.objectContaining({refresh: false}));
    expect(await screen.findByText("Ничего не найдено")).toBeInTheDocument();
  });

  it("ignores a response for a region that has already changed", async () => {
    let finish!: (value: Awaited<ReturnType<typeof searchOnline>>) => void;
    vi.mocked(searchOnline).mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    render(<App />);
    fireEvent.click(screen.getByRole("button", {name: "Поиск"}));
    fireEvent.click(screen.getByRole("button", {name: "Федресурс"}));
    fireEvent.change(screen.getByLabelText("Регион онлайн-поиска"), {target: {value: "Республика Ингушетия"}});
    fireEvent.click(screen.getByRole("button", {name: "Найти онлайн"}));
    fireEvent.change(screen.getByLabelText("Регион онлайн-поиска"), {target: {value: "Ярославская область"}});
    finish({source: "fedresurs", items: [], meta: {search_state: "failed", warnings: ["OLD REGION RESPONSE"]}});
    await waitFor(() => expect(screen.getByRole("button", {name: "Найти онлайн"})).not.toBeDisabled());
    expect(screen.queryByText("OLD REGION RESPONSE")).not.toBeInTheDocument();
  });

  it("counts only non-default registry filters", () => {
    expect(registryActiveFilterCount({
      city_slug: "yaroslavl", page: 1, per_page: 18, search: "", categories: [],
      statuses: ["active", "scheduled"], min_discount: 0, max_discount: 100, sort: "recommended",
    })).toBe(0);
    expect(registryActiveFilterCount({
      city_slug: "yaroslavl", page: 1, per_page: 18, search: "дом", categories: ["house"],
      statuses: ["active"], min_discount: 0, max_discount: 100, sort: "discount",
    }, true)).toBe(5);
  });

  it("renders a network error", async () => {
    vi.mocked(fetchLots).mockRejectedValue(new Error("API offline"));
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Реестр" }));
    expect(await screen.findByText("API offline")).toBeInTheDocument();
  });

  it("opens the nationwide map as the primary workspace", () => {
    render(<App />);
    expect(screen.getByRole("button", { name: "Карта" })).toHaveClass("active");
    expect(screen.getByText("Лоты недвижимости")).toBeInTheDocument();
    expect(screen.getByLabelText("Текущее московское время").closest(".mapBottomStatus")).not.toBeNull();
    const mapFrame = screen.getByTitle("Яндекс.Карта лотов") as HTMLIFrameElement;
    expect(mapFrame.srcdoc).toContain("legacyManager=new ymaps.ObjectManager({clusterize:true");
    expect(mapFrame.srcdoc).toContain("tileManager=new ymaps.ObjectManager({clusterize:false");
    expect(mapFrame.srcdoc).toContain("'searchControl'");
    expect(mapFrame.srcdoc).toContain("searchControlProvider:'yandex#map'");
    expect(mapFrame.srcdoc).toContain("searchControlUseMapBounds:false");
    expect(mapFrame.srcdoc).toContain("searchControlNoSuggestPanel:true");
  });
});

describe("Authentication bootstrap", () => {
  it("shows a recoverable service state instead of a false logout", async () => {
    vi.mocked(fetchCurrentUser).mockRejectedValue(new ApiError(
      "Сервис временно недоступен. Повторите попытку через несколько секунд.",
    ));

    render(<AuthenticatedApp />);

    expect(await screen.findByRole("heading", { name: "Нет связи с сервисом" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Вход" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Повторить/ })).toBeInTheDocument();
  });

  it("shows login only when the session is actually unauthorized", async () => {
    vi.mocked(fetchCurrentUser).mockRejectedValue(new ApiError("Authentication required", 401));

    render(<AuthenticatedApp />);

    expect(await screen.findByRole("heading", { name: "Вход" })).toBeInTheDocument();
  });
});
