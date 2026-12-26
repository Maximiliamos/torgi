import { MapPublicationResolver, publicationSources, type PublicationGroup } from "./mapPublications";
import React from "react";
import {
  Check,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  RefreshCcw,
  Search,
  Star,
  X,
} from "lucide-react";

import {
  ApiError,
  clearMapCache,
  fetchCurrentMapDataset,
  fetchCurrentUser,
  fetchMapLotDetail,
  fetchMapReviewStatuses,
  fetchMapLotsSWR,
  fetchRegions,
  fetchMapSourceOptions,
  fetchNationwideLotSync,
  fetchOperationsProgress,
  pauseGeocoding,
  resumeGeocoding,
  MapLot,
  MapDataset,
  MapMarkerLot,
  MapTileFeature,
  MapTilePayload,
  YandexMapTilePayload,
  DirectMapFilterQuery,
  OperationsProgress,
  RegionOption,
  CadastreAddressSuggestion,
  CadastreObject,
  CadastreSearchResponse,
  searchCadastre,
  setReviewStatus,
  splitLot,
  startNationwideLotSync,
} from "../../lib/api";
export const MAP_REDUCED_LIMIT = 500;
import { MAP_MARKER_RUNTIME, MAP_SELECTION_SCRIPT } from "./mapMarkerRuntime";
export { MAP_SELECTION_SCRIPT } from "./mapMarkerRuntime";
import { CoincidentLotsPanel } from "./CoincidentLotsPanel";
import { MapReviewOverlay } from "./mapReviewOverlay";
import { fetchCachedMapTile, fetchCachedYandexMapTile, fetchVisibleMapTiles, directMapFilterSignature, applyMapTileReviewOverrides } from "./mapTileTransport";
export { MAX_MAP_TILE_CACHE_ENTRIES, MAX_DIRECT_MAP_TILE_CACHE_ENTRIES, DIRECT_VISIBLE_TILE_CONCURRENCY, FILTERED_VISIBLE_TILE_CONCURRENCY, DIRECT_PREFETCH_TILE_CONCURRENCY, fetchCachedMapTile, fetchCachedYandexMapTile, fetchVisibleMapTiles, directMapFilterSignature, applyMapTileReviewOverrides, yandexFeaturePreview, mapObjectCountLabel } from "./mapTileTransport";
import { DIRECT_MAP_TILES, MAX_MAP_TILE_CACHE_ENTRIES, mapObjectCountLabel, DIRECT_VISIBLE_TILE_CONCURRENCY, FILTERED_VISIBLE_TILE_CONCURRENCY, DIRECT_PREFETCH_TILE_CONCURRENCY, MAX_DIRECT_MAP_TILE_CACHE_ENTRIES } from "./mapTileTransport";

import {
  yandexMapsApiUrl,
  mapLimitForZoom,
  mapBoundsPrecision,
  visibleTileCoordinates,
} from "./mapGeometry";
import {
  MapFiltersPanel, EMPTY_MAP_FILTERS, mapFilterUiState,
} from "./MapFiltersPanel";
import type { MapFilterState, MapSourceOption } from "./MapFiltersPanel";
import { EtpQaPanel, useEtpQa } from "./EtpQaPanel";
import { LotIssueReport } from "./LotIssueReport";
import { YandexAddressLink } from "./YandexAddressLink";
import { useYandexAddressPreview } from "./useYandexAddressPreview";
export { mapFilterUiState } from "./MapFiltersPanel";
import type { TileCoordinate } from "./mapGeometry";
// Keep the existing MapView public exports for all downstream imports.
export {
  yandexMapsApiUrl,
  mapLimitForZoom,
  mapBoundsPrecision,
  visibleTileCoordinates,
  mapTileCacheKey,
} from "./mapGeometry";

function isTemporaryMapFailure(error: unknown) {
  return error instanceof ApiError && (error.status == null || [502, 503, 504].includes(error.status));
}


