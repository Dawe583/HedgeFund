import { api } from "./client";
import type { Schemas } from "./types";

export type TerminalComparison = Schemas["TerminalComparison"];

const comparisonInflight = new Map<string, Promise<TerminalComparison>>();

export function getTerminalComparison(symbols: string[], base?: string): Promise<TerminalComparison> {
  const key = `${symbols.join(",")}|${base ?? ""}`;
  const existing = comparisonInflight.get(key);
  if (existing) return existing;
  const request = api.get("/api/terminal/comparison", {
    params: { symbols: symbols.join(","), ...(base ? { base } : {}) },
  }).then((response) => response.data as TerminalComparison);
  comparisonInflight.set(key, request);
  const cleanup = () => {
    if (comparisonInflight.get(key) === request) comparisonInflight.delete(key);
  };
  request.then(cleanup, cleanup);
  return request;
}
