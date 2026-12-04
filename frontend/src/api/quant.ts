import { api } from "./client";

export interface QuantStatus {
  available: boolean;
  db: string;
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
