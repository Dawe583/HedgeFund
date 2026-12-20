import { api } from "./client";

export interface GeoPlace { place_id: string; name: string; place_type: string; bbox: [number, number, number, number]; country: string | null; region: string | null }
export interface SceneAsset { key: string; href: string; media_type: string | null; roles: string[] }
export interface SceneRecord {
  observation_id: string; place_id: string; provider: string; catalog_url: string;
  collection: string; item_id: string; observation_time: string;
  publication_time: string | null; availability_time: string | null;
  ingestion_time: string; first_known_time: string; sensor_class: string;
  measurement_class: string; native_resolution_m: number | null;
  cloud_fraction: number | null; processing_baseline: string | null;
  license: string | null; access_tier: string; assets: SceneAsset[];
  query: Record<string, unknown>; warnings: string[]; unavailable_reasons: string[];
}
export interface SceneCatalogue { place: GeoPlace; date_from: string; date_to: string; scenes: SceneRecord[]; unavailable_reason: string | null }
export interface SceneCompare { place: SceneCatalogue["place"]; before: SceneRecord | null; after: SceneRecord | null; warnings: string[]; unavailable_reason: string | null }

export type SceneMarketPointStatus = "complete" | "unfinished" | "unknown" | "unavailable";
export interface SceneMarketPoint { time: string; close: number | null; volume: number | null; status: SceneMarketPointStatus }
export interface SceneMarketBar { time: string; close: number; volume: number | null }
export interface SceneMarketLink {
  scene: SceneRecord;
  instrument: { instrument_id: string; canonical_symbol: string; display_name: string | null; provider_symbols: { provider: string; symbol: string; venue: string | null; confidence: number }[] };
  window_start: string; window_end: string;
  points: SceneMarketPoint[];
  unknown_times: string[];
  unfinished_times: string[];
  unavailable_times: string[];
  coverage_status: "complete" | "partial" | "unavailable";
  timing: {
    prior_session_bar_observation: SceneMarketBar | null;
    next_session_bar_observation: SceneMarketBar | null;
    prior_session_bar_publication: SceneMarketBar | null;
    next_session_bar_publication: SceneMarketBar | null;
    first_usable_completed_bar_observation: SceneMarketBar | null;
    first_usable_completed_bar_publication: SceneMarketBar | null;
    observation_first_bar_status: SceneMarketPointStatus | null;
    publication_first_bar_status: SceneMarketPointStatus | null;
  };
  analysis: {
    analysis_time: string;
    scene_ingestion_time: string;
    market_ingestion_time: string;
    readiness: "ready" | "partial" | "unknown" | "unavailable";
    readiness_reason: string;
  };
  provenance: { source: string; provider: string; license: string; ingestion_time: string; first_known_time: string };
  warnings: string[];
}

export interface PlaceMatch { name: string; display_name: string; place_type: string; bbox: [number, number, number, number]; licence: string }
export interface GeocodeResult { query: string; results: PlaceMatch[]; unavailable_reason: string | null }

export function getPlaces() {
  return api.get<GeoPlace[]>("/api/terminal/geospatial/places").then((r) => r.data);
}
export function geocodePlaces(query: string) {
  return api.get<GeocodeResult>("/api/terminal/geospatial/geocode", { params: { q: query } }).then((r) => r.data);
}
export function getScenes(placeId: string, dateFrom: string, dateTo: string, bbox?: [number, number, number, number], name?: string) {
  return api.get<SceneCatalogue>("/api/terminal/geospatial/scenes", { params: { place_id: placeId, date_from: dateFrom, date_to: dateTo, ...(bbox ? { bbox: bbox.join(","), name } : {}) } }).then((r) => r.data);
}
export function compareScenes(placeId: string, before: string, after: string, bbox?: [number, number, number, number], name?: string, allowNearest = false) {
  return api.get<SceneCompare>("/api/terminal/geospatial/compare", { params: { place_id: placeId, before, after, allow_nearest: allowNearest, ...(bbox ? { bbox: bbox.join(","), name } : {}) } }).then((r) => r.data);
}
export function sceneImage(itemId: string, assetKey = "visual", bbox: [number, number, number, number] = [4.3, 51.8, 4.6, 52.0]) {
  return `/api/terminal/geospatial/render?item_id=${encodeURIComponent(itemId)}&asset_key=${assetKey}&bbox=${bbox.join(",")}`;
}

export function getSceneMarketLink(itemId: string, symbol: string, placeId: string, dateFrom: string, dateTo: string, bbox?: [number, number, number, number], name?: string, windowDays = 5) {
  return api.get<SceneMarketLink>("/api/terminal/geospatial/market-link", { params: { item_id: itemId, symbol, place_id: placeId, date_from: dateFrom, date_to: dateTo, window_days: windowDays, ...(bbox ? { bbox: bbox.join(","), name } : {}) } }).then((r) => r.data);
}
