import { api } from "./client";
import type { Schemas } from "./types";

export type TerminalComparison = Schemas["TerminalComparison"];
export type TerminalFundamentals = Schemas["TerminalFundamentals"];

const comparisonInflight = new Map<string, Promise<TerminalComparison>>();

export function getTerminalFundamentals(symbol: string, exchange?: string | null): Promise<TerminalFundamentals> {
  return api.get("/api/terminal/fundamentals", {
    params: { symbol, ...(exchange ? { exchange } : {}) },
  }).then((response) => response.data as TerminalFundamentals);
}

export function getTerminalComparison(symbols: string[], base?: string, macro?: string[]): Promise<TerminalComparison> {
  const key = `${symbols.join(",")}|${base ?? ""}|${(macro ?? []).join(",")}`;
  const existing = comparisonInflight.get(key);
  if (existing) return existing;
  const request = api.get("/api/terminal/comparison", {
    params: {
      symbols: symbols.join(","),
      ...(base ? { base } : {}),
      ...(macro?.length ? { macro: macro.join(",") } : {}),
    },
  }).then((response) => response.data as TerminalComparison);
  comparisonInflight.set(key, request);
  const cleanup = () => {
    if (comparisonInflight.get(key) === request) comparisonInflight.delete(key);
  };
  request.then(cleanup, cleanup);
  return request;
}
