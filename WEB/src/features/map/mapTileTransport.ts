import { fetchMapTile, fetchYandexMapTile, fetchPublicYandexMapTile, fetchPublicYandexMapBundleTile, fetchFilteredYandexMapTile, type MapTileFeature, type MapTilePayload, type YandexMapFeature, type YandexMapTilePayload, type DirectMapFilterQuery, type PublicMapBundleSource } from "../../lib/api";
import { mapTileCacheKey, type TileCoordinate } from "./mapGeometry";
import { withTileDeadline } from "./mapTileDeadline";
// The measured populated tile is small (163 B in the deterministic benchmark),
// while 512 entries preserve useful pan-back history without unbounded growth.
export const MAX_MAP_TILE_CACHE_ENTRIES = 512;
export const DIRECT_MAP_TILES =
  String(import.meta.env.VITE_DIRECT_MAP_TILES ?? "false").toLowerCase() === "true";
export const MAX_DIRECT_MAP_TILE_CACHE_ENTRIES = 768;
export const DIRECT_VISIBLE_TILE_CONCURRENCY = 12;
export const FILTERED_VISIBLE_TILE_CONCURRENCY = 6;
export const DIRECT_PREFETCH_TILE_CONCURRENCY = 4;

export function applyMapTileReviewOverrides(
  features: MapTileFeature[],
  overrides: ReadonlyMap<number, string>,
) {
  return features.map((feature) => {
    const status = feature.kind === "lot" ? overrides.get(Number(feature.id)) : undefined;
    return status === undefined ? feature : { ...feature, review_status: status };
  });
}

export function fetchCachedMapTile(
  completed: Map<string, MapTilePayload>,
  inflight: Map<string, Promise<MapTilePayload>>,
  version: string,
  tile: TileCoordinate,
  maxEntries = MAX_MAP_TILE_CACHE_ENTRIES,
  signal?: AbortSignal,
) {
  const key = mapTileCacheKey(version, tile);
  const cached = completed.get(key);
  if (cached) {
    completed.delete(key);
    completed.set(key, cached);
    return Promise.resolve(cached);
  }
  const pending = inflight.get(key);
  if (pending) return pending;

  const request = fetchMapTile(version, tile.z, tile.x, tile.y, signal).then((payload) => {
    if (!payload || !Array.isArray(payload.features)) throw new Error(`Некорректный tile ${key}`);
    completed.set(key, payload);
    while (completed.size > maxEntries) {
      const oldest = completed.keys().next().value;
      if (oldest === undefined) break;
      completed.delete(oldest);
    }
    return payload;
  }).finally(() => {
    if (inflight.get(key) === request) inflight.delete(key);
  });
  inflight.set(key, request);
  return request;
}

export async function fetchVisibleMapTiles(
  coordinates: TileCoordinate[],
  load: (tile: TileCoordinate) => Promise<MapTilePayload>,
  concurrency = 6,
  onEntry?: (entry: { tile: TileCoordinate; payload: MapTilePayload }) => void,
  signal?: AbortSignal,
) {
  const results: Array<{ tile: TileCoordinate; payload: MapTilePayload } | null> =
    new Array(coordinates.length).fill(null);
  let cursor = 0;
  const worker = async () => {
    while (cursor < coordinates.length) {
      signal?.throwIfAborted();
      const index = cursor++;
      const tile = coordinates[index];
      try {
        results[index] = { tile, payload: await load(tile) };
      } catch {
        signal?.throwIfAborted();
        try {
          results[index] = { tile, payload: await load(tile) };
        } catch {
          results[index] = null;
        }
      }
      if (results[index]) onEntry?.(results[index]);
    }
  };
  await Promise.all(Array.from(
    { length: Math.min(Math.max(1, concurrency), coordinates.length) },
    worker,
  ));
  return {
    entries: results.filter((value): value is NonNullable<typeof value> => value !== null),
    failed: results.filter((value) => value === null).length,
  };
}

export function yandexFeaturePreview(feature: YandexMapFeature): MapTileFeature | null {
  if (feature.properties.kind !== "lot") return null;
  const [lat, lon] = feature.geometry.coordinates;
  return {
    kind: "lot",
    id: feature.id,
    lat,
    lon,
    title: feature.properties.title,
    ...(feature.properties.geo_precision === 'building' ? { geo_precision: 'building' as const } : {}),
    current_price: feature.properties.current_price,
    start_price: feature.properties.start_price,
    status: feature.properties.status ?? undefined,
    review_status: feature.properties.review_status,
  };
}

export function directMapFilterSignature(filters: DirectMapFilterQuery) {
  if (
    filters.region_code == null
    && filters.min_start_price == null
    && filters.max_start_price == null
    && !filters.sources
  ) return "";
  const base = [
    filters.region_code ?? "",
    filters.min_start_price ?? "",
    filters.max_start_price ?? "",
  ].join("|");
  return filters.sources ? `${base}|${filters.sources.split(",").sort().join(",")}` : base;
}
export function fetchCachedYandexMapTile(
  completed: Map<string, YandexMapTilePayload>,
  inflight: Map<string, Promise<YandexMapTilePayload>>,
  version: string,
  tile: TileCoordinate,
  filters: DirectMapFilterQuery = {},
  maxEntries = MAX_DIRECT_MAP_TILE_CACHE_ENTRIES,
  tileBaseUrl: string | null = null,
  bundleSource: PublicMapBundleSource = {},
) {
  const filterKey = directMapFilterSignature(filters);
  const sourceKey = filterKey
    ? "filtered-api"
    : bundleSource.layout === "regional-bundles-v1"
      ? `bundle:${bundleSource.rootUrl || ""}:${bundleSource.manifestUrl || ""}`
      : tileBaseUrl
        ? `public-tiles:${tileBaseUrl}`
        : "authenticated-api";
  const key = `${mapTileCacheKey(version, tile)}:${filterKey}:${sourceKey}`;
  const cached = completed.get(key);
  if (cached) {
    completed.delete(key);
    completed.set(key, cached);
    return Promise.resolve(cached);
  }
  const pending = inflight.get(key);
  if (pending) return pending;
  const publicRequest = filterKey ? null : (
    bundleSource.layout === "regional-bundles-v1"
    && bundleSource.rootUrl
    && bundleSource.manifestUrl
  )
    ? fetchPublicYandexMapBundleTile(bundleSource, version, tile.z, tile.x, tile.y)
    : tileBaseUrl
      ? fetchPublicYandexMapTile(tileBaseUrl, tile.z, tile.x, tile.y)
      : null;
  const request = (filterKey
    ? fetchFilteredYandexMapTile(version, tile.z, tile.x, tile.y, filters)
    : publicRequest
      ? withTileDeadline(publicRequest).catch((error) => {
          if (error instanceof DOMException && error.name === "AbortError") throw error;
          return fetchYandexMapTile(version, tile.z, tile.x, tile.y);
        })
      : fetchYandexMapTile(version, tile.z, tile.x, tile.y))
    .then((payload) => {
      completed.set(key, payload);
      while (completed.size > maxEntries) {
        const oldest = completed.keys().next().value;
        if (oldest === undefined) break;
        completed.delete(oldest);
      }
      return payload;
    })
    .finally(() => {
      if (inflight.get(key) === request) inflight.delete(key);
    });
  inflight.set(key, request);
  return request;
}
export function mapObjectCountLabel(total: number, returned: number, exact: boolean) {
  return exact ? `${total} объектов` : `не менее ${returned} объектов в области`;
}