export const formatMoscowDate = (value: string) => {
  const explicitMoscow = /[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}+03:00`;
  return new Intl.DateTimeFormat("ru-RU", {
    timeZone: "Europe/Moscow",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(explicitMoscow));
};

const applicationZone = (lot: Pick<MapLot, "auction_timing_kind"> & Partial<Pick<MapLot, "source">>) =>
  lot.auction_timing_kind === "competition" && lot.source === "bidexpert.ru" ? "по BidExpert" : "МСК";

export const auctionTimingText = (lot: Pick<MapLot, "auction_at" | "application_start_at" |
  "application_deadline" | "result_at" | "auction_timing_kind" | "unverified_auction_fields"> & Partial<Pick<MapLot, "source">>) => {
  if (lot.auction_at) return `${formatMoscowDate(lot.auction_at)} МСК`;
  if (lot.auction_timing_kind === "direct_sale") return "Прямая продажа";
  if (lot.unverified_auction_fields?.includes("auction_at")) return "Требует проверки на площадке";
  if ((lot.auction_timing_kind === "competition" || lot.auction_timing_kind === "own_price") && lot.application_deadline) {
    const form = lot.auction_timing_kind === "competition" ? "Электронный конкурс" : "Своя цена";
    const zone = applicationZone(lot);
    const ended = Date.parse(lot.application_deadline) <= Date.now();
    return `${form} · ${ended ? "приём заявок завершён" : "заявки до"} ${formatMoscowDate(lot.application_deadline)} ${zone}`;
  }
  if (lot.auction_timing_kind === "notice") return "Сообщение о предоставлении (реализации)";
  if (lot.auction_timing_kind === "minimum_price") return "Продажа по минимально допустимой цене";
  if (lot.auction_timing_kind === "sealed_bids") return "Закрытая подача ценовых предложений";
  if (lot.auction_timing_kind === "public_offer" && lot.application_deadline) {
    const start = lot.application_start_at ? `с ${formatMoscowDate(lot.application_start_at)} ` : "";
    return `Публичное предложение: заявки ${start}до ${formatMoscowDate(lot.application_deadline)} МСК`;
  }
  return "";
};

const money = (value?: number | null) =>
  value == null
    ? "—"
    : new Intl.NumberFormat("ru-RU", {
        style: "currency",
        currency: "RUB",
        maximumFractionDigits: 0,
      }).format(value);

function safeScriptJson(value: unknown) {
  return JSON.stringify(value).split("<").join("\\u003c");
}

function safeExternalUrl(value: string | null) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:"
      ? url.href
      : null;
  } catch {
    return null;
  }
}

function markerPreview(lot: MapMarkerLot): MapLot {
  return {
    ...lot,
    external_id: String(lot.id),
    description: lot.address || "Полная карточка загружается…",
    cadastral_number: null,
    category: "",
    region: null,
    geometry: null,
    confidence: lot.confidence ?? "",
    source: "",
    source_name: "Лот на карте",
    source_url: null,
    gis_torgi_url: null,
    etp_url: null,
    torgi_russia_url: null,
    image_url: null,
    image_urls: [],
    procedure_number: null,
    minimum_price: null,
    price_observed_at: null,
    next_interval_price: null,
    next_price_reduction_at: null,
    application_deadline: null,
    auction_at: null,
    sources: [],
  };
}

function MapState({
  children,
  error = false,
}: {
  children: React.ReactNode;
  error?: boolean;
}) {
  return (
    <div
      className={
        error
          ? "mapDesktopMessage mapDesktopMessage--error"
          : "mapDesktopMessage"
      }
    >
      {children}
    </div>
  );
}

function durationLabel(seconds?: number | null) {
  if (seconds == null || !Number.isFinite(seconds)) return null;
  const minutes = Math.max(0, Math.round(seconds / 60));
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours) return `${hours} ч ${rest} мин`;
  return `${rest} мин`;
}

function journalTime(value?: string | null) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "—";
  return new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit" }).format(parsed);
}

function operationsDateTime(value?: string | null) {
  if (!value) return "нет данных";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "нет данных";
  return new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
  }).format(parsed);
}

export function operationsSourceSummaryLabel(
  summary?: OperationsProgress["summary"],
) {
  if (!summary || summary.sources.total === 0) return "Источники ещё не проверены";
  return summary.sources.ready + "/" + summary.sources.total + " источника готовы";
}

function OperationProgressCard({
  value, isAdmin, controlBusy, onPause, onResume,
}: {
  value: OperationsProgress; isAdmin: boolean; controlBusy: boolean;
  onPause: () => void; onResume: () => void;
}) {
  const geoTotal = value.geocoding.all_sales_total ?? value.geocoding.total;
  const geoFound = value.geocoding.all_sales_with_coordinates ?? value.geocoding.geocoded;
  const geoRemaining = Math.max(0, geoTotal - geoFound);
  const geoPercent = value.geocoding.all_sales_total === undefined ? value.geocoding.percent : value.geocoding.all_sales_percent;
  const geoLabel = geoTotal && geoPercent != null ? geoPercent.toFixed(1) + "%" : "нет данных";
  const activeSync = value.sync && ["queued", "running"].includes(value.sync.status);
  const activeSources = value.sync?.sources.filter((source) => ["queued", "running"].includes(source.status)) ?? [];
  const completedSources = value.sync?.sources.filter((source) => source.status === "success").length ?? 0;
  const failedSources = value.sync?.sources.filter((source) => source.status === "failed") ?? [];
  const sourceTotal = value.sync?.sources.length ?? 0;
  const batch = value.geocoding.task?.status === "running" ? value.geocoding.task.progress : null;
  const completionTime = value.geocoding.expected_completion_at
    ? new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })
      .format(new Date(value.geocoding.expected_completion_at))
    : null;
  const nextRetryTime = value.geocoding.next_retry_at
    ? new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })
      .format(new Date(value.geocoding.next_retry_at))
    : null;
  const eligibleNow = value.geocoding.eligible_now ?? value.geocoding.actionable_remaining ?? value.geocoding.remaining;
  const waitingForRetry = value.geocoding.waiting_for_retry ?? 0;
  const p7Held = value.geocoding.p7_held ?? 0;
  const deferredNoMatch = value.geocoding.deferred_no_match ?? 0;
  const deferredValidation = value.geocoding.deferred_validation ?? 0;
  const deferredBadInput = value.geocoding.deferred_bad_input ?? 0;
  const fastDrain = value.geocoding.fast_drain;
  const fastDrainProgress = fastDrain?.progress ?? null;
  const journal = value.journal ?? [];
  const summary = value.summary;
  const pausedSources = summary?.sources.items.filter((source) => source.paused) ?? [];
  if (!summary && !activeSync && !batch && value.geocoding.remaining === 0 && journal.length === 0) return null;
  return (
    <section className="mapOperationProgress" aria-label="Ход обработки данных">
      {summary && (
        <div className="mapOperationsOverview">
          <div className="mapOperationsOverviewHeader">
            <strong>Состояние данных</strong>
            <span data-ready={summary.sources.ready === summary.sources.total && summary.sources.total > 0}>
              {operationsSourceSummaryLabel(summary)}
            </span>
          </div>
          <div className="mapOperationsMetrics">
            <div>
              <small>Источники</small>
              <b>{summary.sources.ready}/{summary.sources.total}</b>
              <span>полный снимок актуален</span>
            </div>
            <div>
              <small>Последнее обновление</small>
              <b>{operationsDateTime(summary.last_update_at)}</b>
              <span>{summary.sources.items.filter((source) => !source.paused && source.last_error_category).length} предупреждений</span>
            </div>
            <div>
              <small>Координаты</small>
              <b>{geoLabel}</b>
              <span>{geoRemaining} без координат</span>
            </div>
            <div>
              <small>Карта</small>
              <b>{summary.map?.point_count ?? 0}</b>
              <span>{summary.map?.status === "ready" ? "актуальна" : summary.map?.status ?? "нет dataset"}</span>
            </div>
          </div>
          {pausedSources.length > 0 && (
            <small className="mapOperationsPaused">
              Автообновление временно приостановлено: {pausedSources.map((source) => source.source_system).join(", ")}
            </small>
          )}
        </div>
      )}
      {activeSync && (
        <div>
          <strong>Поиск лотов</strong>
          <span>{completedSources} из {sourceTotal} площадок завершено</span>
          {activeSources.slice(0, 2).map((source) => (
            <React.Fragment key={source.source_system}>
              <progress max={100} value={source.percent ?? 0} />
              <small>{source.source_system}: {source.items_seen} лотов{source.current_category ? ` · ${source.current_category}` : ""}</small>
            </React.Fragment>
          ))}
        </div>
      )}
      {value.sync && !activeSync && (
        <div>
          <strong>Последний поиск лотов</strong>
          <span>{completedSources} из {sourceTotal} площадок завершено</span>
          {failedSources.length > 0 && (
            <small className="mapOperationProgressStatus">
              Не завершено: {failedSources.map((source) => source.source_system).join(", ")}
            </small>
          )}
        </div>
      )}
      <div>
        <strong>Координаты найдены — {geoLabel}</strong>
        <progress max={100} value={geoPercent ?? 0} />
        <span>{geoFound} из {geoTotal} с координатами · без координат {geoRemaining}</span>
        <small>
          Доступно сейчас: {eligibleNow} · ждут обычного retry: {waitingForRetry} · P7 очередь: {p7Held}
        </small>
        <small>
          Отложено: no-match {deferredNoMatch} · validation {deferredValidation} · без GEO-входа {deferredBadInput} · terminal {value.geocoding.terminal_failures}
        </small>
        {value.geocoding.eta_seconds != null && value.geocoding.eta_seconds > 0 && eligibleNow > 0 && (
          <small>
            Текущая доступная очередь: ≈ {durationLabel(value.geocoding.eta_seconds)}
            {completionTime ? ` · завершение около ${completionTime}` : ""}
            {value.geocoding.rate_per_second ? ` · ${value.geocoding.rate_per_second.toFixed(2)} лота/с` : ""}
          </small>
        )}
        {value.geocoding.drain_eta_seconds != null && value.geocoding.drain_eta_seconds > 0 && p7Held > 0 && (
          <small>
            P7 первичный проход: ≈ {durationLabel(value.geocoding.drain_eta_seconds)}
            {value.geocoding.rate_per_second ? ` · ${value.geocoding.rate_per_second.toFixed(2)} лота/с` : ""}
          </small>
        )}
        {fastDrain && ["queued", "running"].includes(fastDrain.status) && (
          <small className="mapOperationProgressStatus">
            P7 Fast Drain: {fastDrainProgress?.phase ?? fastDrain.status}
            {fastDrainProgress?.processed != null ? ` · обработано ${fastDrainProgress.processed}` : ""}
            {fastDrainProgress?.p7_held != null ? ` · осталось в held ${fastDrainProgress.p7_held}` : ""}
          </small>
        )}
        {eligibleNow === 0 && waitingForRetry > 0 && (
          <small className="mapOperationProgressStatus">
            Сейчас доступных задач нет{nextRetryTime ? ` · следующая попытка после ${nextRetryTime}` : ""}
          </small>
        )}
        {value.geocoding.paused && <small className="mapOperationProgressStatus">Приостановлено: текущий пакет безопасно завершается.</small>}
        {batch && <small>Запросы геокодера: {batch.resolved_queries ?? 0} из {batch.unique_queries ?? batch.queued ?? 0} · из кеша {batch.cache_hits ?? 0}</small>}
        {batch && <small>Текущий пакет: {batch.processed ?? 0} из {batch.queued ?? 0} · успешно {batch.geocoded ?? 0} · ошибок {batch.failed ?? 0}</small>}
        {isAdmin && (
          <div className="mapOperationProgressActions">
            {value.geocoding.paused
              ? <button type="button" disabled={controlBusy} onClick={onResume}>{controlBusy ? "Возобновляем…" : "Возобновить"}</button>
              : <button type="button" disabled={controlBusy} onClick={onPause}>{controlBusy ? "Приостанавливаем…" : "Пауза"}</button>}
          </div>
        )}
      </div>
      {journal.length > 0 && (
        <div className="mapOperationJournal">
          <div className="mapOperationJournalHeader">
            <strong>Журнал</strong>
            <span>последние процессы</span>
          </div>
          {journal.slice(0, 6).map((entry, index) => (
            <div className="mapOperationJournalRow" key={`${entry.kind}-${entry.title}-${entry.at ?? index}`}>
              <time dateTime={entry.at ?? undefined}>{journalTime(entry.at)}</time>
              <i data-status={entry.status} aria-hidden="true" />
              <div>
                <b>{entry.title}</b>
                <small>{entry.detail}{entry.percent != null ? ` · ${entry.percent.toFixed(1)}%` : ""}</small>
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function cadastreValue(value: unknown) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function CadastrePanel({
  result,
  detailsOpen,
  loading,
  onOpenDetails,
  onSelectAddress,
  onSelectObject,
}: {
  result: CadastreSearchResponse;
  detailsOpen: boolean;
  loading: boolean;
  onOpenDetails: () => void;
  onSelectAddress: (value: CadastreAddressSuggestion) => void;
  onSelectObject: (value: CadastreObject) => void;
}) {
  if (result.kind === "address_suggestions") {
    return (
      <section className="mapCadastrePanel" aria-label="Результаты поиска по адресу">
        <h2>По адресу</h2>
        {result.error && <MapState error>{result.error}</MapState>}
        {loading && <MapState>Поиск кадастровых объектов…</MapState>}
        {!loading && result.items.length === 0 && !result.error && (
          <MapState>Адреса не найдены</MapState>
        )}
        <div className="mapCadastreAddressList">
          {result.items.map((item) => (
            <button key={`${item.label}:${item.lat}:${item.lon}`} onClick={() => onSelectAddress(item)}>
              {item.label}
            </button>
          ))}
        </div>
      </section>
    );
  }

  if (result.kind === "cadastral_objects") {
    return (
      <section className="mapCadastrePanel" aria-label="Кадастровые объекты по адресу">
        <h2>Кадастровые объекты</h2>
        {result.error && <MapState error>{result.error}</MapState>}
        {loading && <MapState>Загрузка кадастровой карточки…</MapState>}
        {!loading && result.items.length === 0 && !result.error && (
          <MapState>Кадастровые объекты не найдены</MapState>
        )}
        <div className="mapCadastreAddressList">
          {result.items.map((item) => (
            <button
              key={item.cadastral_number || `${item.lat}:${item.lon}:${item.object_type}`}
              onClick={() => onSelectObject(item)}
              disabled={!item.cadastral_number}
            >
              <strong>{item.cadastral_number || "Без кадастрового номера"}</strong>
              {item.object_type && <small>{item.object_type}</small>}
              {item.address && <span>{item.address}</span>}
            </button>
          ))}
        </div>
      </section>
    );
  }

  const value = result.object;
  const number = value.cadastral_number || result.query;
  if (!detailsOpen) {
    return (
      <section className="mapCadastrePanel" aria-label="Кадастровый результат">
        <button className="mapCadastrePreview" onClick={onOpenDetails}>
          <strong>{number}</strong>
          {value.address && <span>{value.address}</span>}
        </button>
        {value.error && <MapState error>{value.error}</MapState>}
      </section>
    );
  }

  const info = Object.entries(value.info || {})
    .filter(([key, raw]) => key !== "Категория НСПД" && cadastreValue(raw));

  return (
    <aside className="mapCadastreDetails" aria-label="Кадастровая информация">
      <h2>{value.object_type ? `${value.object_type}: ${number}` : number}</h2>
      <strong className="mapCadastreNumber">{number}</strong>
      {Number.isFinite(value.lat) && Number.isFinite(value.lon) && (
        <div className="mapCadastreCoordinates">{value.lat} {value.lon}</div>
      )}
      {!value.has_boundary && <div className="mapCadastreBoundaryMissing">Без координат границ</div>}
      {value.address && <p>{value.address}</p>}
      {value.error && <MapState error>{value.error}</MapState>}
      {info.length > 0 && (
        <>
          <h3>Информация</h3>
          <dl className="mapCadastreInfo">
            {info.map(([key, raw]) => (
              <React.Fragment key={key}>
                <dt>{key}</dt>
                <dd>{cadastreValue(raw)}</dd>
              </React.Fragment>
            ))}
          </dl>
        </>
      )}
    </aside>
  );
}

function YandexDesktopMap({
  lots,
  tileEntries,
  mapDataset,
  directTileMode,
  directFilters,
  reviewMarkerUpdates,
  selectedCadastre,
  showCadastre,
  selectedLotId,
  selectedLotGeometry,
  addressPreviewRef,
  addressPreview,
  onAddressSearchError,
  active,
  onSelect,
  onClusterSelect,
  openPointIds,
  onPublicationGroups,
  onViewport,
  onRendered,
  onTileError,
}: {
  lots: MapMarkerLot[];
  tileEntries: Array<{ key: string; features: MapTileFeature[] }>;
  mapDataset: MapDataset | null;
  directTileMode: boolean;
  directFilters: DirectMapFilterQuery;
  reviewMarkerUpdates: Array<{ id: number; review_status: string }>;
  selectedCadastre: CadastreObject | null;
  showCadastre: boolean;
  selectedLotId: number | null;
  selectedLotGeometry: GeoJSON.GeoJsonObject | null;
  addressPreviewRef: React.RefObject<((address: string) => void) | null>;
  addressPreview?: { address: string } | null;
  onAddressSearchError: () => void;
  active: boolean;
  onSelect: (id: number, preview?: MapTileFeature | null) => void;
  onClusterSelect: (ids: number[], previews: MapTileFeature[]) => void;
  openPointIds: number[];
  onPublicationGroups: (groups: PublicationGroup[]) => void;
  onViewport: (bounds: [number, number, number, number], zoom: number) => void;
  onRendered: (durationMs: number, count: number) => void;
  onTileError: () => void;
}) {
  const frame = React.useRef<HTMLIFrameElement>(null);
  const channel = "bankrotai-map-v1";
  const [readyRevision, setReadyRevision] = React.useState(0);
  const directCompleted = React.useRef(new Map<string, YandexMapTilePayload>());
  const directInflight = React.useRef(new Map<string, Promise<YandexMapTilePayload>>());
  const directRequestRevision = React.useRef(0);
  const postCommand = React.useCallback(
    (type: string, payload: Record<string, unknown> = {}) => {
      frame.current?.contentWindow?.postMessage(
        { type, channel, ...payload },
        "*",
      );
    },
    [channel],
  );

  React.useLayoutEffect(() => {
    addressPreviewRef.current = (address) => postCommand("preview-address", { address });
    return () => { addressPreviewRef.current = null; };
  }, [addressPreviewRef, postCommand]);

  useYandexAddressPreview(active, addressPreview, readyRevision, postCommand, onAddressSearchError);

  const groupListener = React.useRef(onPublicationGroups);
  React.useLayoutEffect(() => { groupListener.current = onPublicationGroups; }, [onPublicationGroups]);
  const publicationResolver = React.useMemo(() => new MapPublicationResolver(id => fetchMapLotDetail(id, "grouping"), groups => {
    postCommand("set-publication-groups", { groups });
    if (groups.length) groupListener.current(groups);
  }), [postCommand]);
  React.useEffect(() => { publicationResolver.activate(); return () => publicationResolver.dispose(); }, [publicationResolver]);
  // Cached details can finish before the iframe's cluster-select message.
  React.useLayoutEffect(() => {
    if (openPointIds.length < 2) return;
    const groups = publicationResolver.groupsForPoint(openPointIds);
    if (groups?.length) groupListener.current(groups);
  }, [openPointIds, publicationResolver]);
  const reviewOverlay = React.useMemo(() => new MapReviewOverlay(fetchMapReviewStatuses,
    items => postCommand("apply-review-statuses", { items })), [postCommand]);
  const directFilterKey = directMapFilterSignature(directFilters);

  const loadDirectTile = React.useCallback((
    version: string,
    tile: TileCoordinate,
  ): Promise<YandexMapTilePayload> => fetchCachedYandexMapTile(
    directCompleted.current,
    directInflight.current,
    version,
    tile,
    directFilters,
    MAX_DIRECT_MAP_TILE_CACHE_ENTRIES,
    mapDataset?.tile_base_url || null,
    {
      layout: mapDataset?.object_store_layout,
      rootUrl: mapDataset?.bundle_root_url,
      manifestUrl: mapDataset?.bundle_manifest_url,
    },
  ), [
    directFilters,
    mapDataset?.tile_base_url,
    mapDataset?.object_store_layout,
    mapDataset?.bundle_root_url,
    mapDataset?.bundle_manifest_url,
  ]);
  const fulfillDirectTileRequest = React.useCallback(async (data: Record<string, unknown>) => {
    if (!directTileMode || !mapDataset) return;
    const version = String(data.version || "");
    const generation = Number(data.generation);
    const requestedFilterKey = String(data.filterKey || "");
    if (
      version !== mapDataset.version
      || requestedFilterKey !== directFilterKey
      || !Number.isFinite(generation)
    ) return;
    const normalize = (value: unknown): TileCoordinate[] =>
      (Array.isArray(value) ? value : [])
        .map((item) => {
          if (!item || typeof item !== "object") return null;
          const source = item as Record<string, unknown>;
          const z = Number(source.z);
          const x = Number(source.x);
          const y = Number(source.y);
          if (
            ![z, x, y].every(Number.isInteger)
            || z < 0
            || z > 14
            || x < 0
            || y < 0
            || x >= 2 ** z
            || y >= 2 ** z
          ) return null;
          return { z, x, y };
        })
        .filter((item): item is TileCoordinate => item !== null);

    const revision = ++directRequestRevision.current;
    const visible = normalize(data.visible);
    const prefetch = normalize(data.prefetch);
    const runPool = async (items: TileCoordinate[], concurrency: number, publish: boolean) => {
      let cursor = 0;
      const worker = async () => {
        while (cursor < items.length && revision === directRequestRevision.current) {
          const tile = items[cursor++];
          try {
            const payload = await loadDirectTile(version, tile);
            if (publish && revision === directRequestRevision.current) {
              postCommand("install-direct-tile", {
                generation,
                key: `${version}/${tile.z}/${tile.x}/${tile.y}`,
                payload,
              });
              reviewOverlay.request(payload.features
                .filter(feature => feature.properties.kind === "lot" && typeof feature.id === "number")
                .map(feature => Number(feature.id)));
            }
          } catch (error) {
            if (publish) {
              postCommand("direct-tile-failed", {
                generation,
                key: `${version}/${tile.z}/${tile.x}/${tile.y}`,
                message: error instanceof Error ? error.message : String(error),
              });
            }
          }
        }
      };
      await Promise.all(Array.from(
        { length: Math.min(Math.max(1, concurrency), items.length) },
        worker,
      ));
    };

    await runPool(
      visible,
      requestedFilterKey ? FILTERED_VISIBLE_TILE_CONCURRENCY : DIRECT_VISIBLE_TILE_CONCURRENCY,
      true,
    );
    if (!requestedFilterKey && revision === directRequestRevision.current) {
      void runPool(prefetch, DIRECT_PREFETCH_TILE_CONCURRENCY, false);
    }
  }, [directFilterKey, directTileMode, loadDirectTile, mapDataset, postCommand, reviewOverlay]);
  React.useEffect(() => {
    const receive = (event: MessageEvent) => {
      if (
        event.source !== frame.current?.contentWindow ||
        event.data?.channel !== channel
      )
        return;
      if (event.data?.type === "bankrotai-publication-candidates") void publicationResolver.resolve(event.data.lots || []);
      if (event.data?.type === "bankrotai-select") {
        const preview = event.data.preview && typeof event.data.preview === "object"
          ? event.data.preview as MapTileFeature
          : null;
        onSelect(Number(event.data.lotId), preview);
      }
      if (event.data?.type === "bankrotai-request-tiles")
        void fulfillDirectTileRequest(event.data as Record<string, unknown>);
      if (event.data?.type === "bankrotai-visible-lots" && Array.isArray(event.data.ids))
        reviewOverlay.request(event.data.ids.filter((id: unknown) => Number.isSafeInteger(id)));
      if (event.data?.type === "bankrotai-cluster-select")
        onClusterSelect(
          Array.isArray(event.data.lotIds)
            ? event.data.lotIds.map(Number).filter(Number.isFinite)
            : [],
          Array.isArray(event.data.lots) ? event.data.lots : [],
        );
      if (event.data?.type === "bankrotai-ready")
        setReadyRevision((value) => value + 1);
      if (event.data?.type === "bankrotai-viewport")
        onViewport(event.data.bounds, Number(event.data.zoom));
      if (event.data?.type === "bankrotai-rendered")
        onRendered(Number(event.data.durationMs), Number(event.data.count));
      if (event.data?.type === "bankrotai-direct-tile-error") onTileError();
      if (event.data?.type === "bankrotai-address-search-error") onAddressSearchError();
    };
    window.addEventListener("message", receive);
    return () => window.removeEventListener("message", receive);
  }, [channel, fulfillDirectTileRequest, onClusterSelect, onRendered, onSelect, onViewport, onTileError, onAddressSearchError, publicationResolver, reviewOverlay]);

  React.useEffect(() => {
    if (readyRevision) postCommand("replace-lots", { lots });
  }, [lots, postCommand, readyRevision]);
  React.useEffect(() => {
    if (readyRevision && !directTileMode) {
      postCommand("sync-tiles", { entries: tileEntries });
      reviewOverlay.request(tileEntries.flatMap(entry => entry.features)
        .filter(feature => feature.kind === "lot").map(feature => Number(feature.id)));
    }
  }, [directTileMode, postCommand, readyRevision, tileEntries, reviewOverlay]);
  React.useEffect(() => {
    if (!readyRevision) return;
    postCommand("set-direct-dataset", {
      enabled: directTileMode,
      dataset: directTileMode ? mapDataset : null,
      filterKey: directFilterKey,
    });
    if (directTileMode && !directFilterKey && mapDataset) {
      reviewOverlay.request((mapDataset.bootstrap_tiles || []).flatMap(tile => tile.payload.features)
        .filter(feature => feature.properties.kind === "lot").map(feature => Number(feature.id)));
    }
  }, [directFilterKey, directTileMode, mapDataset, postCommand, readyRevision, reviewOverlay]);
  React.useEffect(() => {
    reviewOverlay.commit(reviewMarkerUpdates);
    if (readyRevision) postCommand("commit-review-statuses", { items: reviewMarkerUpdates });
  }, [postCommand, readyRevision, reviewMarkerUpdates, reviewOverlay]);
  React.useEffect(() => {
    if (readyRevision) postCommand("select-lot", { lotId: selectedLotId });
  }, [postCommand, readyRevision, selectedLotId]);
  React.useEffect(() => {
    if (readyRevision)
      postCommand("toggle-cadastre", { enabled: showCadastre });
  }, [postCommand, readyRevision, showCadastre]);
  React.useEffect(() => {
    if (readyRevision)
      postCommand("show-cadastre-result", { value: selectedCadastre });
  }, [postCommand, readyRevision, selectedCadastre]);
  React.useEffect(() => {
    if (readyRevision)
      postCommand("show-selected-geometry", { value: selectedLotGeometry });
  }, [postCommand, readyRevision, selectedLotGeometry]);
  React.useEffect(() => {
    if (readyRevision && active) postCommand("resume");
  }, [active, postCommand, readyRevision]);

  const yandexMapsUrl = yandexMapsApiUrl(import.meta.env.VITE_YANDEX_MAPS_API_KEY);
  const html = React.useMemo(
    () => `<!doctype html><html><head><meta charset="utf-8"><script src="${yandexMapsUrl}"></script><style>
html,body,#map{height:100%;margin:0}body{font:13px Arial,sans-serif;overflow:hidden}.hint{position:absolute;z-index:5;left:12px;top:12px;background:#fff;border:1px solid #cbd2dc;border-radius:4px;padding:9px 12px;color:#42526b;box-shadow:0 2px 8px #0002}
</style></head><body><div id="map"></div><div id="hint" class="hint">Загрузка Яндекс.Карт…</div><script>
const channel=${safeScriptJson(channel)};const instanceId=(crypto.randomUUID?crypto.randomUUID():String(Date.now())+Math.random());let map=null;let manager=null;let legacyManager=null;let tileManager=null;let lots=[];let mode='legacy';const tileObjects=new Map();const tileLots=new Map();let directEnabled=false;let directDataset=null;let directFilterKey='';let directGeneration=0;let directWanted=new Set();let directTimer=null;let cad=null;let selectedGeometry=null;let showCad=true;let selectedId=null;let pending=[];let overlayObjects=[];let viewportTimer=null;
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[c]));}
function send(type,payload={}){parent.postMessage({type,channel,...payload},'*');}
function convert(coords){if(!Array.isArray(coords))return coords;if(coords.length===2&&typeof coords[0]==='number')return[coords[1],coords[0]];return coords.map(convert);}
function clearOverlays(){overlayObjects.forEach(item=>map.geoObjects.remove(item));overlayObjects=[];}
function activateManager(next){if(manager===next)return;if(manager)map.geoObjects.remove(manager);manager=next;map.geoObjects.add(manager);}
function addGeometry(value,style){if(!value||!value.type||!value.coordinates)return[];const sets=value.type==='MultiPolygon'?value.coordinates:[value.coordinates],created=[];sets.forEach(coords=>{const polygon=new ymaps.Polygon(convert(coords),{},style);map.geoObjects.add(polygon);overlayObjects.push(polygon);created.push(polygon);});return created;}
function mergeBounds(items){const values=items.map(item=>item.geometry?.getBounds?.()).filter(Boolean);if(!values.length)return null;return values.reduce((acc,b)=>[[Math.min(acc[0][0],b[0][0]),Math.min(acc[0][1],b[0][1])],[Math.max(acc[1][0],b[1][0]),Math.max(acc[1][1],b[1][1])]]);}
function renderOverlays(focus=false){if(!map)return;clearOverlays();let cadPolygons=[];if(cad&&Number.isFinite(cad.lat)&&Number.isFinite(cad.lon)){const point=new ymaps.Placemark([cad.lat,cad.lon],{balloonContent:esc(cad.cadastral_number||cad.address||'Кадастровый объект')},{preset:'islands#violetDotIcon'});map.geoObjects.add(point);overlayObjects.push(point);if(showCad&&cad.geometry)cadPolygons=addGeometry(cad.geometry,{strokeColor:'#7c3aed',strokeWidth:3,fillColor:'#7c3aed22'});if(focus){const bounds=mergeBounds(cadPolygons);if(bounds)map.setBounds(bounds,{checkZoomRange:true,zoomMargin:44});else map.setCenter([cad.lat,cad.lon],Math.max(map.getZoom(),16));}}if(showCad&&selectedGeometry)addGeometry(selectedGeometry,{strokeColor:'#2468d8',strokeWidth:3,fillColor:'#2468d822'});}
${MAP_MARKER_RUNTIME}
${MAP_SELECTION_SCRIPT}
function directTileXY(lat,lon,z){const scale=2**z,x=Math.max(0,Math.min(scale-1,Math.floor((lon+180)/360*scale))),bounded=Math.max(-85.05112878,Math.min(85.05112878,lat)),rad=bounded*Math.PI/180,y=Math.max(0,Math.min(scale-1,Math.floor((1-Math.asinh(Math.tan(rad))/Math.PI)/2*scale)));return{x,y};}
function directVisibleTiles(){if(!map)return[];const z=Math.min(14,Math.max(0,Math.floor(map.getZoom()))),scale=2**z,b=map.getBounds(),west=b[0][1],south=b[0][0],east=b[1][1],north=b[1][0],nw=directTileXY(north,west,z),se=directTileXY(south,east,z),ranges=west<=east?[[nw.x,se.x]]:[[nw.x,scale-1],[0,se.x]],items=[];for(const[x0,x1]of ranges)for(let x=x0;x<=x1;x++)for(let y=nw.y;y<=se.y;y++)items.push({z,x,y,key:z+'/'+x+'/'+y});return items;}
function directNeighborTiles(visible){if(!visible.length)return[];const z=visible[0].z,scale=2**z,existing=new Set(visible.map(t=>t.key)),result=new Map();for(const tile of visible)for(let dx=-1;dx<=1;dx++)for(let dy=-1;dy<=1;dy++){if(dx===0&&dy===0)continue;const x=(tile.x+dx+scale)%scale,y=Math.max(0,Math.min(scale-1,tile.y+dy)),key=z+'/'+x+'/'+y;if(!existing.has(key))result.set(key,{z,x,y,key});}return[...result.values()];}
function scheduleDirectTiles(){if(!directEnabled)return;clearTimeout(directTimer);directTimer=setTimeout(requestDirectTiles,70);}
function emitViewport(){if(!map)return;const bounds=map.getBounds();send('bankrotai-viewport',{bounds:[bounds[0][1],bounds[0][0],bounds[1][1],bounds[1][0]],zoom:map.getZoom()});}
function scheduleViewport(){clearTimeout(viewportTimer);viewportTimer=setTimeout(emitViewport,180);}
// Native search results stay in SearchControl; do not read coordinates or inject them into the lot manager.
function previewAddress(address){if(typeof address!=='string'||!address.trim()||address.length>500)return;try{const control=map.controls.get('searchControl');control.search(address).then(()=>{},()=>send('bankrotai-address-search-error'));}catch{send('bankrotai-address-search-error');}}
function command(data){if(!map){pending.push(data);return;}if(data.type==='replace-lots'){lots=Array.isArray(data.lots)?data.lots:[];if(mode!=='tiles'&&mode!=='direct')renderLots();}else if(data.type==='sync-tiles'&&!directEnabled){syncTiles(Array.isArray(data.entries)?data.entries:[]);}else if(data.type==='set-direct-dataset'){setDirectDataset(data.enabled,data.dataset||null,data.filterKey||'');}else if(data.type==='install-direct-tile'){if(directWanted.has(data.key))installDirectPayload(data.key,data.payload,Number(data.generation));}else if(data.type==='direct-tile-failed'){if(Number(data.generation)===directGeneration){lastDirectSignature='';send('bankrotai-direct-tile-error',{key:data.key,message:data.message});}}else if(data.type==='update-lot-review'){updateTileReview(data.lotId,data.status);}else if(data.type==='commit-review-statuses'){commitReviewStatuses(data.items);}else if(data.type==='apply-review-statuses'){applyReviewStatuses(data.items);}else if(data.type==='set-publication-groups'){applyPublicationGroups(data.groups);}else if(data.type==='select-lot'){updateSelection(data.lotId,true);}else if(data.type==='toggle-cadastre'){showCad=Boolean(data.enabled);renderOverlays(false);}else if(data.type==='show-cadastre-result'){cad=data.value||null;renderOverlays(Boolean(cad));}else if(data.type==='show-selected-geometry'){selectedGeometry=data.value||null;renderOverlays(false);}else if(data.type==='preview-address'){previewAddress(data.address);}else if(data.type==='resume'){map.container.fitToViewport();scheduleViewport();scheduleDirectTiles();}}
window.addEventListener('message',event=>{if(event.source!==parent||event.data?.channel!==channel)return;command(event.data);});
function init(){map=new ymaps.Map('map',{center:[57.6261,39.8845],zoom:7,controls:['zoomControl','typeSelector','fullscreenControl','geolocationControl','searchControl']},{searchControlProvider:'yandex#map',searchControlUseMapBounds:false,searchControlStrictBounds:false,searchControlNoSuggestPanel:true,searchControlPlaceholderContent:'Поиск адреса в Яндекс Картах'});legacyManager=new ymaps.ObjectManager({clusterize:true,gridSize:64,clusterDisableClickZoom:false});legacyManager.clusters.options.set({preset:'islands#darkBlueClusterIcons'});legacyManager.objects.events.add('click',event=>selectMapObject(event.get('objectId')));legacyManager.clusters.events.add('click',event=>{const clusterId=event.get('objectId');const cluster=legacyManager.clusters.getById(clusterId);if(clusterSelection(clusterId,cluster?.properties?.geoObjects))event.preventDefault?.();});tileManager=new ymaps.ObjectManager({clusterize:false});tileManager.objects.events.add('click',event=>selectMapObject(event.get('objectId')));manager=legacyManager;map.geoObjects.add(manager);map.events.add('boundschange',()=>{scheduleViewport();scheduleDirectTiles();});window.bankrotaiDebug={instanceId,getViewport:()=>({center:map.getCenter(),zoom:map.getZoom(),instanceId}),setViewport:(center,zoom)=>map.setCenter(center,zoom),getLotReview:id=>tileLots.get(Number(id))?.review_status??lots.find(l=>Number(l.id)===Number(id))?.review_status??null,clickObject:id=>manager.objects.events.fire('click',{objectId:id}),clickCoincident:ids=>clusterSelection('debug',lots.filter(l=>ids.map(Number).includes(Number(l.id))).map(feature)),getObjectCount:()=>manager.objects.getLength()};pending.splice(0).forEach(command);document.getElementById('hint').style.display='none';send('bankrotai-ready');scheduleViewport();}
window.setInterval(() => {
  if (!map || document.hidden) return;
  const ids = mode === 'legacy' ? lots.map(l => Number(l.id)) : [...tileLots.keys()];
  if (ids.length) send('bankrotai-visible-lots', {ids});
}, 60000);
if(window.ymaps){ymaps.ready(init);}else{document.getElementById('hint').textContent='Яндекс.Карты недоступны. Проверьте сеть или блокировщик.';}
</script></body></html>`,
    [channel, yandexMapsUrl],
  );

  return (
    <iframe
      ref={frame}
      className="yandexDesktopFrame"
      title="Яндекс.Карта лотов"
      srcDoc={html}
      sandbox="allow-scripts"
    />
  );
}
function SourceButton({
  label,
  url,
  kind,
}: {
  label: string;
  url: string | null;
  kind?: string;
}) {
  const safeUrl = safeExternalUrl(url);
  return (
    <button
      className="mapSourceButton"
      data-kind={kind}
      disabled={!safeUrl}
      onClick={() =>
        safeUrl && window.open(safeUrl, "_blank", "noopener,noreferrer")
      }
    >
      {label}
      {safeUrl && <ExternalLink size={13} />}
    </button>
  );
}

function LotPreview({
  lot,
  isAdmin,
  onClose,
  onReview,
  onSplit,
  detailLoading,
  detailError,
  onPreviewAddress,
  addressPreviewError,
}: {
  lot: MapLot;
  isAdmin: boolean;
  onClose: () => void;
  onReview: (status: string) => void;
  onSplit: (processedLotId: number) => void;
  detailLoading: boolean;
  detailError: string;
  onPreviewAddress: (address: string) => void;
  addressPreviewError: string;
}) {
  const images = lot.image_urls.length
    ? lot.image_urls
    : lot.image_url
      ? [lot.image_url]
      : [];
  const [imageIndex, setImageIndex] = React.useState(0);
  const viewer = React.useRef<HTMLDialogElement>(null);
  const photo = React.useRef<HTMLImageElement>(null);
  React.useEffect(() => {
    const dialog = viewer.current;
    const img = photo.current;
    if (!dialog || !img) return;
    let scale = 1, x = 0, y = 0;
    let drag: { left: number; top: number; x: number; y: number } | null = null;
    let moved = false;
    function render() {
      if (!img || !dialog) return;
      const fit = Math.min(dialog.clientWidth / img.naturalWidth, dialog.clientHeight / img.naturalHeight);
      const limitX = Math.max(0, (img.naturalWidth * fit * scale - dialog.clientWidth) / 2);
      const limitY = Math.max(0, (img.naturalHeight * fit * scale - dialog.clientHeight) / 2);
      x = Math.max(-limitX, Math.min(limitX, x));
      y = Math.max(-limitY, Math.min(limitY, y));
      img.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
    }
    const reset = () => {
      scale = 1;
      x = y = 0;
      drag = null;
      img.style.transform = "";
    };
    const wheel = (event: WheelEvent) => {
      event.preventDefault();
      if (!img.naturalWidth) return;
      const delta = event.deltaY * (event.deltaMode ? 16 : 1);
      const next = Math.min(6, Math.max(1, scale * Math.exp(-delta * 0.002)));
      const ratio = next / scale;
      x += (event.clientX - dialog.clientWidth / 2 - x) * (1 - ratio);
      y += (event.clientY - dialog.clientHeight / 2 - y) * (1 - ratio);
      scale = next;
      render();
    };
    const down = (event: PointerEvent) => {
      moved = false;
      if (scale === 1 || event.button !== 0 || !(event.target instanceof Element)) return;
      const target = event.target.closest(".mapPreviewArrow, img");
      if (!target) return;
      target.setPointerCapture(event.pointerId);
      drag = { left: event.clientX, top: event.clientY, x, y };
    };
    const move = (event: PointerEvent) => {
      if (!drag || !event.buttons) return;
      const dx = event.clientX - drag.left, dy = event.clientY - drag.top;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      moved = true;
      x = drag.x + dx;
      y = drag.y + dy;
      render();
    };
    const up = () => { drag = null; };
    const click = (event: MouseEvent) => {
      if (moved && event.detail) event.stopPropagation();
      moved = false;
    };
    const controller = new AbortController();
    const { signal } = controller;
    dialog.addEventListener("wheel", wheel, { passive: false, signal });
    dialog.addEventListener("pointerdown", down, { signal });
    dialog.addEventListener("pointermove", move, { signal });
    dialog.addEventListener("pointerup", up, { signal });
    dialog.addEventListener("pointercancel", up, { signal });
    dialog.addEventListener("click", click, { capture: true, signal });
    dialog.addEventListener("close", reset, { signal });
    window.addEventListener("resize", reset, { signal });
    return () => { controller.abort(); reset(); };
  }, [lot.id, images[imageIndex]]);
  const step = (delta: number) =>
    setImageIndex((i) => (i + delta + images.length) % images.length);
  React.useEffect(() => setImageIndex(0), [lot.id]);

  return (
    <aside className="mapLotPreview" aria-label="Карточка выбранного лота">
      <button className="mapPreviewClose" title="Закрыть" onClick={onClose}>
        <X size={21} />
      </button>
      <div className="mapPreviewMedia">
        {images.length ? (
          <button type="button" className="lotPhotoOpen" aria-label="Открыть фото на весь экран"
            onClick={() => viewer.current?.showModal()}>
            <img draggable={false} src={images[imageIndex]} alt="Фотография лота" />
          </button>
        ) : (
          <div className="mapPreviewPlaceholder">
            Фотография лота отсутствует
          </div>
        )}
        {images.length > 1 && (
          <>
            <button
              className="mapPreviewArrow mapPreviewArrow--left"
              aria-label="Предыдущее фото"
              onClick={() =>
                setImageIndex((imageIndex - 1 + images.length) % images.length)
              }
            >
              <ChevronLeft />
            </button>
            <button
              className="mapPreviewArrow mapPreviewArrow--right"
              aria-label="Следующее фото"
              onClick={() => setImageIndex((imageIndex + 1) % images.length)}
            >
              <ChevronRight />
            </button>
            <span className="mapPreviewCounter">
              {imageIndex + 1} / {images.length}
            </span>
          </>
        )}
      </div>
      {images.length > 0 && (
        <dialog key={lot.id} ref={viewer} className="lotPhotoViewer" aria-label="Фотографии лота"
          onKeyDown={(event) => {
            event.stopPropagation();
            if (event.key === "ArrowLeft") step(-1);
            if (event.key === "ArrowRight") step(1);
          }}>
          <button type="button" className="lotPhotoClose" aria-label="Закрыть просмотр"
            onClick={() => viewer.current?.close()}>
            <X size={26} />
          </button>
          <img ref={photo} draggable={false} src={images[imageIndex]} alt="Увеличенная фотография лота" />
          {images.length > 1 && (
            <>
              <button className="mapPreviewArrow mapPreviewArrow--left" aria-label="Предыдущее фото" onClick={() => step(-1)}>
                <ChevronLeft />
              </button>
              <button className="mapPreviewArrow mapPreviewArrow--right" aria-label="Следующее фото" onClick={() => step(1)}>
                <ChevronRight />
              </button>
              <span className="mapPreviewCounter" aria-live="polite">{imageIndex + 1} / {images.length}</span>
            </>
          )}
        </dialog>
      )}
      <div className="mapPreviewBody">
        <span className="mapPreviewSource">
          {lot.source_name || lot.source}
        </span>
        <h2>{lot.title}</h2>
        {lot.status_verification?.state === "needs_review" && (
          <p role="note">Сохранённый срок прошёл. Текущий статус нужно сверить с площадкой.</p>
        )}
        {lot.status_verification?.state === "source_access_error" && (
          <p role="note">Не удалось проверить статус на площадке. Карточка может быть неактуальна.</p>
        )}
        {lot.status_verification?.state === "terminal_pending" && (
          <p role="note">Площадка сообщила о завершении торгов. Карта ещё не обновлена.</p>
        )}
        {lot.confidence === "locality" && <p role="note"><strong>Примерное расположение</strong> · На карте отмечен центр населённого пункта. Точное место объекта неизвестно.</p>}
        <p className="mapPreviewDescription">
          {lot.description || lot.address || "Описание отсутствует"}
        </p>
        <strong className="mapPreviewPrice">
          {money(lot.current_price ?? lot.start_price)}
        </strong>
        {lot.price_observed_at && (
          <small className="mapPreviewPriceObserved">
            Цена актуальна на {formatMoscowDate(lot.price_observed_at)} МСК
          </small>
        )}
        <dl className="mapPreviewDetails">
          {lot.minimum_price !== null && (
            <>
              <dt>Минимальная цена:</dt>
              <dd>{money(lot.minimum_price)}</dd>
            </>
          )}
          {lot.next_interval_price !== null && (
            <>
              <dt>Следующая цена:</dt>
              <dd>
                {money(lot.next_interval_price)}
                {lot.next_price_reduction_at
                  ? ` с ${formatMoscowDate(lot.next_price_reduction_at)} МСК`
                  : ""}
              </dd>
            </>
          )}
          {lot.next_interval_price === null && lot.next_price_reduction_at && (
            <>
              <dt>Текущий ценовой период до:</dt>
              <dd>{formatMoscowDate(lot.next_price_reduction_at)} МСК</dd>
            </>
          )}
          <dt>Адрес:</dt>
          <dd>{lot.address || ""}</dd>
          <dt>Кадастр:</dt>
          <dd>{lot.cadastral_number || ""}</dd>
          {!lot.application_start_at && lot.application_start_day && <>
            <dt>Начало приёма заявок:</dt>
            <dd>{lot.application_start_day.split("-").reverse().join(".")} (время не указано)</dd>
          </>}
          {lot.application_start_at && <>
            <dt>Начало приёма заявок:</dt>
            <dd>{formatMoscowDate(lot.application_start_at)} {applicationZone(lot)}</dd>
          </>}
          <dt>Подача заявок до:</dt>
          <dd>
            {lot.application_deadline
              ? `${formatMoscowDate(lot.application_deadline)} ${applicationZone(lot)}`
              : lot.unverified_auction_fields?.includes("application_deadline")
                ? "Требует проверки на площадке" : ""}
          </dd>
          <dt>Торги:</dt>
          <dd>{auctionTimingText(lot)}</dd>
          {lot.result_at && <>
            <dt>Подведение итогов:</dt>
            <dd>{formatMoscowDate(lot.result_at)} МСК</dd>
          </>}
          {lot.procedure_number && (
            <>
              <dt>Процедура:</dt>
              <dd>{lot.procedure_number}</dd>
            </>
          )}
        </dl>
        <YandexAddressLink address={lot.address} onPreview={onPreviewAddress} />
        {addressPreviewError && <MapState>{addressPreviewError}</MapState>}
        <div className="mapSourceGrid">
          <SourceButton label="Источник" url={lot.source_url} />
          <SourceButton label="ГИС Торги" url={lot.gis_torgi_url} kind="gis" />
          <SourceButton label="ЭТП" url={lot.etp_url} kind="etp" />
          <SourceButton
            label="Торги РФ"
            url={lot.torgi_russia_url}
            kind="russia"
          />
        </div>
        {detailLoading && <MapState>Загрузка полной карточки…</MapState>}
        {detailError && <MapState error>{detailError}</MapState>}
        {(lot.lat == null || lot.lon == null) && (
          <MapState>Координаты требуют проверки. Метка из предыдущей версии карты может быть неточной.</MapState>
        )}
        <details className="mapPublications" open={lot.sources.length > 1}>
          <summary>Объединено публикаций: {lot.sources.length}</summary>
          <div>
            {lot.sources.map((source) => (
              <article key={`${source.processed_lot_id}-${source.external_id}`}>
                <div>
                  <strong>{source.source_system}</strong>
                  {source.round_deadline && (
                    <span>{source.is_primary ? "Последние торги" : "Публикация"} · заявки до {formatMoscowDate(source.round_deadline)} МСК</span>
                  )}
                  <span>Лот №{source.external_id}</span>
                  <small>
                    {source.title} · {money(source.price)}
                  </small>
                </div>
                <div className="mapPublicationActions">
                  <SourceButton label="Открыть" url={source.url} />
                  {isAdmin && !source.is_primary && !lot.display_publication_ids?.includes(source.processed_lot_id) && (
                    <button
                      className="mapSplitButton"
                      onClick={() => onSplit(source.processed_lot_id)}
                    >
                      Ошибочно объединены — разделить
                    </button>
                  )}
                </div>
              </article>
            ))}
          </div>
        </details>
        <LotIssueReport lotId={lot.id} />
        <h3 className="mapReviewTitle">Оценка лота</h3>
        <div className="mapReviewButtons">
          <button
            className={lot.review_status === "approved" ? "active" : ""}
            data-status="approved"
            onClick={() => onReview("approved")}
          >
            <Check />
            Интересен
          </button>
          <button
            className={lot.review_status === "maybe" ? "active" : ""}
            data-status="maybe"
            onClick={() => onReview("maybe")}
          >
            <b>?</b>Сомневаюсь
          </button>
          <button
            className={lot.review_status === "rejected" ? "active" : ""}
            data-status="rejected"
            onClick={() => onReview("rejected")}
          >
            <X />
            Плохой
          </button>
        </div>
      </div>
    </aside>
  );
}

function LotPreviewLoading({
  marker,
  error,
  onClose,
}: {
  marker: MapTileFeature | null;
  error: string;
  onClose: () => void;
}) {
  return (
    <aside className="mapLotPreview" aria-label="Карточка выбранного лота">
      <button className="mapPreviewClose" title="Закрыть" onClick={onClose}>
        <X size={21} />
      </button>
      <div className="mapPreviewBody">
        <span className="mapPreviewSource">Выбранный лот</span>
        <h2>{marker?.title || "Загрузка карточки…"}</h2>
        {(marker?.current_price != null || marker?.start_price != null) && (
          <strong className="mapPreviewPrice">
            {money(marker.current_price ?? marker.start_price)}
          </strong>
        )}
        <dl className="mapPreviewDetails">
          <dt>Адрес:</dt>
          <dd></dd>
          <dt>Кадастр:</dt>
          <dd></dd>
          <dt>Подача заявок до:</dt>
          <dd></dd>
          <dt>Торги:</dt>
          <dd></dd>
        </dl>
        <MapState error={Boolean(error)}>
          {error || "Загрузка описания и действий с лотом…"}
        </MapState>
      </div>
    </aside>
  );
}

function relativeUpdate(value: string | null, now: number) {
  if (!value) return "время обновления неизвестно";
  const elapsed = Math.max(0, now - new Date(value).getTime());
  const minutes = Math.floor(elapsed / 60_000);
  if (minutes < 1) return "обновлено только что";
  if (minutes < 60) return `обновлено ${minutes} мин назад`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `обновлено ${hours} ч назад`;
  return `обновлено ${Math.floor(hours / 24)} дн назад`;
}

export function MapView({
  refreshToken,
  favoritesOnly = false,
  addressPreview = null,
  active = true,
  onFavoriteCount,
  statusContent,
}: {
  refreshToken: number;
  favoritesOnly?: boolean;
  addressPreview?: { address: string } | null;
  active?: boolean;
  onFavoriteCount?: (count: number) => void;
  statusContent?: React.ReactNode;
}) {
  const [lots, setLots] = React.useState<MapMarkerLot[]>([]);
  const [selectedLot, setSelectedLot] = React.useState<MapLot | null>(null);
  const [selectedTilePreview, setSelectedTilePreview] = React.useState<MapTileFeature | null>(null);
  const [detailLoading, setDetailLoading] = React.useState(false);
  const [detailError, setDetailError] = React.useState("");
  const [viewport, setViewport] = React.useState<[number, number, number, number] | null>(null);
  const [viewportZoom, setViewportZoom] = React.useState(7);
  const [mapDataset, setMapDataset] = React.useState<MapDataset | null>(null);
  const [mapDatasetStatus, setMapDatasetStatus] = React.useState<"loading" | "ready" | "unavailable">("loading");
  const [tileEntries, setTileEntries] = React.useState<Array<{ key: string; features: MapTileFeature[] }>>([]);
  const [directRenderedCount, setDirectRenderedCount] = React.useState(0);
  const [reviewMarkerUpdates, setReviewMarkerUpdates] = React.useState<Array<{ id: number; review_status: string }>>([]);
  const reviewWrites = React.useRef(new Map<number, Promise<unknown>>());
  const [viewportLimit, setViewportLimit] = React.useState(250);
  const requestRevision = React.useRef(0);
  const datasetRequestRevision = React.useRef(0);
  const tileRequestRevision = React.useRef(0);
  const completedTileCache = React.useRef(new Map<string, MapTilePayload>());
  const inflightTileRequests = React.useRef(new Map<string, Promise<MapTilePayload>>());
  const tileRequestController = React.useRef<AbortController | null>(null);
  const visibleTileSetSignature = React.useRef<string | null>(null);
  const requestController = React.useRef<AbortController | null>(null);
  const reviewOverrides = React.useRef(new Map<number, string>());
  const hasRenderedLots = React.useRef(false);
  const [statistics, setStatistics] = React.useState({
    total: 0,
    mapped: 0,
    withoutCoordinates: 0,
    returned: 0,
    limit: 0,
    truncated: false,
    updatedAt: null as string | null,
    exact: true,
  });
  const [timings, setTimings] = React.useState({ api: 0, server: 0, render: 0, cached: false });
  const [clock, setClock] = React.useState(Date.now());
  const [regions, setRegions] = React.useState<RegionOption[]>([]);
  const [sourceOptions, setSourceOptions] = React.useState<MapSourceOption[]>([]);
  const [error, setError] = React.useState("");
  const [message, setMessage] = React.useState("");
  const [mapNotice, setMapNotice] = React.useState("");
  const [loading, setLoading] = React.useState(false);
  const [isAdmin, setIsAdmin] = React.useState(false);
  const [qaMode, setQaMode] = React.useState(false);
  const qa = useEtpQa(isAdmin && qaMode);
  const [cadQuery, setCadQuery] = React.useState("");
  const [cadSearch, setCadSearch] = React.useState<CadastreSearchResponse | null>(null);
  const [cad, setCad] = React.useState<CadastreObject | null>(null);
  const [cadDetailsOpen, setCadDetailsOpen] = React.useState(false);
  const [cadLoading, setCadLoading] = React.useState(false);
  const [showCadastre, setShowCadastre] = React.useState(true);
  const [selectedLotId, setSelectedLotId] = React.useState<number | null>(null);
  const addressPreviewRef = React.useRef<((address: string) => void) | null>(null);
  const [addressPreviewError, setAddressPreviewError] = React.useState("");
  React.useEffect(() => setAddressPreviewError(""), [selectedLotId]);
  const [coincidentLotIds, setCoincidentLotIds] = React.useState<number[]>([]);
  const [selectedPublicationIds, setSelectedPublicationIds] = React.useState<number[]>([]);
  const [coincidentPreviews, setCoincidentPreviews] = React.useState<MapTileFeature[]>([]);
  const reportAddressSearchError = React.useCallback(() => setAddressPreviewError("Поиск адреса Яндекс недоступен. Используйте ссылку на Яндекс Карты."), []);
  React.useEffect(() => {
    if (!addressPreview) return;
    setAddressPreviewError("");
    setSelectedLotId(null);
    setSelectedLot(null);
    setCoincidentLotIds([]);
    setSelectedPublicationIds([]);
    setCoincidentPreviews([]);
    setCadSearch(null);
    setCad(null);
    setQaMode(false);
  }, [addressPreview]);
  const [filters, setFilters] = React.useState<MapFilterState>({ ...EMPTY_MAP_FILTERS });
  const [appliedFilters, setAppliedFilters] = React.useState<MapFilterState>({ ...EMPTY_MAP_FILTERS });
  const [syncing, setSyncing] = React.useState(false);
  const [operationProgress, setOperationProgress] = React.useState<OperationsProgress | null>(null);
  const [geocodingControlBusy, setGeocodingControlBusy] = React.useState(false);
  const filterUi = mapFilterUiState(filters, appliedFilters);
  const tileMode = !favoritesOnly && !appliedFilters.region && !appliedFilters.minPrice && !appliedFilters.maxPrice && !(appliedFilters.sources?.length);
  const directTileMode = DIRECT_MAP_TILES && !favoritesOnly;
  const directFilters = React.useMemo<DirectMapFilterQuery>(() => ({
    region_code: appliedFilters.region || undefined,
    sources: appliedFilters.sources?.length ? [...appliedFilters.sources].sort().join(",") : undefined,
    min_start_price: appliedFilters.minPrice ? Number(appliedFilters.minPrice) : undefined,
    max_start_price: appliedFilters.maxPrice ? Number(appliedFilters.maxPrice) : undefined,
  }), [appliedFilters.maxPrice, appliedFilters.minPrice, appliedFilters.region, appliedFilters.sources]);
  const directFilterKey = directMapFilterSignature(directFilters);
  const visibleMapObjects = directTileMode
    ? directRenderedCount
    : tileMode && mapDataset
      ? tileEntries.reduce((count, entry) => count + entry.features.length, 0)
      : lots.length;
  const applyResponse = React.useCallback((response: Awaited<ReturnType<typeof fetchMapLotsSWR>>["data"], cached: boolean, apiMs = 0) => {
    hasRenderedLots.current = true;
    setLots(
      response.items.map((lot) => ({
        ...lot,
        review_status: reviewOverrides.current.get(lot.id) ?? lot.review_status,
      })),
    );
    setStatistics({
      total: response.total,
      mapped: response.mapped_total ?? response.items.length,
      withoutCoordinates:
        response.without_coordinates ??
        Math.max(response.total - response.items.length, 0),
      returned: response.returned ?? response.items.length,
      limit: response.limit ?? response.items.length,
      truncated: response.truncated ?? false,
      updatedAt: response.updated_at,
      exact: response.statistics_exact !== false,
    });
    setTimings((value) => ({
      ...value,
      api: apiMs,
      server: response.timings?.server_ms ?? 0,
      cached,
    }));
  }, []);

  const load = React.useCallback(
    async (
      applied = appliedFilters,
    ) => {
      if (tileMode || directTileMode) return;
      if (!favoritesOnly && !viewport) return;
      const revision = ++requestRevision.current;
      requestController.current?.abort();
      const controller = new AbortController();
      requestController.current = controller;
      setLoading(true);
      setError("");
      setMapNotice("");
      try {
        const query = favoritesOnly
          ? { region_code: applied.region || undefined, sources: applied.sources?.length ? [...applied.sources].sort().join(",") : undefined, review_status: "approved" as const }
          : {
              region_code: applied.region || undefined,
              sources: applied.sources?.length ? [...applied.sources].sort().join(",") : undefined,
              min_start_price: applied.minPrice ? Number(applied.minPrice) : undefined,
              max_start_price: applied.maxPrice ? Number(applied.maxPrice) : undefined,
              west: viewport?.[0],
              south: viewport?.[1],
              east: viewport?.[2],
              north: viewport?.[3],
              limit: viewportLimit,
            };
        let usedReducedLimit = false;
        let result: Awaited<ReturnType<typeof fetchMapLotsSWR>>;
        try {
          result = await fetchMapLotsSWR(query, (cached) => {
            if (revision === requestRevision.current) applyResponse(cached, true);
          }, controller.signal, 1);
        } catch (firstError) {
          if (favoritesOnly || !isTemporaryMapFailure(firstError)) throw firstError;
          usedReducedLimit = true;
          result = await fetchMapLotsSWR({ ...query, limit: MAP_REDUCED_LIMIT }, (cached) => {
            if (revision === requestRevision.current) applyResponse(cached, true);
          }, controller.signal, 1);
        }
        if (revision === requestRevision.current) {
          applyResponse(result.data, result.fromCache, result.networkMs);
          setMapNotice(usedReducedLimit
            ? "Карта загружена в облегчённом режиме. Приблизьте область для показа дополнительных лотов."
            : "");
        }
      } catch (err) {
        if (!(err instanceof DOMException && err.name === "AbortError")) {
          if (hasRenderedLots.current) {
            setMapNotice("Не удалось обновить область. Показаны ранее загруженные лоты.");
          } else {
            setError(err instanceof Error ? err.message : "Ошибка загрузки карты");
          }
        }
      } finally {
        if (revision === requestRevision.current) setLoading(false);
      }
    },
    [appliedFilters, applyResponse, directTileMode, favoritesOnly, tileMode, viewport, viewportLimit],
  );

  const acceptMapDataset = React.useCallback((dataset: MapDataset) => {
    setMapDataset((current) => current?.version === dataset.version ? current : dataset);
    setMapDatasetStatus("ready");
    setError("");
  }, []);

  const loadCurrentMapDataset = React.useCallback(async () => {
    const revision = ++datasetRequestRevision.current;
    setMapDatasetStatus("loading");
    try {
      const dataset = await fetchCurrentMapDataset();
      if (revision !== datasetRequestRevision.current) return;
      acceptMapDataset(dataset);
    } catch {
      if (revision !== datasetRequestRevision.current) return;
      setMapDataset(null);
      setMapDatasetStatus("unavailable");
      setError("Актуальный набор данных карты пока недоступен");
    }
  }, [acceptMapDataset]);

  React.useEffect(() => {
    if (active) void load();
  }, [active, load, refreshToken]);
  React.useEffect(() => {
    if (!tileMode && !directTileMode) return;
    requestRevision.current += 1;
    requestController.current?.abort();
    setLoading(false);
  }, [directTileMode, tileMode]);
  React.useEffect(() => () => requestController.current?.abort(), []);
  React.useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  React.useEffect(() => {
    if (favoritesOnly) setSelectedLotId(null);
  }, [favoritesOnly]);
  React.useEffect(() => {
    if (selectedLotId == null) {
      setSelectedLot(null);
      setSelectedTilePreview(null);
      setDetailLoading(false);
      setDetailError("");
      return;
    }
    setDetailLoading(true);
    setDetailError("");
    let cancelled = false;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    const primary = fetchMapLotDetail(selectedLotId).catch(async error => {
      if (cancelled || !(error instanceof ApiError) || error.status !== 429) throw error;
      setDetailError("Лимит запросов. Повторим загрузку автоматически.");
      await new Promise(resolve => { retryTimer = setTimeout(resolve, (error.retryAfter || 60) * 1000); });
      if (cancelled) throw error;
      setDetailError("");
      return fetchMapLotDetail(selectedLotId);
    });
    const display = (value: MapLot) => {
      if (cancelled) return;
      setSelectedLot({ ...value, review_status: reviewOverrides.current.get(value.id) ?? value.review_status });
      setSelectedTilePreview(null);
      setDetailLoading(false);
    };
    primary.then(async value => {
        if (cancelled) return;
        display(value);
        const copies: MapLot[] = [];
        for (const id of selectedPublicationIds) {
          if (cancelled) return;
          if (id === selectedLotId) continue;
          try { copies.push(await fetchMapLotDetail(id, "grouping")); }
          catch { /* The selected lot is still available. */ }
        }
        if (copies.length) display(publicationSources(value, copies));
      })
      .catch((err) => {
        if (!cancelled)
          setDetailError(
            err instanceof ApiError && err.status === 404
              ? "Лот больше не доступен. На карте осталась метка предыдущей версии."
              : err instanceof Error
              ? `Не удалось загрузить полную карточку: ${err.message}`
              : "Не удалось загрузить полную карточку",
          );
      })
      .finally(() => { if (!cancelled) setDetailLoading(false); });
    return () => { cancelled = true; clearTimeout(retryTimer); };
  }, [selectedLotId, selectedPublicationIds]);
  React.useEffect(() => {
    Promise.all([fetchRegions(), fetchCurrentUser()])
      .then(([values, user]) => {
        setRegions(values);
        setIsAdmin(user.role === "admin");
      })
      .catch(() => setIsAdmin(false));
  }, []);
  React.useEffect(() => {
    fetchMapSourceOptions().then((response) =>
      setSourceOptions(Array.isArray(response?.items) ? response.items : []))
      .catch(() => setSourceOptions([]));
  }, []);
  React.useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const refresh = () => fetchOperationsProgress()
      .then((value) => { if (!cancelled) setOperationProgress(value); })
      .catch(() => undefined);
    void refresh();
    const timer = window.setInterval(refresh, 10_000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [active]);
  React.useEffect(() => {
    void loadCurrentMapDataset();
    return () => { datasetRequestRevision.current += 1; };
  }, [loadCurrentMapDataset, refreshToken]);
  React.useEffect(() => {
    if (!active || !tileMode || directTileMode || !mapDataset || !viewport) {
      tileRequestRevision.current += 1;
      tileRequestController.current?.abort();
      visibleTileSetSignature.current = null;
      setTileEntries([]);
      return;
    }
    const coordinates = visibleTileCoordinates(viewport, viewportZoom);
    const signature = `${mapDataset.version}|${coordinates.map((tile) => tile.key).sort().join("|")}`;
    if (visibleTileSetSignature.current === signature) return;
    visibleTileSetSignature.current = signature;
    const revision = ++tileRequestRevision.current;
    tileRequestController.current?.abort();
    const controller = new AbortController();
    tileRequestController.current = controller;
    const progressiveEntries = new Map<string, { key: string; features: MapTileFeature[] }>();
    const publishProgress = () => {
      if (revision !== tileRequestRevision.current) return;
      const entries = [...progressiveEntries.values()];
      setTileEntries(entries);
      setStatistics((value) => ({
        ...value, total: mapDataset.point_count, mapped: mapDataset.point_count,
        returned: entries.reduce((count, entry) => count + entry.features.length, 0),
        truncated: false, updatedAt: mapDataset.published_at, exact: true,
      }));
    };
    setLoading(true);
    fetchVisibleMapTiles(coordinates, async (tile) =>
      fetchCachedMapTile(
          completedTileCache.current,
          inflightTileRequests.current,
          mapDataset.version,
          tile,
          MAX_MAP_TILE_CACHE_ENTRIES,
          controller.signal,
        ),
      6,
      ({ tile, payload }) => {
        progressiveEntries.set(`${tile.z}/${tile.x}/${tile.y}`, {
          key: `${mapDataset.version}/${tile.z}/${tile.x}/${tile.y}`,
          features: applyMapTileReviewOverrides(payload.features, reviewOverrides.current),
        });
        publishProgress();
      },
      controller.signal,
    ).then(({ entries: loaded, failed }) => {
      const entries = loaded.map(({ tile, payload }) => ({
        key: `${mapDataset.version}/${tile.z}/${tile.x}/${tile.y}`,
        features: applyMapTileReviewOverrides(
        payload.features,
        reviewOverrides.current,
      ),
      }));
      if (revision !== tileRequestRevision.current) return;
      if (!entries.length && failed) throw new Error("No visible map tiles could be loaded");
      setTileEntries(entries);
      setStatistics((value) => ({
        ...value, total: mapDataset.point_count, mapped: mapDataset.point_count,
        returned: entries.reduce((count, entry) => count + entry.features.length, 0),
        truncated: false, updatedAt: mapDataset.published_at, exact: true,
      }));
      setError("");
      setMapNotice(failed
        ? `Часть тайлов временно недоступна (${failed}). Остальные объекты показаны.`
        : "");
    }).catch((err) => {
      if (revision !== tileRequestRevision.current) return;
      visibleTileSetSignature.current = null;
      if (!(err instanceof DOMException && err.name === "AbortError")) setError("Не удалось загрузить тайлы карты");
    }).finally(() => {
      if (revision === tileRequestRevision.current) setLoading(false);
    });
  }, [active, directTileMode, mapDataset, tileMode, viewport, viewportZoom]);
  React.useEffect(() => () => {
    tileRequestRevision.current += 1;
    tileRequestController.current?.abort();
  }, []);

  React.useEffect(() => {
    if (!directTileMode || !mapDataset) {
      setDirectRenderedCount(0);
      return;
    }
    setStatistics((value) => ({
      ...value,
      total: directFilterKey ? directRenderedCount : mapDataset.point_count,
      mapped: directFilterKey ? directRenderedCount : mapDataset.point_count,
      returned: directRenderedCount,
      truncated: false,
      updatedAt: mapDataset.published_at,
      exact: !directFilterKey,
    }));
  }, [directFilterKey, directRenderedCount, directTileMode, mapDataset]);

  const review = React.useCallback(async (lotId: number, status: string) => {
    const write = (reviewWrites.current.get(lotId) || Promise.resolve())
      .catch(() => undefined).then(() => setReviewStatus(lotId, status));
    reviewWrites.current.set(lotId, write);
    try {
      await write;
      reviewOverrides.current.set(lotId, status);
      setLots((items) =>
        items.map((lot) =>
          lot.id === lotId ? { ...lot, review_status: status } : lot,
        ),
      );
      setReviewMarkerUpdates([...reviewOverrides.current].map(([id, review_status]) => ({ id, review_status })));
      setSelectedLot((lot) => lot?.id === lotId ? { ...lot, review_status: status } : lot);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Не удалось сохранить оценку",
      );
    } finally {
      if (reviewWrites.current.get(lotId) === write) reviewWrites.current.delete(lotId);
    }
  }, []);

  const visibleLots = lots;
  const favoriteLots = visibleLots.filter(
    (lot) => lot.review_status === "approved",
  );
  React.useEffect(() => {
    onFavoriteCount?.(
      favoritesOnly && statistics.exact ? statistics.total : favoriteLots.length,
    );
  }, [favoriteLots.length, favoritesOnly, onFavoriteCount, statistics.exact, statistics.total]);
  const cadText = cad
    ? [
        cad.cadastral_number && `Кадастровый номер: ${cad.cadastral_number}`,
        cad.address && `Адрес: ${cad.address}`,
        cad.object_type && `Вид объекта: ${cad.object_type}`,
      ]
        .filter(Boolean)
        .join("\n")
    : "Введите кадастровый номер или адрес";

  const runCadastreSearch = React.useCallback(async () => {
    const query = cadQuery.trim();
    if (query.length < 3) return;
    setCadLoading(true);
    setError("");
    try {
      const result = await searchCadastre(query);
      setCadSearch(result);
      setCadDetailsOpen(false);
      setCad(result.kind === "object" ? result.object : null);
      setShowCadastre(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCadLoading(false);
    }
  }, [cadQuery]);

  const selectCadastreAddress = React.useCallback(async (item: CadastreAddressSuggestion) => {
    setCadLoading(true);
    setError("");
    setCadQuery(item.label);
    setCad(null);
    setCadDetailsOpen(false);
    try {
      const result = await searchCadastre(item.label, true, { lat: item.lat, lon: item.lon });
      setCadSearch(result);
      if (result.kind === "object") {
        setCad(result.object);
        setCadDetailsOpen(true);
      }
      setShowCadastre(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCadLoading(false);
    }
  }, []);

  const selectCadastreObject = React.useCallback(async (item: CadastreObject) => {
    const number = item.cadastral_number;
    if (!number) return;
    setCadLoading(true);
    setError("");
    try {
      const result = await searchCadastre(number);
      setCadSearch(result);
      if (result.kind === "object") {
        setCad(result.object);
        setCadDetailsOpen(true);
        setShowCadastre(true);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCadLoading(false);
    }
  }, []);


  const handleViewport = React.useCallback(
    (bounds: [number, number, number, number], zoom: number) => {
      const [west, south, east, north] = bounds;
      const lonPadding = Math.max((east - west) * 0.15, 0.02);
      const latPadding = Math.max((north - south) * 0.15, 0.02);
      const precision = mapBoundsPrecision(zoom);
      const next: [number, number, number, number] = [
        Math.max(-180, Number((west - lonPadding).toFixed(precision))),
        Math.max(-90, Number((south - latPadding).toFixed(precision))),
        Math.min(180, Number((east + lonPadding).toFixed(precision))),
        Math.min(90, Number((north + latPadding).toFixed(precision))),
      ];
      setViewport((current) =>
        current?.every((value, index) => value === next[index]) ? current : next,
      );
      setViewportLimit(mapLimitForZoom(zoom));
      setViewportZoom(zoom);
    },
    [],
  );

  const selectLot = React.useCallback(
    (lotId: number, preview?: MapTileFeature | null) => {
      const pointPreview = preview ?? coincidentPreviews.find(item => Number(item.id) === lotId);
      setSelectedPublicationIds(pointPreview?.publication_ids || []);
      if (!coincidentLotIds.includes(lotId)) { setCoincidentLotIds([]); setCoincidentPreviews([]); }
      setSelectedLot(null);
      setCadSearch(null);
      setCad(null);
      setCadDetailsOpen(false);
      const marker = lots.find((lot) => lot.id === lotId);
      if (marker) {
        setSelectedLot(markerPreview(marker));
        setSelectedTilePreview(null);
      } else {
        setSelectedTilePreview(preview ?? coincidentPreviews.find((item) => Number(item.id) === lotId) ?? null);
      }
      setSelectedLotId(lotId);
    },
    [coincidentLotIds, coincidentPreviews, lots],
  );
  const coincidentLots = (selectedLotId == null || coincidentLotIds.includes(selectedLotId) ? coincidentLotIds : [])
    .map((id) => {
      const lot = lots.find((item) => item.id === id) || coincidentPreviews.find((item) => Number(item.id) === id);
      return { ...lot, id, title: lot?.title || `Лот №${id}`, review_status: reviewOverrides.current.get(id) ?? lot?.review_status };
    });
  const selectedTileMarker = directTileMode
    ? selectedTilePreview
    : selectedLotId == null
      ? null
      : tileEntries
        .flatMap((entry) => entry.features)
        .find((feature) => feature.kind === "lot" && Number(feature.id) === selectedLotId) ?? null;

  const refreshCatalogue = React.useCallback(async () => {
    setSyncing(true);
    setError("");
    try {
      const started = await startNationwideLotSync();
      setMessage("Обновление каталога запущено. Текущие метки остаются доступны.");
      for (;;) {
        await new Promise((resolve) => window.setTimeout(resolve, 3000));
        const status = await fetchNationwideLotSync(started.task_id);
        void fetchOperationsProgress().then(setOperationProgress).catch(() => undefined);
        const sourceProgress = status.sources?.map((source) => `${source.source_system}: ${source.items_seen}`).join(" · ");
        setMessage(`Обновление лотов${sourceProgress ? ` · ${sourceProgress}` : "…"}`);
        if (["success", "failed", "partial"].includes(status.status)) {
          if (status.status === "failed") throw new Error("Обновление источников не выполнено");
          await clearMapCache();
          setMessage(status.status === "success" ? "Каталог обновлён" : "Каталог обновлён частично; прежние данные недоступного источника сохранены");
          await load();
          break;
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось обновить каталог");
    } finally {
      setSyncing(false);
    }
  }, [load]);

  const controlGeocoding = React.useCallback(async (paused: boolean) => {
    setGeocodingControlBusy(true);
    setError("");
    try {
      await (paused ? pauseGeocoding() : resumeGeocoding());
      const progress = await fetchOperationsProgress();
      setOperationProgress(progress);
      setMessage(paused
        ? "Пауза запрошена. Текущий пакет завершится, новый не начнётся."
        : "Геокодирование возобновлено.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось изменить состояние геокодирования");
    } finally {
      setGeocodingControlBusy(false);
    }
  }, []);

  return (
    <section className="mapDesktopShell">
      <div className="mapDesktopSidebar">
        {qaMode ? (
          <EtpQaPanel qa={qa} />
        ) : cadSearch ? (
          <CadastrePanel
            result={cadSearch}
            detailsOpen={cadDetailsOpen}
            loading={cadLoading}
            onOpenDetails={() => setCadDetailsOpen(true)}
            onSelectAddress={(item) => void selectCadastreAddress(item)}
            onSelectObject={(item) => void selectCadastreObject(item)}
          />
        ) : selectedLot ? (
          <>
          {coincidentLots.length > 1 && (
            <CoincidentLotsPanel
              lots={coincidentLots}
              selectedLotId={selectedLotId}
              onSelect={selectLot}
              onClose={() => setCoincidentLotIds([])}
            />
          )}
          <LotPreview
            lot={selectedLot}
            isAdmin={isAdmin}
            onClose={() => setSelectedLotId(null)}
            onReview={(status) => review(selectedLot.id, status)}
            detailLoading={detailLoading}
            detailError={detailError}
            addressPreviewError={addressPreviewError}
            onPreviewAddress={(address) => { setAddressPreviewError(""); addressPreviewRef.current?.(address); }}
            onSplit={async (processedLotId) => {
              try {
                await splitLot(
                  processedLotId,
                  "Ошибочное объединение исправлено из карты",
                );
                setMessage(`Публикация ${processedLotId} отделена`);
                await load();
              } catch (err) {
                setError(String(err));
              }
            }}
          />
          </>
        ) : selectedLotId != null && (detailLoading || detailError) ? (
          <LotPreviewLoading
            marker={selectedTileMarker}
            error={detailError}
            onClose={() => setSelectedLotId(null)}
          />
        ) : coincidentLots.length > 1 ? (
          <CoincidentLotsPanel
            lots={coincidentLots}
            selectedLotId={selectedLotId}
            onSelect={selectLot}
            onClose={() => setCoincidentLotIds([])}
          />
        ) : favoritesOnly ? (
          <section className="mapFavoritesPanel" aria-label="Интересные лоты">
            <header>
              <Star size={18} fill="currentColor" />
              <div>
                <h2>Интересные лоты</h2>
                <span>{favoriteLots.length} зелёных</span>
              </div>
            </header>
            {favoriteLots.length ? (
              <div className="mapFavoritesList">
                {favoriteLots.map((lot) => (
                  <button key={lot.id} onClick={() => selectLot(lot.id)}>
                    <strong>{lot.title}</strong>
                    <span>{lot.confidence === "locality" && "≈ Центр населённого пункта · "}{lot.address || "Адрес не указан"}</span>
                    <b>{money(lot.current_price)}</b>
                  </button>
                ))}
              </div>
            ) : (
              <MapState>
                Зелёных лотов пока нет. Отметьте интересный лот на карте.
              </MapState>
            )}
          </section>
        ) : (
          <div className="mapControlPanel">
            <h2>Лоты недвижимости</h2>
            <MapFiltersPanel
              filters={filters} setFilters={setFilters} applied={appliedFilters}
              regions={regions} sources={sourceOptions}
              onApply={() => { if (filterUi.dirty) setAppliedFilters({ ...filters }); }}
              onReset={() => {
                setFilters({ ...EMPTY_MAP_FILTERS, sources: [] });
                setAppliedFilters({ ...EMPTY_MAP_FILTERS, sources: [] });
              }}
            />
            {operationProgress && <OperationProgressCard
              value={operationProgress}
              isAdmin={isAdmin}
              controlBusy={geocodingControlBusy}
              onPause={() => void controlGeocoding(true)}
              onResume={() => void controlGeocoding(false)}
            />}
            {loading && <MapState>Обновление меток…</MapState>}
            {(tileMode || directTileMode) && mapDatasetStatus === "loading" && <MapState>Загрузка карты…</MapState>}
            {mapNotice && <MapState>{mapNotice}</MapState>}
            {message && <MapState>{message}</MapState>}
            {error && <MapState error>{error}</MapState>}
            <small className="mapLotCount">
              На карте: {visibleMapObjects} объектов слоя
            </small>
          </div>
        )}
      </div>
      <div className="mapDesktopCanvas">
        <div className="mapTopToolbar">
          {addressPreview && <div className="mapAddressPreviewNotice" role="status">
            <strong>Поиск адреса: {addressPreview.address}</strong>
            <span>{addressPreviewError || "Предпросмотр местоположения; координаты лота не меняются."}</span>
            <YandexAddressLink address={addressPreview.address} />
          </div>}
          <form className="mapCadastreSearch" onSubmit={(event) => {
            event.preventDefault();
            void runCadastreSearch();
          }}>
            <input
              value={cadQuery}
              onChange={(event) => {
                const value = event.target.value;
                setCadQuery(value);
                if (!value.trim()) {
                  setCadSearch(null);
                  setCad(null);
                  setCadDetailsOpen(false);
                }
              }}
              placeholder="Кадастровый номер или адрес"
              aria-label="Кадастровый номер или адрес"
            />
            <button type="submit" disabled={cadLoading || cadQuery.trim().length < 3}>
              <Search size={14} />{cadLoading ? "Поиск…" : "Найти"}
            </button>
          </form>
          {cad && <span title={cadText}>Кадастровый объект найден</span>}
          <button onClick={() => (tileMode || directTileMode) ? void loadCurrentMapDataset() : void load()}><RefreshCcw size={14} />Обновить метки</button>
          {isAdmin && <button disabled={syncing} onClick={() => void refreshCatalogue()}><RefreshCcw size={14} />{syncing ? "Обновление лотов…" : "Обновить лоты"}</button>}
          {isAdmin && <button type="button" aria-pressed={qaMode} onClick={() => { setQaMode((v) => !v); qa.setQaSelected(null); }}>
            {qaMode ? "Обычная карта" : "Тестовая карта ЭТП"}
          </button>}
        </div>
        <YandexDesktopMap
          lots={qaMode ? qa.qaPoints : visibleLots}
          tileEntries={qaMode ? [] : tileEntries}
          mapDataset={qaMode ? null : mapDataset}
          directTileMode={qaMode ? false : directTileMode}
          directFilters={qaMode ? {} : directFilters}
          reviewMarkerUpdates={reviewMarkerUpdates}
          selectedCadastre={qaMode ? null : cad}
          showCadastre={!qaMode && showCadastre}
          selectedLotId={qaMode ? qa.qaSelected : selectedLotId}
          selectedLotGeometry={qaMode ? null : selectedLot?.geometry || null}
          addressPreviewRef={addressPreviewRef}
          addressPreview={addressPreview}
          onAddressSearchError={reportAddressSearchError}
          active={active}
          onSelect={qaMode ? (id) => qa.setQaSelected(id) : selectLot}
          onPublicationGroups={groups => {
            if (qaMode || coincidentLotIds.length < 2) return;
            const relevant = groups.filter(group => group.lotIds.every(id => coincidentLotIds.includes(id)));
            if (!relevant.length) return;
            const ids = coincidentLotIds.filter(id => !relevant.some(group =>
              group.primaryId !== id && group.lotIds.includes(id)));
            const previews = coincidentPreviews.map(item => {
              const group = relevant.find(g => g.primaryId === Number(item.id));
              return group ? { ...item, publication_ids: group.lotIds } : item;
            });
            setCoincidentLotIds(ids);
            setCoincidentPreviews(previews);
            const selected = relevant.find(group => ids.length === 1 ||
              (selectedLotId != null && group.lotIds.includes(selectedLotId)));
            if (selected) {
              selectLot(selected.primaryId, previews.find(item => Number(item.id) === selected.primaryId));
              setSelectedPublicationIds(selected.lotIds);
            }
          }}
          openPointIds={coincidentLotIds}
          onClusterSelect={(ids, previews) => {
            if (qaMode) qa.setQaSelected(ids[0] ?? null);
            else { setSelectedLot(null); setSelectedPublicationIds([]); setCoincidentLotIds(Array.from(new Set(ids))); setCoincidentPreviews(previews); setSelectedLotId(null); }
          }}
          onViewport={qaMode ? () => undefined : handleViewport}
          onRendered={(durationMs, count) => {
            if (directTileMode) setDirectRenderedCount(count);
            setTimings((value) => ({ ...value, render: durationMs }));
          }}
          onTileError={() => setMapNotice("Не удалось загрузить часть меток. Показаны ранее загруженные объекты. Попробуйте обновить карту.")}
        />
        <footer className="mapBottomStatus" aria-label="Состояние карты" aria-live="polite">
          <span>
            {qaMode
              ? `ТЕСТОВАЯ КАРТА — ${qa.qaPoints.length} координат, данные не подтверждены`
              : <>{mapObjectCountLabel(statistics.total, statistics.returned, statistics.exact)} · {visibleMapObjects} на карте</>}
            {!qaMode && statistics.exact && <> · {statistics.withoutCoordinates} без координат · {relativeUpdate(statistics.updatedAt, clock)}</>}
            {timings.api > 0 && (
              <> · API {Math.round(timings.api)} мс · карта {Math.round(timings.render)} мс{timings.cached ? " · кеш" : ""}</>
            )}
          </span>
          <div className="mapBottomStatusEnd">
            {statusContent}
            <span className={error ? "mapAppState mapAppState--error" : "mapAppState"}>
              <i />
              {loading || ((tileMode || directTileMode) && mapDatasetStatus === "loading") ? "Обновление данных" : error ? "Требуется внимание" : "Система готова"}
            </span>
          </div>
        </footer>
        {statistics.truncated && (
          <div className="mapViewportWarning" role="status">
            В этой области слишком много объектов. Показаны первые {statistics.limit}. Приблизьте карту.
          </div>
        )}
      </div>
    </section>
  );
}
