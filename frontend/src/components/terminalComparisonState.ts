export const TERMINAL_COMPARE_KEY = "aurelio-terminal-compare-v1";
export const DEFAULT_COMPARISON_SYMBOLS = ["xyz:SP500", "xyz:GOLD"];

export interface ComparisonSelection {
  symbols: string[];
  base: string | null;
  macros: string[];
}

export function uniqueComparisonSymbols(symbols: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of symbols) {
    const symbol = raw.trim();
    const key = symbol.toUpperCase();
    if (!symbol || seen.has(key)) continue;
    seen.add(key);
    out.push(symbol);
  }
  return out.slice(0, 5);
}

export function uniqueMacroSeries(series: string[]): string[] {
  return uniqueComparisonSymbols(series).slice(0, 2);
}

export function defaultComparisonSelection(): ComparisonSelection {
  return { symbols: DEFAULT_COMPARISON_SYMBOLS, base: "xyz:SP500", macros: ["DGS10", "DGS2"] };
}

function normalizeMacros(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return uniqueMacroSeries(value.filter((item): item is string => typeof item === "string"));
}

export function normalizeComparisonSelection(value: unknown): ComparisonSelection | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as { symbols?: unknown; base?: unknown; macros?: unknown };
  if (!Array.isArray(candidate.symbols)) return null;
  const symbols = uniqueComparisonSymbols(candidate.symbols.filter((item): item is string => typeof item === "string"));
  if (symbols.length < 2) return null;
  const rawBase = typeof candidate.base === "string" ? candidate.base.trim() : null;
  return {
    symbols,
    base: rawBase && symbols.includes(rawBase) ? rawBase : null,
    macros: normalizeMacros(candidate.macros),
  };
}

export function comparisonSelectionFromSearch(search: string): ComparisonSelection | null {
  const params = new URLSearchParams(search);
  const value = params.get("compare");
  if (!value) return null;
  const symbols = uniqueComparisonSymbols(value.split(","));
  if (symbols.length < 2) return null;
  const rawBase = params.get("compare_base")?.trim() ?? null;
  return {
    symbols,
    base: rawBase && symbols.includes(rawBase) ? rawBase : null,
    macros: uniqueMacroSeries((params.get("macro") ?? "").split(",")),
  };
}

export function comparisonUrl(url: URL, selection: ComparisonSelection): string {
  const next = new URL(url.toString());
  next.searchParams.set("tab", "terminal");
  next.searchParams.set("compare", selection.symbols.join(","));
  if (selection.base) next.searchParams.set("compare_base", selection.base);
  else next.searchParams.delete("compare_base");
  if (selection.macros.length) next.searchParams.set("macro", selection.macros.join(","));
  else next.searchParams.delete("macro");
  return `${next.pathname}${next.search}${next.hash}`;
}

export function comparisonChartRows(comparison: {
  series: {
    instrument_id: string;
    points: { time: string; normalized_close: number | null }[];
  }[];
  macro_histories?: {
    series: { series_id: string };
    observations: { observation_time: string; value: number }[];
  }[];
}): Record<string, string | number | null>[] {
  const marketTimes = comparison.series.flatMap((series) => series.points.map((point) => point.time));
  const macroTimes = (comparison.macro_histories ?? []).flatMap((history) =>
    history.observations.map((point) => point.observation_time),
  );
  const times = [...new Set([...marketTimes, ...macroTimes])].sort();
  return times.map((time) => {
    const row: Record<string, string | number | null> = { time };
    for (const series of comparison.series) {
      row[series.instrument_id] = series.points.find((point) => point.time === time)?.normalized_close ?? null;
    }
    for (const history of comparison.macro_histories ?? []) {
      const first = history.observations[0]?.value;
      const point = history.observations.find((item) => item.observation_time === time);
      row[history.series.series_id] = point && first ? point.value / first : null;
    }
    return row;
  });
}

export function isUnavailableMacro(
  series: string,
  unavailable: { query: string }[],
): boolean {
  return unavailable.some((item) => item.query === series);
}

export function unavailableMacroNotice(unavailable: { query: string; provider: string }[]): string | null {
  if (!unavailable.length) return null;
  const series = unavailable.map((item) => `${item.query} (${item.provider})`).join(", ");
  return `Macro history unavailable: ${series}. Selections stay selected, market history remains shown, and no observations are substituted.`;
}

export function comparisonEvidenceNote(comparison: {
  instruments: { provider_symbols: { provider: string }[] }[];
  macro_histories?: { series: { provenance: { provider: string } } }[];
}): string {
  const providers = new Set<string>();
  for (const instrument of comparison.instruments) {
    for (const symbol of instrument.provider_symbols) providers.add(symbol.provider);
  }
  for (const history of comparison.macro_histories ?? []) providers.add(history.series.provenance.provider);
  if ([...providers].some((provider) => provider.startsWith("synthetic"))) {
    return "Includes synthetic fixture examples; illustrative only, not market evidence.";
  }
  const real: string[] = [];
  if (providers.has("hyperliquid")) real.push("Hyperliquid market history");
  if (providers.has("fred")) real.push("FRED macro history");
  if (!real.length) return "No synthetic series in this comparison; provider provenance is shown per row.";
  return `${real.join(" · ")}; no synthetic series in this comparison.`;
}
