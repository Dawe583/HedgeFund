export const TERMINAL_COMPARE_KEY = "aurelio-terminal-compare-v1";
export const DEFAULT_COMPARISON_SYMBOLS = ["SYNTH:INDUSTRIAL", "SYNTH:INDEX", "SYNTH:GOLD"];

export interface ComparisonSelection {
  symbols: string[];
  base: string | null;
}

export function uniqueComparisonSymbols(symbols: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of symbols) {
    const symbol = raw.trim().toUpperCase();
    if (!symbol || seen.has(symbol)) continue;
    seen.add(symbol);
    out.push(symbol);
  }
  return out.slice(0, 5);
}

export function defaultComparisonSelection(): ComparisonSelection {
  return { symbols: DEFAULT_COMPARISON_SYMBOLS, base: "SYNTH:INDEX" };
}

export function normalizeComparisonSelection(value: unknown): ComparisonSelection | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as { symbols?: unknown; base?: unknown };
  if (!Array.isArray(candidate.symbols)) return null;
  const symbols = uniqueComparisonSymbols(candidate.symbols.filter((item): item is string => typeof item === "string"));
  if (symbols.length < 2) return null;
  const rawBase = typeof candidate.base === "string" ? candidate.base.trim().toUpperCase() : null;
  return { symbols, base: rawBase && symbols.includes(rawBase) ? rawBase : null };
}

export function comparisonSelectionFromSearch(search: string): ComparisonSelection | null {
  const params = new URLSearchParams(search);
  const value = params.get("compare");
  if (!value) return null;
  const symbols = uniqueComparisonSymbols(value.split(","));
  if (symbols.length < 2) return null;
  const rawBase = params.get("compare_base")?.trim().toUpperCase() ?? null;
  return { symbols, base: rawBase && symbols.includes(rawBase) ? rawBase : null };
}

export function comparisonUrl(url: URL, selection: ComparisonSelection): string {
  const next = new URL(url.toString());
  next.searchParams.set("tab", "terminal");
  next.searchParams.set("compare", selection.symbols.join(","));
  if (selection.base) next.searchParams.set("compare_base", selection.base);
  else next.searchParams.delete("compare_base");
  return `${next.pathname}${next.search}${next.hash}`;
}

export function comparisonChartRows(comparison: {
  series: {
    instrument_id: string;
    points: { time: string; normalized_close: number | null }[];
  }[];
}): Record<string, string | number | null>[] {
  const times = [...new Set(comparison.series.flatMap((series) => series.points.map((point) => point.time)))].sort();
  return times.map((time) => {
    const row: Record<string, string | number | null> = { time };
    for (const series of comparison.series) {
      row[series.instrument_id] = series.points.find((point) => point.time === time)?.normalized_close ?? null;
    }
    return row;
  });
}
