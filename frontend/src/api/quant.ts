import { api } from "./client";

export interface QuantStatus {
  available: boolean;
  db?: string;
  counts: Record<string, number>;
  last_run: { started_at: string; finished_at: string | null; status: string; rows: number; error: string | null } | null;
}

export interface QuantCoverage {
  counts: Record<string, number>;
  bars: { symbol: string; timeframe: string; bars: number; first_ts: number; last_ts: number; sources: number }[];
  last_run: QuantStatus["last_run"];
}

export interface QuantFeature {
  symbol: string;
  timeframe: string;
  ts: number;
  feature: string;
  value: number | null;
  version: string;
}

export async function getQuantStatus(): Promise<QuantStatus> {
  return (await api.get<QuantStatus>("/api/quant/status")).data;
}

export async function getQuantCoverage(): Promise<QuantCoverage> {
  return (await api.get<QuantCoverage>("/api/quant/coverage")).data;
}

export async function getQuantFeatures(limit = 60): Promise<QuantFeature[]> {
  return (await api.get<{ features: QuantFeature[] }>("/api/quant/features", { params: { limit } })).data.features;
}

export type QuantRow = Record<string, unknown>;

async function rows(path: string, params: Record<string, string | number> = {}): Promise<QuantRow[]> {
  const { data } = await api.get<Record<string, QuantRow[]>>(path, { params });
  return Object.values(data)[0] ?? [];
}

export const getQuantDerivatives = () => rows("/api/quant/derivatives", { limit: 40 });
export const getQuantOrderbook = () => rows("/api/quant/orderbook", { limit: 20 });
export const getQuantOptions = () => rows("/api/quant/options", { limit: 40 });
export const getQuantOnchain = () => rows("/api/quant/onchain", { limit: 40 });
export const getQuantFilings = () => rows("/api/quant/filings", { limit: 20 });
export async function getQuantBacktests(): Promise<QuantRow[]> {
  return (await api.get<{ runs: QuantRow[] }>("/api/quant/backtests", { params: { limit: 10 } })).data.runs;
}
